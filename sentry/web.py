"""Live web viewer: the annotated stream as MJPEG, viewable in any browser.

Routes:
    /              HTML page with the live video and the current verdicts
    /stream        multipart MJPEG of the annotated frames
    /snapshot.jpg  latest annotated frame
    /status.json   latest verdicts and stats
    POST /identify type the matrícula of a person waiting for a credential
                   (JSON {"id": track ID, "matricula": "..."}), for when the card
                   cannot be read

The video shows students, so by default the server only listens on the Pi's
Tailscale address (reachable only from your own Tailscale devices), never on
every interface unless asked explicitly.
"""

from __future__ import annotations

import ipaddress
import json
import subprocess
import threading
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

BOUNDARY = "frame"
TAILSCALE_NET = ipaddress.ip_network("100.64.0.0/10")


def tailscale_ipv4() -> str | None:
    """This machine's Tailscale IPv4 address, or None if Tailscale is not up."""
    try:
        out = subprocess.run(
            ["tailscale", "ip", "-4"], capture_output=True, text=True, timeout=3, check=True
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    for line in out.split():
        try:
            if ipaddress.ip_address(line) in TAILSCALE_NET:
                return line
        except ValueError:
            continue
    return None


def resolve_host(requested: str | None) -> str:
    """Address to bind: the one requested, else Tailscale, else localhost only."""
    if requested:
        return requested
    ip = tailscale_ipv4()
    if ip:
        return ip
    print("[web] Tailscale address not found: listening on 127.0.0.1 only (use --web-host to change)")
    return "127.0.0.1"


class TypedIdentity:
    """A matrícula typed in the page, waiting for the detector loop to check it."""

    def __init__(self, track_id: int, text: str) -> None:
        self.track_id = track_id
        self.text = text
        self.result: tuple[bool, str] | None = None
        self._done = threading.Event()

    def answer(self, accepted: bool, message: str) -> None:
        self.result = (accepted, message)
        self._done.set()

    def wait(self, timeout: float) -> tuple[bool, str] | None:
        self._done.wait(timeout)
        return self.result


class FrameHub:
    """Latest annotated frame shared between the detector and the HTTP clients.

    Frames are only JPEG-encoded while somebody watches /stream; a snapshot
    request encodes the latest frame on demand.
    """

    def __init__(self, quality: int = 75, encoder: Callable | None = None) -> None:
        self.quality = quality
        self._encoder = encoder or self._cv2_encode
        self._cond = threading.Condition()
        self._frame = None
        self._frame_id = 0
        self._jpeg: bytes | None = None
        self._jpeg_id = 0
        self._seq = 0
        self._clients = 0
        self._status: dict = {}
        self._closed = False
        self._typed: list[TypedIdentity] = []

    def _cv2_encode(self, frame) -> bytes | None:
        import cv2  # lazy: keeps this module importable without OpenCV

        ok, buf = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, self.quality])
        return buf.tobytes() if ok else None

    @property
    def has_clients(self) -> bool:
        return self._clients > 0

    def publish(self, frame, status: dict | None = None) -> None:
        """Store a new annotated frame. The frame must not be modified afterwards."""
        with self._cond:
            self._frame = frame
            self._frame_id += 1
            frame_id = self._frame_id
            if status is not None:
                self._status = status
            watched = self._clients > 0
        jpeg = self._encoder(frame) if watched else None
        with self._cond:
            if jpeg is not None and frame_id > self._jpeg_id:
                self._jpeg, self._jpeg_id = jpeg, frame_id
                self._seq += 1
            self._cond.notify_all()

    def latest(self) -> bytes | None:
        """JPEG of the latest frame, encoding it now if nobody was watching."""
        with self._cond:
            frame, frame_id = self._frame, self._frame_id
            if self._jpeg is not None and self._jpeg_id == frame_id:
                return self._jpeg
        if frame is None:
            return None
        jpeg = self._encoder(frame)
        with self._cond:
            if jpeg is not None and frame_id > self._jpeg_id:
                self._jpeg, self._jpeg_id = jpeg, frame_id
        return jpeg

    def status(self) -> dict:
        with self._cond:
            return dict(self._status)

    def wait_next(self, last_seq: int, timeout: float = 5.0) -> tuple[int, bytes | None]:
        with self._cond:
            self._cond.wait_for(lambda: self._seq != last_seq or self._closed, timeout=timeout)
            return self._seq, (self._jpeg if self._seq != last_seq else None)

    def client_joined(self) -> None:
        with self._cond:
            self._clients += 1

    def client_left(self) -> None:
        with self._cond:
            self._clients -= 1

    def type_identity(self, track_id: int, text: str, timeout: float = 5.0) -> tuple[bool, str] | None:
        """Hand a typed matrícula to the detector loop and wait for its answer (None: no answer)."""
        request = TypedIdentity(track_id, text)
        with self._cond:
            self._typed.append(request)
        result = request.wait(timeout)
        if result is None:
            with self._cond:  # not taken in time: drop it, so it cannot apply after the page said so
                taken = request not in self._typed
                if not taken:
                    self._typed.remove(request)
            if taken:  # the loop is handling it right now: its answer is a moment away
                result = request.wait(timeout)
        return result

    def typed_identities(self) -> list[TypedIdentity]:
        """The typed matrículas not handled yet (the detector loop answers each one)."""
        with self._cond:
            typed, self._typed = self._typed, []
        return typed

    def close(self) -> None:
        with self._cond:
            self._closed = True
            self._cond.notify_all()

    @property
    def closed(self) -> bool:
        return self._closed


