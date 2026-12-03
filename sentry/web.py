"""Live web viewer: the annotated stream as MJPEG, viewable in any browser.

Routes:
    /              the entrance page for students: the live video, what to do
                   next, and a field to type their matrícula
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
import time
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
        self._status_at: float | None = None
        self._clock = time.monotonic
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
                self._status_at = self._clock()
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
        """The latest status, with `age`: seconds since it was published (None: never)."""
        with self._cond:
            age = None if self._status_at is None else round(self._clock() - self._status_at, 1)
            return {**self._status, "age": age}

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
<html lang="es">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Entrada al laboratorio</title>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link href="https://fonts.googleapis.com/css2?family=Atkinson+Hyperlegible:wght@400;700&display=swap" rel="stylesheet">
<style>
  :root {
    --page: #e6eaee; --panel: #ffffff; --ink: #18232e; --muted: #5b6875; --line: #c9d1d9;
    --ok: #1d7f45; --wait: #b26a00; --bad: #c0262d; --info: #1f5fa8;
    --state: var(--info);
  }
  * { box-sizing: border-box; }
  html, body { height: 100%; }
  body {
    margin: 0; background: var(--page); color: var(--ink);
    font: 18px/1.4 "Atkinson Hyperlegible", system-ui, sans-serif;
    display: grid; grid-template-rows: minmax(0, 1fr) auto;
  }
  .view { min-height: 0; padding: 16px 16px 0; display: flex; justify-content: center; }
  .frame {
    position: relative; height: 100%; max-width: 100%; aspect-ratio: 3 / 4;
    background: #000; border-radius: 10px 10px 0 0; overflow: hidden;
  }
  .frame img { width: 100%; height: 100%; object-fit: contain; display: block; }
  .frame p {
    position: absolute; inset: 0; margin: 0; display: grid; place-items: center; padding: 24px;
    color: #c9d1d9; text-align: center;
  }
  [hidden] { display: none !important; }
  .panel {
    background: var(--panel); border-top: 8px solid var(--state);
    padding: 18px 16px 22px; transition: border-color .3s;
  }
  .inner { max-width: 760px; margin: 0 auto; }
  #status { margin: 0; font-size: clamp(26px, 4.5vw, 40px); font-weight: 700; line-height: 1.15; color: var(--state); }
  #hint { margin: 6px 0 0; color: var(--muted); min-height: 1.4em; }
  form { margin-top: 18px; padding-top: 16px; border-top: 1px solid var(--line); }
  form > label { display: block; font-weight: 700; margin-bottom: 8px; }
  .row { display: flex; flex-wrap: wrap; gap: 10px; }
  input {
    flex: 1 1 12ch; min-width: 0; font: inherit; font-size: 26px; letter-spacing: .08em;
    padding: 10px 14px; border: 2px solid var(--line); border-radius: 8px; color: var(--ink);
    text-transform: uppercase; font-variant-numeric: tabular-nums;
  }
  input::placeholder { color: #a3adb7; letter-spacing: .08em; }
  button {
    font: inherit; font-weight: 700; padding: 10px 22px; border-radius: 8px; border: 2px solid var(--ink);
    background: var(--ink); color: #fff; cursor: pointer;
  }
  button:disabled, input:disabled { opacity: .45; cursor: not-allowed; }
  :focus-visible { outline: 3px solid var(--info); outline-offset: 2px; }
  #who { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; margin-bottom: 10px; color: var(--muted); }
  #who button { background: var(--panel); color: var(--ink); padding: 6px 16px; }
  #who button[aria-pressed="true"] { background: var(--wait); border-color: var(--wait); color: #fff; }
  @media (max-height: 560px) { .panel { padding-top: 10px; } form { margin-top: 10px; padding-top: 10px; } }
  @media (prefers-reduced-motion: reduce) { .panel { transition: none; } }
</style>
</head>
<body>
<main class="view">
  <div class="frame">
    <img id="cam" src="/stream" alt="Cámara de la entrada con la detección del equipo">
    <p id="nocam" hidden>La cámara no envía imagen</p>
  </div>
</main>
<section class="panel" aria-live="polite">
  <div class="inner">
    <p id="status">Conectando con la cámara…</p>
    <p id="hint"></p>
    <form id="typed">
      <label for="matricula">¿Su credencial no se lee? Escriba su matrícula</label>
      <div id="who" hidden></div>
      <div class="row">
        <input id="matricula" placeholder="A01234567" maxlength="12" autocomplete="off" inputmode="text" disabled>
        <button id="send" type="submit" disabled>Registrar</button>
      </div>
    </form>
  </div>
</section>
<script>
const ITEMS = {coat: 'bata', glasses: 'lentes de seguridad', boots: 'botas'};
const $ = id => document.getElementById(id);
let chosen = null, waiting = [], reply = null;

function state(s) {
  if (s.age === null || s.age > 5) return ['bad', 'La cámara no envía imagen', 'Avise al responsable del laboratorio.'];
  if (reply) return reply;
  if (s.unregistered) return ['bad', 'Matrícula ' + s.unregistered + ' no registrada', 'Pida al responsable que la registre.'];
  if (s.taking_photo) return ['info', 'Tomando foto, no mueva la credencial', ''];
  if (s.card_seen) return ['info', 'Credencial detectada, manténgala quieta', ''];
  const people = s.people || [];
  if (waiting.length) return ['wait', 'Muestre su credencial a la cámara', 'Sosténgala de frente, con la matrícula visible.'];
  const missing = [...new Set(people.flatMap(p => p.missing))];
  if (missing.length) return ['bad', 'Falta: ' + missing.map(m => ITEMS[m] || m).join(', '), 'Póngase el equipo antes de entrar.'];
  if (people.some(p => p.verdict === 'PENDING')) return ['info', 'Verificando el equipo…', ''];
  if (people.length) return ['ok', 'Equipo completo, puede pasar', ''];
  return ['info', 'Colóquese frente a la cámara', ''];
}

function show([kind, text, hint]) {
  document.documentElement.style.setProperty('--state', 'var(--' + kind + ')');
  $('status').textContent = text;
  $('hint').textContent = hint;
}

function updateWho() {
  if (!waiting.includes(chosen)) chosen = waiting.length === 1 ? waiting[0] : null;
  const who = $('who');
  who.hidden = waiting.length < 2;
  if (!who.hidden) {
    const label = document.createElement('span');
    label.textContent = 'Elija su número en la imagen:';
    who.replaceChildren(label, ...waiting.map(id => {
      const b = document.createElement('button');
      b.type = 'button'; b.textContent = '#' + id;
      b.setAttribute('aria-pressed', String(id === chosen));
      b.onclick = () => { chosen = id; updateWho(); };
      return b;
    }));
  }
  const off = !waiting.length;
  $('matricula').disabled = off;
  $('send').disabled = off || chosen === null;
  $('matricula').placeholder = off ? 'Colóquese frente a la cámara' : 'A01234567';
}

async function refresh() {
  let s;
  try { s = await (await fetch('/status.json', {cache: 'no-store'})).json(); }
  catch (e) { s = {age: null}; }
  $('nocam').hidden = !(s.age === null || s.age > 5);
  const next = (s.people || []).filter(p => p.verdict === 'SIN_CREDENCIAL').map(p => p.id);
  if (next.join() !== waiting.join()) { waiting = next; updateWho(); }
  show(state(s));
}

$('typed').addEventListener('submit', async e => {
  e.preventDefault();
  if (chosen === null) return;
  $('send').disabled = true;
  try {
    const r = await fetch('/identify', {method: 'POST', headers: {'Content-Type': 'application/json'},
                                        body: JSON.stringify({id: chosen, matricula: $('matricula').value})});
    const a = await r.json();
    reply = a.ok ? ['ok', a.message, 'Ya puede pasar si lleva su equipo.'] : ['bad', a.message, 'Revise la matrícula e intente de nuevo.'];
    if (a.ok) $('matricula').value = '';
  } catch (err) {
    reply = ['bad', 'Sin respuesta del detector', 'Intente de nuevo en unos segundos.'];
  }
  show(reply);
  setTimeout(() => { reply = null; refresh(); }, 6000);
  updateWho();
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
