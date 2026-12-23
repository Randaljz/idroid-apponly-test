#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Viewer iDroid kita: turunan docker/web-panel.py upstream (GPL-3.0-or-later).

Tambahan: keyboard lokal (HID IDKB/IDKK), kirim teks, upload gambar/file
ke rootfs iOS (/data/root). Protokol panel: kernel/hostlink.h upstream.
"""

import argparse
import io
import os
import re
import json
import math
import socket
import struct
import threading
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

from PIL import Image

FRAME, POWER, TOUCH, KEY = 0x42464449, 0x57504449, 0x43544449, 0x594B4449
KB_DEVICE, KB_KEY = 0x424B4449, 0x4B4B4449  # 'IDKB', 'IDKK'
ROOTFS = os.environ.get('IDROID_ROOTFS', '/data/root')
MAX_UPLOAD = 200 << 20

HTML_PAGE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>iDroid (Docker)</title>
<style>
  * { box-sizing: border-box; user-select: none; -webkit-user-select: none; }
  body {
    margin: 0; background: #111; color: #eee; font-family: system-ui, -apple-system, sans-serif;
    display: flex; flex-direction: column; align-items: center; justify-content: center;
    min-height: 100vh; gap: 12px;
  }
  #stage {
    position: relative; background: #000; border-radius: 28px; overflow: hidden;
    box-shadow: 0 20px 60px rgba(0,0,0,0.7), 0 0 0 2px #333;
    max-height: 86vh; display: flex; align-items: center; justify-content: center;
  }
  #screen {
    display: block; max-height: 86vh; max-width: 92vw; width: auto; height: auto;
    touch-action: none; cursor: pointer;
  }
  #status {
    position: absolute; inset: 0; display: flex; align-items: center; justify-content: center;
    background: rgba(0,0,0,0.75); font-size: 15px; padding: 24px; text-align: center;
  }
  .bar { display: flex; gap: 8px; flex-wrap: wrap; justify-content: center; }
  button {
    background: #222; color: #eee; border: 1px solid #444; border-radius: 8px;
    padding: 8px 14px; font-size: 13px; cursor: pointer;
  }
  button:hover { background: #333; }
  .meta { font-size: 12px; color: #888; }
</style>
</head>
<body>
  <div id="stage">
    <img id="screen" src="/stream.mjpg" alt="iOS screen" draggable="false">
    <div id="status">Booting iOS... waiting for backboardd framebuffer</div>
  </div>
  <div class="bar">
    <button onclick="homeSwipe()">Home Swipe</button>
    <button onclick="sendKey('power')">Wake / Power</button>
    <button onclick="sendKey('volup')">Vol +</button>
    <button onclick="sendKey('voldown')">Vol -</button>
    <button onclick="controlCenter()">Control Center</button>
  </div>
  <div class="bar">
    <input id="text" placeholder="Ketik di sini pakai keyboard lokal, Enter = kirim ke iOS" style="min-width:320px;padding:8px;border-radius:8px;border:1px solid #444;background:#222;color:#eee">
    <button onclick="sendText()">Kirim teks</button>
  </div>
  <div class="bar">
    <input type="file" id="file" accept="image/*,.heic,.heif" style="color:#ccc">
    <button onclick="uploadFile('photos')">Upload ke Photos (DCIM)</button>
    <button onclick="uploadFile('files')">Upload file</button>
  </div>
  <div class="meta">Keyboard fisik langsung mengetik ke iOS saat halaman ini fokus. Klik dulu kolom teks di iOS.</div>
  <div class="meta" id="meta">Connecting...</div>
<script>
const img = document.getElementById('screen');
const statusEl = document.getElementById('status');
const metaEl = document.getElementById('meta');

let down = false;
const sendQueue = [];
let flushing = false;

function coords(e) {
  const r = img.getBoundingClientRect();
  return [
    Math.min(1, Math.max(0, (e.clientX - r.left) / r.width)),
    Math.min(1, Math.max(0, (e.clientY - r.top) / r.height)),
  ];
}

async function flushQueue() {
  if (flushing) return;
  flushing = true;
  try {
    while (sendQueue.length > 0) {
      const item = sendQueue.shift();
      try {
        await fetch(item.path, {
          method: 'POST',
          headers: {'Content-Type': 'application/json'},
          body: JSON.stringify(item.body),
        });
      } catch (_) {}
    }
  } finally {
    flushing = false;
  }
}

function post(path, body) {
  // Coalesce consecutive move events already queued while keeping down/up/cancel strictly ordered.
  if (
    path === '/api/touch' &&
    body.phase === 1 &&
    sendQueue.length > 0 &&
    sendQueue[sendQueue.length - 1].path === '/api/touch' &&
    sendQueue[sendQueue.length - 1].body.phase === 1
  ) {
    sendQueue[sendQueue.length - 1].body = body;
  } else {
    sendQueue.push({path, body});
  }
  flushQueue();
}

img.addEventListener('pointerdown', (e) => {
  e.preventDefault();
  img.setPointerCapture(e.pointerId);
  down = true;
  const [x, y] = coords(e);
  post('/api/touch', {phase: 0, x, y});
});
img.addEventListener('pointermove', (e) => {
  if (!down) return;
  const [x, y] = coords(e);
  post('/api/touch', {phase: 1, x, y});
});
function endPointer(e) {
  if (!down) return;
  down = false;
  const [x, y] = coords(e);
  post('/api/touch', {phase: 2, x, y});
}
img.addEventListener('pointerup', endPointer);
img.addEventListener('pointercancel', endPointer);

function sendKey(name) { post('/api/key', {name}); }
const textEl = document.getElementById('text');
async function sendText() {
  const t = textEl.value; if (!t) return;
  await fetch('/api/text', {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify({text:t})});
  textEl.value='';
}
textEl.addEventListener('keydown', (e)=>{ if(e.key==='Enter'){e.preventDefault();sendText();} e.stopPropagation(); });
const CODEMAP = {};
'ABCDEFGHIJKLMNOPQRSTUVWXYZ'.split('').forEach((c,i)=>CODEMAP['Key'+c]=0x04+i);
'123456789'.split('').forEach((c,i)=>CODEMAP['Digit'+c]=0x1E+i);
Object.assign(CODEMAP,{Digit0:0x27,Enter:0x28,Escape:0x29,Backspace:0x2A,Tab:0x2B,Space:0x2C,
Minus:0x2D,Equal:0x2E,BracketLeft:0x2F,BracketRight:0x30,Backslash:0x31,Semicolon:0x33,Quote:0x34,
Backquote:0x35,Comma:0x36,Period:0x37,Slash:0x38,CapsLock:0x39,Delete:0x4C,ArrowRight:0x4F,
ArrowLeft:0x50,ArrowDown:0x51,ArrowUp:0x52,Home:0x4A,End:0x4D,PageUp:0x4B,PageDown:0x4E,
ShiftLeft:0xE1,ShiftRight:0xE5,ControlLeft:0xE0,ControlRight:0xE4,AltLeft:0xE2,AltRight:0xE6,
MetaLeft:0xE3,MetaRight:0xE7});
for (const ev of ['keydown','keyup']) document.addEventListener(ev,(e)=>{
  if (e.target===textEl) return;
  const u=CODEMAP[e.code]; if(!u) return;
  e.preventDefault();
  post('/api/keyboard',{usage:u,down:ev==='keydown'?1:0});
});
async function uploadFile(dest){
  const f=document.getElementById('file').files[0];
  if(!f){metaEl.textContent='Pilih gambar dulu';return;}
  metaEl.textContent='Upload '+f.name+' ...';
  const r=await fetch('/api/upload?dest='+dest+'&name='+encodeURIComponent(f.name),
    {method:'POST',headers:{'Content-Type':'application/octet-stream'},body:f});
  metaEl.textContent='Upload: '+await r.text();
}
function homeSwipe() { post('/api/swipe', {x0: 0.5, y0: 0.995, x1: 0.5, y1: 0.4, duration: 0.25}); }
function controlCenter() { post('/api/swipe', {x0: 0.85, y0: 0.0, x1: 0.85, y1: 0.45, duration: 0.25}); }

async function pollStatus() {
  try {
    const r = await fetch('/api/status');
    const s = await r.json();
    if (s.frames > 0) {
      statusEl.style.display = 'none';
      metaEl.textContent = `Connected | ${s.width}x${s.height} | frame #${s.frames} | panel ${s.power ? 'on' : 'off'}`;
    } else {
      statusEl.style.display = 'flex';
      statusEl.textContent = s.connected
        ? 'Connected to panel link; waiting for first iOS frame...'
        : 'Booting iOS... waiting for backboardd panel link (port 27042)';
      metaEl.textContent = s.connected ? 'Waiting for first frame...' : 'Waiting for backboardd...';
    }
  } catch (e) {}
  setTimeout(pollStatus, 1000);
}
pollStatus();
</script>
</body>
</html>
"""