PAGE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Sentry live</title>
<style>
  body { margin: 0; font: 15px system-ui, sans-serif; background: #111; color: #eee; }
  main { max-width: 960px; margin: 0 auto; padding: 16px; }
  h1 { font-size: 18px; margin: 0 0 12px; }
  img { width: 100%; height: auto; background: #000; border-radius: 6px; display: block; }
  #stats { color: #aaa; margin: 8px 0; }
  ul { list-style: none; padding: 0; margin: 0; }
  li { padding: 6px 10px; margin: 4px 0; border-radius: 4px; background: #222; }
  .OK { border-left: 4px solid #3c3; } .MISSING { border-left: 4px solid #e33; }
  .UNVERIFIABLE { border-left: 4px solid #eb0; } .PENDING { border-left: 4px solid #888; }
  #card, #unknown { padding: 8px 10px; margin: 8px 0; border-radius: 4px; background: #0a4a8a; font-weight: 600; }
  #unknown { background: #6a5200; }
  form { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; margin: 12px 0; padding: 10px; background: #1c1c1c; border-radius: 6px; }
  form label { color: #aaa; }
  select, input, button { font: inherit; padding: 6px 8px; border-radius: 4px; border: 1px solid #444; background: #222; color: #eee; }
  input { width: 11ch; text-transform: uppercase; }
  button { background: #0a4a8a; border-color: #0a4a8a; cursor: pointer; }
  #typed-msg { flex-basis: 100%; color: #aaa; } #typed-msg.ok { color: #6d6; } #typed-msg.bad { color: #f77; }
</style>
</head>
<body>
<main>
  <h1>Sentry: PPE detection (live)</h1>
  <img src="/stream" alt="Live annotated stream">
  <div id="card" hidden>Credencial detectada, mantengala quieta</div>
  <div id="unknown" hidden></div>
  <div id="stats"></div>
  <ul id="people"></ul>
  <form id="typed" hidden>
    <label for="typed-id">Sin credencial legible:</label>
    <select id="typed-id"></select>
    <input id="typed-matricula" placeholder="A0XXXXXXX" maxlength="12" autocomplete="off" required>
    <button type="submit">Registrar matrícula</button>
    <div id="typed-msg"></div>
  </form>
</main>
<script>
async function refresh() {
  try {
    const s = await (await fetch('/status.json', {cache: 'no-store'})).json();
    document.getElementById('stats').textContent = s.stats || '';
    const card = document.getElementById('card');
    card.hidden = !(s.card_seen || s.taking_photo) || !!s.unregistered;
    card.textContent = s.taking_photo ? 'Tomando foto, no la mueva' : 'Credencial detectada, manténgala quieta';
    const unknown = document.getElementById('unknown');
    unknown.hidden = !s.unregistered;
    unknown.textContent = s.unregistered ? 'Matrícula ' + s.unregistered + ' no registrada' : '';
    const ul = document.getElementById('people');
    ul.replaceChildren(...(s.people || []).map(p => {
      const li = document.createElement('li');
      li.className = p.verdict;
      li.textContent = '#' + p.id + '  ' + p.verdict + (p.missing.length ? ': ' + p.missing.join(', ') : '');
      return li;
    }));
    const waiting = (s.people || []).filter(p => p.verdict === 'SIN_CREDENCIAL').map(p => String(p.id));
    const form = document.getElementById('typed');
    const select = document.getElementById('typed-id');
    form.hidden = !waiting.length && !document.getElementById('typed-msg').textContent;
    const chosen = select.value;
    if (waiting.join() !== [...select.options].map(o => o.value).join()) {
      select.replaceChildren(...waiting.map(id => new Option('#' + id, id)));
      if (waiting.includes(chosen)) select.value = chosen;
    }
  } catch (e) { /* detector restarting */ }
}
document.getElementById('typed').addEventListener('submit', async (e) => {
  e.preventDefault();
  const msg = document.getElementById('typed-msg');
  const input = document.getElementById('typed-matricula');
  const id = Number(document.getElementById('typed-id').value);
  if (!id) { msg.className = 'bad'; msg.textContent = 'Nadie espera credencial'; return; }
  try {
    const r = await fetch('/identify', {method: 'POST', headers: {'Content-Type': 'application/json'},
                                        body: JSON.stringify({id, matricula: input.value})});
    const answer = await r.json();
    msg.className = answer.ok ? 'ok' : 'bad';
    msg.textContent = answer.message;
    if (answer.ok) input.value = '';
  } catch (err) { msg.className = 'bad'; msg.textContent = 'Sin respuesta del detector'; }
  setTimeout(() => { msg.textContent = ''; msg.className = ''; }, 8000);
});
setInterval(refresh, 1000); refresh();
</script>
</body>
</html>
"""


def make_handler(hub: FrameHub) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def _send(self, code: int, ctype: str, body: bytes) -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:  # noqa: N802 (http.server API)
            path = self.path.split("?", 1)[0]
            if path == "/":
                self._send(200, "text/html; charset=utf-8", PAGE.encode())
            elif path == "/status.json":
                self._send(200, "application/json", json.dumps(hub.status()).encode())
            elif path == "/snapshot.jpg":
                jpeg = hub.latest()
                if jpeg is None:
                    self._send(503, "text/plain", b"No frame yet\n")
                else:
                    self._send(200, "image/jpeg", jpeg)
            elif path == "/stream":
                self._stream()
            else:
                self._send(404, "text/plain", b"Not found\n")

        def do_POST(self) -> None:  # noqa: N802 (http.server API)
            if self.path.split("?", 1)[0] != "/identify":
                self._send(404, "text/plain", b"Not found\n")
                return
            try:
                length = int(self.headers.get("Content-Length", 0))
                if not 0 < length <= 1024:
                    raise ValueError("bad length")
                body = json.loads(self.rfile.read(length))
                track_id, text = int(body["id"]), str(body["matricula"])
            except (ValueError, KeyError, TypeError):
                self._answer(400, False, "Petición no válida")
                return
            result = hub.type_identity(track_id, text)
            if result is None:
                self._answer(503, False, "El detector no respondió (¿está en marcha con --credential?)")
            else:
                self._answer(200 if result[0] else 422, *result)

        def _answer(self, code: int, ok: bool, message: str) -> None:
            self._send(code, "application/json", json.dumps({"ok": ok, "message": message}).encode())

        def _stream(self) -> None:
            self.send_response(200)
            self.send_header("Content-Type", f"multipart/x-mixed-replace; boundary={BOUNDARY}")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            hub.client_joined()
            seq = -1
            try:
                while not hub.closed:
                    seq, jpeg = hub.wait_next(seq)
                    if jpeg is None:
                        continue
                    self.wfile.write(
                        f"--{BOUNDARY}\r\nContent-Type: image/jpeg\r\n"
                        f"Content-Length: {len(jpeg)}\r\n\r\n".encode()
                    )
                    self.wfile.write(jpeg)
                    self.wfile.write(b"\r\n")
            except (BrokenPipeError, ConnectionResetError):
                pass
            finally:
                hub.client_left()

        def log_message(self, fmt: str, *args) -> None:
            pass  # keep the console for detector output

    return Handler


class WebViewer:
    def __init__(self, hub: FrameHub, host: str, port: int) -> None:
        self.hub = hub
        self.server = ThreadingHTTPServer((host, port), make_handler(hub))
        self.server.daemon_threads = True
        self._thread = threading.Thread(target=self.server.serve_forever, name="web-viewer", daemon=True)

    @property
    def url(self) -> str:
        host, port = self.server.server_address[:2]
        return f"http://{host}:{port}/"

    def start(self) -> "WebViewer":
        self._thread.start()
        print(f"[web] Live viewer at {self.url}")
        return self

    def stop(self) -> None:
        self.hub.close()
        self.server.shutdown()
        self.server.server_close()
