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


PAGE = """<!DOCTYPE html>
<html lang="es">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Entrada al laboratorio</title>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link href="https://fonts.googleapis.com/css2?family=Archivo:wdth,wght@62..125,400..800&display=swap" rel="stylesheet">
<style>
/* Same look as the lab-monitor dashboard (lab-monitor/static/index.html), without its admin controls. */
:root{
  color-scheme:dark;
  --paper:#1A2120;
  --surface:#232C2A;
  --raise:#2C3734;
  --ink:#E7EDEA;
  --muted:#9CABA5;
  --line:#35413D;
  --safe:#22A874;
  --hazard:#F2B705;
  --tape:#141917;
  --stop:#F0544D;
  --frame:var(--safe);
}
*,*::before,*::after{box-sizing:border-box;margin:0}
html{background:var(--paper)}
body{min-height:100vh;background:var(--paper);color:var(--ink);font:400 16px/1.5 Archivo,system-ui,sans-serif;padding:28px 24px 48px}
button,input{font:inherit;color:inherit}
button{cursor:pointer;border:0;background:none}
button:disabled{cursor:not-allowed;opacity:.55}
:focus-visible{outline:3px solid var(--ink);outline-offset:3px}
[hidden]{display:none!important}

.wrap{max-width:1160px;margin:0 auto}

.top{display:flex;align-items:center;justify-content:space-between;gap:16px;flex-wrap:wrap;margin-bottom:22px}
h1{font-size:clamp(24px,3.2vw,34px);font-weight:800;font-stretch:125%;letter-spacing:-.01em;line-height:1.1}
.status{display:inline-flex;align-items:center;gap:8px;font-weight:600;font-size:15px;padding:7px 14px 7px 12px;border-radius:99px;background:var(--surface);border:1px solid var(--line)}
.status::before{content:"";width:10px;height:10px;border-radius:50%;background:var(--frame)}
.status.lost::before{background:var(--stop)}

.stage{display:grid;grid-template-columns:minmax(0,1fr) 300px;gap:22px;align-items:start}
.frame{width:min(100%,calc((100vh - 330px) * 4 / 3));min-width:min(100%,420px);justify-self:center}
.cam{position:relative;aspect-ratio:4/3;width:100%;background:#0C100F;border-radius:14px;overflow:hidden;display:grid;place-items:center}
.cam img{position:absolute;inset:0;width:100%;height:100%;object-fit:contain;object-position:center;display:block}
.ph{position:absolute;inset:0;display:flex;flex-direction:column;align-items:center;justify-content:center;gap:12px;padding:24px;text-align:center;color:#C9D1CD;max-width:42ch;margin:auto}
.ph svg{width:44px;height:44px;opacity:.7}
.ph strong{color:#fff;font-weight:600;font-size:17px}

.rail{background:var(--surface);border:1px solid var(--line);border-radius:18px;display:flex;flex-direction:column}
.rail>*+*{border-top:1px solid var(--line)}
.block{padding:20px}
.count{display:flex;align-items:baseline;justify-content:space-between;gap:12px}
.count b{font-size:56px;font-weight:700;font-stretch:110%;line-height:1;font-variant-numeric:tabular-nums}
.count span{color:var(--muted)}
.people-block{display:flex;flex-direction:column;gap:14px}
.missing{list-style:none;padding:0;margin:0;display:flex;flex-direction:column;gap:6px}
.missing li{display:flex;justify-content:space-between;gap:12px;color:var(--muted)}
.missing b{font-weight:600;color:var(--ink);font-variant-numeric:tabular-nums}
.missing li.bad,.missing li.bad b{color:var(--hazard)}
.signal{font-size:14px;color:var(--muted)}
.signal.lost{color:var(--stop)}
.read{display:flex;flex-direction:column;gap:2px;padding:12px 14px;border-radius:12px;background:#163D2E;border-left:4px solid var(--safe)}
.read strong{font-weight:700;font-size:17px}
.read span{color:#BFE3D2;font-variant-numeric:tabular-nums}
.read.warn{background:#3D3416;border-left-color:var(--hazard)}
.read.warn span{color:#EBDDB0}

.manual{margin-top:30px}
.manual h2{font-size:18px;font-weight:700;margin-bottom:4px}
.sum{color:var(--muted);margin-bottom:12px}
.reg{display:flex;gap:10px;align-items:flex-end;flex-wrap:wrap;padding:16px 18px;background:var(--surface);border:1px solid var(--line);border-radius:14px}
.reg label{display:flex;flex-direction:column;gap:6px;font-weight:600;font-size:14px}
.reg input{padding:10px 12px;border:1px solid var(--line);border-radius:10px;background:var(--paper);font-weight:400;font-size:16px}
.reg #matricula{width:14ch;text-transform:uppercase;font-variant-numeric:tabular-nums}
.reg .who{display:flex;flex-direction:column;gap:6px;font-weight:600;font-size:14px}
.reg .who div{display:flex;gap:6px;flex-wrap:wrap}
.chip{padding:9px 14px;border-radius:10px;border:1px solid var(--line);background:var(--paper);font-weight:600}
.chip[aria-pressed="true"]{background:var(--hazard);border-color:var(--hazard);color:var(--tape)}
.btn{padding:10px 18px;border-radius:10px;background:var(--ink);color:var(--paper);font-weight:600}
.reg .msg{flex-basis:100%;font-size:14px;color:var(--muted)}
.reg .msg.err{color:var(--stop)}
.reg .msg.ok{color:var(--safe)}

@media (max-width:880px){
  body{padding:16px 16px 40px}
  .stage{grid-template-columns:1fr}}
@media (prefers-reduced-motion:reduce){
  *{transition:none!important;animation:none!important}
}
</style>
</head>
<body>
<div class="wrap">

  <header class="top">
    <h1>Entrada al laboratorio</h1>
    <span class="status" id="status" role="status">Conectando…</span>
  </header>

  <section class="stage">
    <div class="frame">
      <div class="cam">
        <img id="camImg" src="/stream" alt="Cámara de la entrada con la detección del equipo">
        <div class="ph" id="camPh" hidden>
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M23 7l-7 5 7 5V7z"/><rect x="1" y="5" width="15" height="14" rx="2"/></svg>
          <strong>La cámara no envía imagen</strong>
          <span>Avise al responsable del laboratorio.</span>
        </div>
      </div>
    </div>

    <aside class="rail">
      <div class="block people-block">
        <div class="count">
          <span>Personas en cámara</span>
          <b id="people">0</b>
        </div>
        <ul class="missing" aria-label="Equipo que falta ahora">
          <li id="noCoatRow">Sin bata <b id="noCoat">0</b></li>
          <li id="noIdRow">Sin credencial <b id="noId">0</b></li>
        </ul>
        <div class="read warn" id="notice" role="status" hidden>
          <strong id="noticeTitle"></strong>
          <span id="noticeText"></span>
        </div>
        <span class="signal" id="signal" role="status"></span>
      </div>
    </aside>
  </section>

  <section class="manual">
    <h2>¿Su credencial no se lee?</h2>
    <p class="sum">Escriba su matrícula mientras está frente a la cámara.</p>
    <form class="reg" id="typed">
      <div class="who" id="who" hidden>
        Su número en la imagen
        <div id="whoChips"></div>
      </div>
      <label>Matrícula
        <input id="matricula" maxlength="12" placeholder="A01234567" autocomplete="off" disabled>
      </label>
      <button class="btn" id="send" disabled>Registrar matrícula</button>
      <span class="msg" id="msg" role="status">Colóquese frente a la cámara para escribir su matrícula.</span>
    </form>
  </section>
</div>

<script>
const $ = id => document.getElementById(id);
let chosen = null, waiting = [], typedNotice = null;

function lost(s) { return s.age === null || s.age > 5; }

function notice(s) {
  if (typedNotice) return typedNotice;
  if (s.unregistered) return ['warn', 'Matrícula no registrada', s.unregistered];
  if (s.taking_photo) return ['warn', 'Tomando foto', 'No mueva la credencial'];
  if (s.card_seen && waiting.length) return ['warn', 'Credencial detectada', 'Manténgala quieta'];
  if (waiting.length) return ['warn', 'Muestre su credencial', 'De frente a la cámara, con la matrícula visible'];
  if (s.entrance === 'PASS') return ['ok', 'Puede pasar', 'Credencial aceptada y bata puesta'];
  if (s.entrance === 'MISSING') return ['warn', 'Póngase la bata', 'Credencial aceptada, pero no lleva la bata'];
  if (s.entrance === 'CHECKING') return ['warn', 'Credencial aceptada', 'Revisando la bata, no se mueva'];
  return null;
}

function updateWho() {
  if (!waiting.includes(chosen)) chosen = waiting.length === 1 ? waiting[0] : null;
  $('who').hidden = waiting.length < 2;
  $('whoChips').replaceChildren(...waiting.map(id => {
    const b = document.createElement('button');
    b.type = 'button'; b.className = 'chip'; b.textContent = '#' + id;
    b.setAttribute('aria-pressed', String(id === chosen));
    b.onclick = () => { chosen = id; updateWho(); };
    return b;
  }));
  $('matricula').disabled = !waiting.length;
  $('send').disabled = !waiting.length || chosen === null;
  if (!$('msg').classList.contains('ok') && !$('msg').classList.contains('err')) {
    $('msg').textContent = !waiting.length ? 'Colóquese frente a la cámara para escribir su matrícula.'
        : chosen === null ? 'Elija su número en la imagen.' : 'A0 o L0 seguida de 7 dígitos.';
  }
}

function count(id, n) {
  $(id).textContent = n;
  $(id + 'Row').classList.toggle('bad', n > 0);
}

async function refresh() {
  let s;
  try { s = await (await fetch('/status.json', {cache: 'no-store'})).json(); }
  catch (e) { s = {age: null}; }
  const noSignal = lost(s), people = noSignal ? [] : (s.people || []);

  $('camPh').hidden = !noSignal;
  $('status').classList.toggle('lost', noSignal);
  $('status').textContent = noSignal ? 'Sin señal' : 'Sistema activo';

  $('people').textContent = noSignal ? '–' : people.length;
  count('noCoat', people.filter(p => p.missing.includes('coat')).length);
  count('noId', people.filter(p => p.verdict === 'SIN_CREDENCIAL').length);

  const next = people.filter(p => p.verdict === 'SIN_CREDENCIAL').map(p => p.id);
  if (next.join() !== waiting.join()) { waiting = next; updateWho(); }

  const n = noSignal ? null : notice(s);
  $('notice').hidden = !n;
  if (n) {
    $('notice').className = n[0] === 'ok' ? 'read' : 'read warn';
    $('noticeTitle').textContent = n[1];
    $('noticeText').textContent = n[2];
  }
  const sig = $('signal');
  sig.classList.toggle('lost', noSignal);
  sig.textContent = noSignal ? 'La cámara no envía imagen: avise al responsable'
      : people.some(p => p.verdict === 'PENDING') ? 'Verificando el equipo…' : '';
}

$('typed').addEventListener('submit', async e => {
  e.preventDefault();
  if (chosen === null) return;
  const msg = $('msg');
  $('send').disabled = true;
  try {
    const r = await fetch('/identify', {method: 'POST', headers: {'Content-Type': 'application/json'},
                                        body: JSON.stringify({id: chosen, matricula: $('matricula').value})});
    const a = await r.json();
    msg.className = 'msg ' + (a.ok ? 'ok' : 'err');
    msg.textContent = a.message;
    if (a.ok) {
      $('matricula').value = '';
      typedNotice = ['ok', 'Matrícula registrada', 'Ahora se revisa la bata'];
    }
  } catch (err) {
    msg.className = 'msg err';
    msg.textContent = 'El detector no respondió. Intente de nuevo.';
  }
  setTimeout(() => { msg.className = 'msg'; typedNotice = null; updateWho(); }, 6000);
  updateWho();
  refresh();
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