KEY_CODES = {
    "power": (0x0C, 0x30),
    "volup": (0x0C, 0xE9),
    "voldown": (0x0C, 0xEA),
    "home": (0x0C, 0x40),
}


def recv_exact(sock: socket.socket, n: int) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(min(1 << 20, n - len(buf)))
        if not chunk:
            raise EOFError("panel link closed")
        buf += chunk
    return bytes(buf)


def _build_charmap():
    m = {}
    for i, c in enumerate('abcdefghijklmnopqrstuvwxyz'):
        m[c] = (0x04 + i, False); m[c.upper()] = (0x04 + i, True)
    for i, c in enumerate('123456789'):
        m[c] = (0x1E + i, False)
    m['0'] = (0x27, False)
    for shifted, base in zip('!@#$%^&*()', '1234567890'):
        m[shifted] = (m[base][0], True)
    pairs = {'-':0x2D,'=':0x2E,'[':0x2F,']':0x30,'\\':0x31,';':0x33,"'":0x34,'`':0x35,',':0x36,'.':0x37,'/':0x38,' ':0x2C,'\n':0x28,'\t':0x2B}
    for c, u in pairs.items():
        m[c] = (u, False)
    for shifted, base in {'_':'-','+':'=','{':'[','}':']','|':'\\',':':';','"':"'",'~':'`','<':',','>':'.','?':'/'}.items():
        m[shifted] = (m[base][0], True)
    return m

CHARMAP = _build_charmap()


class PanelBridge:
    def __init__(self, host: str, port: int):
        self.host = host
        self.port = port
        self.lock = threading.Lock()
        self.cond = threading.Condition(self.lock)
        self.sock: socket.socket | None = None
        self.send_lock = threading.Lock()
        self.input_lock = threading.Lock()
        self.connected = False
        self.power = True
        self.width = 0
        self.height = 0
        self.frames = 0
        self.jpeg: bytes | None = None

    def start(self) -> None:
        t = threading.Thread(target=self._loop, daemon=True)
        t.start()

    def _loop(self) -> None:
        while True:
            s = None
            try:
                s = socket.create_connection((self.host, self.port), timeout=5.0)
                s.settimeout(None)
                with self.lock:
                    self.sock = s
                    self.connected = True
                self._attach_keyboard()
                while True:
                    magic, a, b, c = struct.unpack("<4I", recv_exact(s, 16))
                    if magic == FRAME:
                        rgba = recv_exact(s, a * b * 4)
                        img = Image.frombytes("RGBA", (a, b), rgba).convert("RGB")
                        # Scale down slightly if huge to keep MJPEG responsive
                        if a > 720:
                            nh = int(b * 720 / a)
                            img = img.resize((720, nh), Image.Resampling.BILINEAR)
                        out = io.BytesIO()
                        img.save(out, format="JPEG", quality=82)
                        jpg = out.getvalue()
                        with self.cond:
                            self.width = a
                            self.height = b
                            self.frames += 1
                            self.jpeg = jpg
                            self.cond.notify_all()
                    elif magic == POWER:
                        with self.lock:
                            self.power = bool(a)
            except Exception:
                with self.lock:
                    self.connected = False
                    self.sock = None
                if s is not None:
                    try:
                        s.close()
                    except Exception:
                        pass
                time.sleep(1.0)

    def send_raw(self, data: bytes) -> bool:
        with self.lock:
            s = self.sock
        if s is None:
            return False
        try:
            with self.send_lock:
                s.sendall(data)
            return True
        except Exception:
            return False

    def _send_touch(self, phase: int, x: float, y: float, finger: int = 1) -> bool:
        return self.send_raw(struct.pack("<IIIff", TOUCH, finger, phase, float(x), float(y)))

    def touch(self, phase: int, x: float, y: float, finger: int = 1) -> bool:
        with self.input_lock:
            return self._send_touch(phase, x, y, finger)

    def key(self, name: str) -> bool:
        if name not in KEY_CODES:
            return False
        page, usage = KEY_CODES[name]
        with self.input_lock:
            ok = self.send_raw(struct.pack("<IIIII", KEY, page, usage, 1, 0))
            if not ok:
                return False
            time.sleep(0.06)
            return self.send_raw(struct.pack("<IIIII", KEY, page, usage, 0, 0))

    def _attach_keyboard(self) -> None:
        # IDKB: magic, slot, DeviceInfo(vendor, product, flags, uuid[40], name[128]).
        # flags bit0 = present, bits 8..15 = modifier usages E0..E7 (hostlink.h).
        uuid = b'web-keyboard-0001'
        name = 'Web Keyboard'
        pkt = struct.pack('<IIIII', KB_DEVICE, 0, 0x05AC, 0x024F, 1 | 0xFF00)
        pkt += uuid.ljust(40, b'\0')[:40]
        pkt += name.encode().ljust(128, b'\0')[:128]
        self.send_raw(pkt)

    def keyboard_key(self, usage: int, down: bool) -> bool:
        if not 0 < usage <= 0xFF:
            return False
        return self.send_raw(struct.pack('<IIIII', KB_KEY, 0, 0x07, usage, 1 if down else 0))

    def type_text(self, text: str) -> int:
        sent = 0
        for ch in text[:2000]:
            mapped = CHARMAP.get(ch)
            if mapped is None:
                continue
            usage, shift = mapped
            if shift:
                self.keyboard_key(0xE1, True)
            self.keyboard_key(usage, True)
            time.sleep(0.012)
            self.keyboard_key(usage, False)
            if shift:
                self.keyboard_key(0xE1, False)
            time.sleep(0.012)
            sent += 1
        return sent

    def swipe(self, x0: float, y0: float, x1: float, y1: float, duration: float = 0.25) -> None:
        duration = max(0.02, min(float(duration), 5.0))
        steps = max(2, int(duration * 60))
        with self.input_lock:
            if not self._send_touch(0, x0, y0):
                return
            for i in range(1, steps + 1):
                t = i / steps
                time.sleep(duration / steps)
                self._send_touch(1, x0 + (x1 - x0) * t, y0 + (y1 - y0) * t)
            self._send_touch(2, x1, y1)


MAX_CONTROL_BODY = 1 << 20


class InvalidContentLength(ValueError):
    pass


class ContentTooLarge(ValueError):
    pass


class InvalidControl(ValueError):
    """A control request whose body names something the panel cannot use."""


def control_number(data: dict, key: str, default, low: float, high: float):
    """The number `key` of a control body, or InvalidControl saying what is wrong with it."""
    value = data.get(key, default)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise InvalidControl(f"{key} is not a number")
    if not math.isfinite(value) or not low <= value <= high:
        raise InvalidControl(f"{key} is outside {low:g}..{high:g}")
    return value


def parse_content_length(value: str | None) -> int:
    """Length of a JSON control request; reject missing, invalid, negative or huge values."""
    if value is None:
        raise InvalidContentLength("missing Content-Length")
    value = value.strip()
    if not value or not value.isascii() or not value.isdigit():
        raise InvalidContentLength("invalid Content-Length")
    # Bound the digits before int(): Python 3.11+ refuses very long digit strings itself
    # (ValueError, not our error type), and leading zeros count toward that limit. A body
    # over MAX_CONTROL_BODY is rejected whatever the remaining digits are.
    digits = value.lstrip("0") or "0"
    if len(digits) > len(str(MAX_CONTROL_BODY)):
        raise ContentTooLarge("control request body too large")
    length = int(digits)
    if length > MAX_CONTROL_BODY:
        raise ContentTooLarge("control request body too large")
    return length


def _host_matches(url_header: str, host_header: str) -> bool:
    parsed = urlparse(url_header)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return False
    return parsed.netloc.lower() == host_header.strip().lower()


def _reject_constant(name: str):
    raise InvalidControl(f"{name} is not a number the panel can use")


def make_handler(bridge: PanelBridge):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *args):
            pass

        def _same_origin_ok(self) -> bool:
            host = self.headers.get("Host", "").strip()
            if not host:
                return False
            sec_fetch_site = self.headers.get("Sec-Fetch-Site")
            if sec_fetch_site is not None and sec_fetch_site.strip().lower() != "same-origin":
                return False
            origin = self.headers.get("Origin")
            if origin is not None:
                if origin.strip().lower() == "null" or not _host_matches(origin, host):
                    return False
            else:
                referer = self.headers.get("Referer")
                if referer is not None and not _host_matches(referer, host):
                    return False
            ctype = self.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
            if ctype not in ("application/json", "application/octet-stream"):
                return False
            return True

        def _upload(self, n: int):
            from urllib.parse import parse_qs
            q = parse_qs(urlparse(self.path).query)
            dest = (q.get("dest") or ["photos"])[0]
            name = os.path.basename((q.get("name") or ["upload.jpg"])[0])
            name = re.sub(r"[^A-Za-z0-9._-]", "_", name) or "upload.jpg"
            data = self.rfile.read(n)
            media = os.path.join(ROOTFS, "private/var/mobile/Media")
            written = []
            if dest == "photos":
                ext = os.path.splitext(name)[1].lower() or ".jpg"
                if ext not in (".jpg", ".jpeg", ".png", ".heic", ".heif", ".gif", ".webp"):
                    ext = ".jpg"
                d = os.path.join(media, "DCIM/100APPLE")
                os.makedirs(d, exist_ok=True)
                i = 1
                while os.path.exists(os.path.join(d, f"IMG_{i:04d}{ext}")):
                    i += 1
                target = os.path.join(d, f"IMG_{i:04d}{ext}")
            else:
                d = os.path.join(media, "iDroidShare")
                os.makedirs(d, exist_ok=True)
                target = os.path.join(d, name)
            with open(target, "wb") as f:
                f.write(data)
            try:
                os.chown(target, 501, 501)  # mobile user di iOS
            except OSError:
                pass
            written.append(target.replace(ROOTFS, ""))
            # Salinan kedua di iDroidShare agar mudah ditemukan/dipindah.
            if dest == "photos":
                d2 = os.path.join(media, "iDroidShare")
                os.makedirs(d2, exist_ok=True)
                t2 = os.path.join(d2, name)
                with open(t2, "wb") as f:
                    f.write(data)
                try:
                    os.chown(t2, 501, 501)
                except OSError:
                    pass
                written.append(t2.replace(ROOTFS, ""))
            body = ("tersimpan " + str(len(data)) + " byte ke " + ", ".join(written)).encode()
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.path in ("/", "/index.html"):
                body = HTML_PAGE.encode("utf-8")
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            elif self.path == "/api/status":
                with bridge.lock:
                    payload = json.dumps(
                        {
                            "connected": bridge.connected,
                            "power": bridge.power,
                            "width": bridge.width,
                            "height": bridge.height,
                            "frames": bridge.frames,
                        }
                    ).encode("utf-8")
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
            elif self.path == "/frame.jpg":
                with bridge.lock:
                    jpg = bridge.jpeg
                if not jpg:
                    self.send_error(HTTPStatus.SERVICE_UNAVAILABLE, "no frame yet")
                    return
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "image/jpeg")
                self.send_header("Content-Length", str(len(jpg)))
                self.end_headers()
                self.wfile.write(jpg)
            elif self.path == "/stream.mjpg":
                self.close_connection = True
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Connection", "close")
                self.end_headers()
                last_seq = -1
                try:
                    while True:
                        with bridge.cond:
                            while bridge.frames == last_seq or bridge.jpeg is None:
                                bridge.cond.wait(timeout=2.0)
                            jpg = bridge.jpeg
                            last_seq = bridge.frames
                        self.wfile.write(
                            b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: "
                            + str(len(jpg)).encode()
                            + b"\r\n\r\n"
                            + jpg
                            + b"\r\n"
                        )
                        self.wfile.flush()
                except Exception:
                    pass
            else:
                self.send_error(HTTPStatus.NOT_FOUND)

        def do_POST(self):
            if not self._same_origin_ok():
                self.send_error(HTTPStatus.FORBIDDEN, "cross-origin or non-JSON control request rejected")
                return
            try:
                if self.path.startswith("/api/upload"):
                    n = int(self.headers.get("Content-Length") or 0)
                    if n <= 0 or n > MAX_UPLOAD:
                        raise ContentTooLarge("upload kosong atau lebih dari 200 MB")
                else:
                    n = parse_content_length(self.headers.get("Content-Length"))
            except ContentTooLarge as e:
                self.send_error(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, str(e))
                return
            except InvalidContentLength as e:
                self.send_error(HTTPStatus.BAD_REQUEST, str(e))
                return
            if self.path.startswith("/api/upload"):
                self._upload(n)
                return
            raw = self.rfile.read(n) if n > 0 else b""
            try:
                # NaN and Infinity are not JSON, and the panel cannot use them.
                data = json.loads(raw.decode("utf-8"), parse_constant=_reject_constant)
            except InvalidControl as e:
                self.send_error(HTTPStatus.BAD_REQUEST, str(e))
                return
            except Exception:
                self.send_error(HTTPStatus.BAD_REQUEST, "control body is not JSON")
                return
            if not isinstance(data, dict):
                self.send_error(HTTPStatus.BAD_REQUEST, "control body is not a JSON object")
                return
            try:
                if self.path == "/api/touch":
                    phase = int(control_number(data, "phase", 0, 0, 3))
                    bridge.touch(phase, control_number(data, "x", 0.5, 0.0, 1.0),
                                 control_number(data, "y", 0.5, 0.0, 1.0))
                elif self.path == "/api/key":
                    name = data.get("name", "")
                    if not isinstance(name, str) or name not in KEY_CODES:
                        raise InvalidControl(f"unknown key: {name!r}")
                    bridge.key(name)
                elif self.path == "/api/keyboard":
                    usage = int(control_number(data, "usage", 0, 1, 255))
                    bridge.keyboard_key(usage, bool(control_number(data, "down", 0, 0, 1)))
                elif self.path == "/api/text":
                    text = data.get("text", "")
                    if not isinstance(text, str):
                        raise InvalidControl("text bukan string")
                    bridge.type_text(text)
                elif self.path == "/api/swipe":
                    bridge.swipe(
                        control_number(data, "x0", 0.5, 0.0, 1.0),
                        control_number(data, "y0", 0.99, 0.0, 1.0),
                        control_number(data, "x1", 0.5, 0.0, 1.0),
                        control_number(data, "y1", 0.4, 0.0, 1.0),
                        control_number(data, "duration", 0.25, 0.0, 60.0),
                    )
                else:
                    self.send_error(HTTPStatus.NOT_FOUND)
                    return
            except InvalidControl as e:
                self.send_error(HTTPStatus.BAD_REQUEST, str(e))
                return
            self.send_response(HTTPStatus.NO_CONTENT)
            self.send_header("Content-Length", "0")
            self.end_headers()

    return Handler


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--panel-host", default="127.0.0.1")
    ap.add_argument("--panel-port", type=int, default=27042)
    ap.add_argument("--listen-host", default="0.0.0.0")
    ap.add_argument("--listen-port", type=int, default=8080)
    args = ap.parse_args()

    bridge = PanelBridge(args.panel_host, args.panel_port)
    bridge.start()
    srv = ThreadingHTTPServer((args.listen_host, args.listen_port), make_handler(bridge))
    print(f"[web-panel] listening on http://{args.listen_host}:{args.listen_port}", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
