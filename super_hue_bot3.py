import os, requests, json, io, time, ctypes, threading, socket
import cv2
import pyautogui
import pygetwindow as gw
from PIL import Image, ImageDraw, ImageFont
from http.server import HTTPServer, BaseHTTPRequestHandler

# Enable DPI awareness for correct screen coordinates
ctypes.windll.user32.SetProcessDPIAware()

# --- Credenciales: se leen en runtime, NUNCA hardcodeadas ---------------------
# Fuente de verdad: variables de entorno. En desarrollo se pueden poner en un
# archivo .env junto a este script (ignorado por git). La copia maestra vive en
# la boveda admira-vault (Cloudflare KV); en mac:
#   export BOT_TOKEN="$(~/Claude/admira-vault/vault-get.sh ADMIRABOT_BOT_TOKEN)"
#   export HUE_API="$(~/Claude/admira-vault/vault-get.sh ADMIRABOT_HUE_API)"
#   export CHAT_ID="$(~/Claude/admira-vault/vault-get.sh ADMIRABOT_CHAT_ID)"
def _load_dotenv():
    """Carga KEY=VALUE desde un .env junto al script, si existe. Sin dependencias.
    No sobrescribe variables ya presentes en el entorno."""
    env_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")
    if not os.path.exists(env_path):
        return
    with open(env_path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, val = line.partition("=")
            os.environ.setdefault(key.strip(), val.strip().strip('"').strip("'"))

def _require_env(name):
    val = os.environ.get(name)
    if not val:
        raise SystemExit(
            f"✗ Falta la credencial '{name}'. Definela como variable de entorno "
            f"o en un archivo .env junto al script (ver .env.example). "
            f"Las credenciales NO deben hardcodearse en el codigo.")
    return val

_load_dotenv()
BOT_TOKEN = _require_env("BOT_TOKEN")
CHAT_ID = _require_env("CHAT_ID")
HUE_API = _require_env("HUE_API")
BOT_API = f"https://api.telegram.org/bot{BOT_TOKEN}"

ALL_LIGHTS = {"1":"BULB 1","2":"BULB 2","3":"BULB 3","4":"BULB 4","5":"PLAY DER","6":"PLAY IZQ","7":"PROYECTOR","8":"COMEDOR","9":"DESPACHO"}
MAIN = {"7":"PROYECTOR","8":"COMEDOR","9":"DESPACHO"}
MAIN_ORDER = ["7","8","9"]
CAM_INDEX = 0
CAM_BACKEND = cv2.CAP_MSMF

# (PTZ is now controlled via Insta360 Link Controller UI automation)

# Camera presets - positions relative to window (col, row) in a 4-column grid
# Positions are calculated dynamically from window geometry
CAM_PRESETS = {
    "beta":       {"icon": "🧪", "name": "Beta",       "col": 0, "row": 0},
    "principal":  {"icon": "🏠", "name": "Principal",   "col": 1, "row": 0},
    "whiteboard": {"icon": "📋", "name": "Whiteboard",  "col": 2, "row": 0},
    "3ver":       {"icon": "3️⃣",  "name": "3 Ver",      "col": 3, "row": 0},
    "4ver":       {"icon": "4️⃣",  "name": "4 Ver",      "col": 0, "row": 1},
    "platform":   {"icon": "🕹️", "name": "Platform",    "col": 1, "row": 1},
    "arcade":     {"icon": "👾", "name": "Arcade",      "col": 2, "row": 1},
    "doom":       {"icon": "💀", "name": "Doom",        "col": 3, "row": 1},
    "6ver":       {"icon": "6️⃣",  "name": "6 Ver",      "col": 0, "row": 2},
    "5ver":       {"icon": "5️⃣",  "name": "5 Ver",      "col": 1, "row": 2},
}

def get_preset_click_pos(win, col, row):
    """Calculate absolute click position for a preset given window geometry.
    Presets are in right panel, 4 columns, ~160px spacing, starting from right edge."""
    wl, wt, ww, wh = win.left, win.top, win.width, win.height
    # Right panel: presets are anchored from the right edge of the window
    # From calibration: col offsets from right edge = [463, 339, 219, 73]
    # Row offsets from top = fractions [0.316, 0.431, 0.546]
    col_from_right = [463, 339, 219, 73]
    row_fracs = [0.316, 0.431, 0.546]
    abs_x = wl + ww - col_from_right[col]
    abs_y = wt + int(wh * row_fracs[row])
    return abs_x, abs_y

# MJPEG Live Stream server
STREAM_PORT = 8888
STREAM_HOST = "192.168.1.34"
stream_active = False
stream_cam = None  # Shared camera for streaming
stream_lock = threading.Lock()
latest_frame = None  # Latest JPEG bytes for all clients

def close_insta360_app():
    """Close the Insta360 Link Controller app to free the camera"""
    try:
        import subprocess
        subprocess.run(["taskkill", "/F", "/IM", "Insta360 Link Controller.exe"],
                      capture_output=True, timeout=5)
        time.sleep(2)
        print("  Closed Insta360 app to free camera")
        return True
    except:
        return False

def stream_capture_loop():
    """Background thread that continuously captures frames"""
    global stream_cam, latest_frame, stream_active
    # Close Insta360 app first to free the camera
    close_insta360_app()
    time.sleep(1)  # Give camera time to be released

    # Try opening camera with retries
    cap = None
    for attempt in range(3):
        cap = cv2.VideoCapture(CAM_INDEX, CAM_BACKEND)
        if cap.isOpened():
            # Test if we can actually read a frame
            ret, test_frame = cap.read()
            if ret and test_frame is not None:
                print(f"  Stream: camera opened on attempt {attempt+1}")
                break
            else:
                print(f"  Stream: camera opened but can't read (attempt {attempt+1})")
                cap.release()
                cap = None
        else:
            print(f"  Stream: camera not available (attempt {attempt+1})")
            cap = None
        time.sleep(2)

    if cap is None:
        print("  Stream: camera failed after 3 attempts")
        stream_active = False
        return

    cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
    cap.set(cv2.CAP_PROP_FRAME_WIDTH, 1280)
    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 720)
    stream_cam = cap
    print("  Stream capture loop started")
    fail_count = 0
    while stream_active:
        ret, frame = cap.read()
        if ret and frame is not None:
            _, buf = cv2.imencode('.jpg', frame, [cv2.IMWRITE_JPEG_QUALITY, 75])
            with stream_lock:
                latest_frame = buf.tobytes()
            fail_count = 0
        else:
            fail_count += 1
            if fail_count > 100:  # ~5 seconds of failures
                print("  Stream: too many read failures, stopping")
                break
        time.sleep(0.05)  # ~20 fps capture
    cap.release()
    stream_cam = None
    latest_frame = None
    stream_active = False
    print("  Stream capture loop stopped")

def build_preset_buttons_js():
    """Generate JS preset button data from CAM_PRESETS"""
    items = []
    for key, info in CAM_PRESETS.items():
        items.append(f'{{key:"{key}",icon:"{info["icon"]}",name:"{info["name"]}"}}')
    return "[" + ",".join(items) + "]"

class MJPEGHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == '/':
            presets_js = build_preset_buttons_js()
            self.send_response(200)
            self.send_header('Content-Type', 'text/html')
            self.end_headers()
            html = f"""<!DOCTYPE html>
<html><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1,user-scalable=no">
<title>Super Hue Bros - Live</title>
<style>
*{{margin:0;padding:0;box-sizing:border-box}}
body{{background:#0a0a1a;display:flex;flex-direction:column;align-items:center;font-family:'Segoe UI',Arial,sans-serif;padding:10px;color:#fff}}
.video-wrap{{position:relative;width:100%;max-width:720px;margin:8px 0}}
.video-wrap img{{width:100%;border-radius:12px;box-shadow:0 0 30px rgba(0,200,255,0.2);display:block}}
.header{{display:flex;align-items:center;gap:10px;margin:8px 0}}
.header h1{{color:#0ff;font-size:1.2em;text-shadow:0 0 10px #0ff}}
.live-badge{{background:#e00;color:#fff;padding:3px 10px;border-radius:12px;font-size:0.75em;font-weight:bold;animation:pulse 1.5s infinite}}
@keyframes pulse{{0%,100%{{opacity:1}}50%{{opacity:0.5}}}}
.preset-label{{color:#0ff;font-size:0.85em;margin-top:4px;text-align:center;min-height:1.2em}}
.presets{{display:grid;grid-template-columns:repeat(5,1fr);gap:8px;width:100%;max-width:720px;margin:8px 0}}
.preset-btn{{background:#16213e;border:2px solid #1a3a5c;color:#ddd;padding:10px 4px;border-radius:10px;font-size:0.85em;cursor:pointer;transition:all 0.2s;text-align:center;-webkit-tap-highlight-color:transparent}}
.preset-btn:active{{transform:scale(0.93)}}
.preset-btn.active{{border-color:#0ff;background:#0d2847;color:#0ff;box-shadow:0 0 12px rgba(0,255,255,0.15)}}
.preset-btn .icon{{font-size:1.4em;display:block;margin-bottom:2px}}
.preset-btn .name{{font-size:0.7em}}
.status{{background:#111;padding:6px 16px;border-radius:20px;color:#666;font-size:0.75em;margin-top:6px}}
.status.ok{{color:#0f0}}
.status.err{{color:#f44}}
.offline-overlay{{display:none;position:fixed;top:0;left:0;width:100%;height:100%;background:#0a0a1a;z-index:999;flex-direction:column;align-items:center;justify-content:center;text-align:center;padding:20px}}
.offline-overlay.show{{display:flex}}
.offline-overlay h2{{color:#f44;font-size:1.5em;margin-bottom:10px}}
.offline-overlay p{{color:#888;font-size:1em}}
</style></head>
<body>
<div class="offline-overlay" id="offlineOverlay">
<h2>Stream Finalizado</h2>
<p>La emision en directo ha terminado.</p>
<p style="margin-top:20px;color:#555;font-size:0.8em">Puedes cerrar esta ventana</p>
</div>
<div class="header">
<h1>Super Hue Bros</h1>
<span class="live-badge" id="liveBadge">LIVE</span>
</div>
<div class="video-wrap">
<img id="stream" src="/stream">
</div>
<div class="preset-label" id="presetLabel">Insta360 Link 2</div>
<div class="presets" id="presets"></div>
<div class="status" id="status">Conectado</div>
<script>
const presets = {presets_js};
let active = '{current_preset}';
const grid = document.getElementById('presets');
const label = document.getElementById('presetLabel');
const status = document.getElementById('status');

presets.forEach(p => {{
  const btn = document.createElement('button');
  btn.className = 'preset-btn' + (p.key === active ? ' active' : '');
  btn.id = 'btn_' + p.key;
  btn.innerHTML = '<span class="icon">' + p.icon + '</span><span class="name">' + p.name + '</span>';
  btn.onclick = () => clickPreset(p.key, p.name, p.icon);
  grid.appendChild(btn);
}});

function clickPreset(key, name, icon) {{
  // Update UI immediately
  document.querySelectorAll('.preset-btn').forEach(b => b.classList.remove('active'));
  document.getElementById('btn_' + key).classList.add('active');
  label.textContent = icon + ' ' + name;
  status.textContent = 'Moviendo camara...';
  status.className = 'status';
  active = key;

  fetch('/preset', {{
    method: 'POST',
    headers: {{'Content-Type': 'application/json'}},
    body: JSON.stringify({{preset: key}})
  }})
  .then(r => r.json())
  .then(data => {{
    if (data.ok) {{
      status.textContent = 'Preset: ' + name;
      status.className = 'status ok';
    }} else {{
      status.textContent = 'Error: ' + (data.error || '?');
      status.className = 'status err';
    }}
  }})
  .catch(e => {{
    status.textContent = 'Error de conexion';
    status.className = 'status err';
  }});
}}

// Detect stream disconnection
const streamImg = document.getElementById('stream');
const overlay = document.getElementById('offlineOverlay');
let streamAlive = true;

streamImg.onerror = () => {{
  if (streamAlive) showOffline();
}};

// Poll /status to detect stream stop
setInterval(() => {{
  fetch('/status', {{signal: AbortSignal.timeout(3000)}})
    .then(r => r.json())
    .then(d => {{
      if (!d.active && streamAlive) showOffline();
    }})
    .catch(() => {{
      if (streamAlive) showOffline();
    }});
}}, 2000);

function showOffline() {{
  streamAlive = false;
  overlay.classList.add('show');
  document.getElementById('liveBadge').style.display = 'none';
}}
</script>
</body></html>"""
            self.wfile.write(html.encode())
        elif self.path == '/stream':
            self.send_response(200)
            self.send_header('Content-Type', 'multipart/x-mixed-replace; boundary=frame')
            self.send_header('Cache-Control', 'no-cache, no-store, must-revalidate')
            self.send_header('Pragma', 'no-cache')
            self.end_headers()
            try:
                while stream_active:
                    with stream_lock:
                        jpg = latest_frame
                    if jpg is None:
                        time.sleep(0.05)
                        continue
                    self.wfile.write(b'--frame\r\n')
                    self.wfile.write(b'Content-Type: image/jpeg\r\n')
                    self.wfile.write(('Content-Length: ' + str(len(jpg)) + '\r\n\r\n').encode())
                    self.wfile.write(jpg)
                    self.wfile.write(b'\r\n')
                    time.sleep(0.066)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                pass
        elif self.path == '/status':
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Access-Control-Allow-Origin', '*')
            self.end_headers()
            self.wfile.write(json.dumps({"active": stream_active}).encode())
        else:
            self.send_response(404)
            self.end_headers()

    def do_POST(self):
        global current_preset
        if self.path == '/preset':
            length = int(self.headers.get('Content-Length', 0))
            body = json.loads(self.rfile.read(length))
            preset_key = body.get('preset', '')
            preset = CAM_PRESETS.get(preset_key)
            if preset:
                ok = click_insta360_preset(preset_key)
                if ok:
                    current_preset = preset_key
                    self.send_response(200)
                    self.send_header('Content-Type', 'application/json')
                    self.end_headers()
                    self.wfile.write(json.dumps({"ok": True, "preset": preset["name"]}).encode())
                else:
                    self.send_response(200)
                    self.send_header('Content-Type', 'application/json')
                    self.end_headers()
                    self.wfile.write(json.dumps({"ok": False, "error": "Insta360 app no abierta"}).encode())
            else:
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({"ok": False, "error": "Preset no encontrado"}).encode())
        else:
            self.send_response(404)
            self.end_headers()

    def log_message(self, format, *args):
        pass

class ThreadedHTTPServer(HTTPServer):
    """Handle each request in a new thread, dual-stack IPv4+IPv6"""
    allow_reuse_address = True
    address_family = socket.AF_INET6

    def server_bind(self):
        # Enable dual-stack: listen on both IPv4 and IPv6
        self.socket.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
        super().server_bind()

    def process_request(self, request, client_address):
        t = threading.Thread(target=self.finish_request, args=(request, client_address), daemon=True)
        t.start()

stream_thread = None
capture_thread = None

stream_server = None

def toggle_stream(start=True):
    global stream_thread, capture_thread, stream_active, stream_server
    if start and not stream_active:
        stream_active = True
        # Start capture thread
        capture_thread = threading.Thread(target=stream_capture_loop, daemon=True)
        capture_thread.start()
        # Start HTTP server thread
        def run_server():
            global stream_server
            stream_server = ThreadedHTTPServer(('::', STREAM_PORT), MJPEGHandler)
            stream_server.timeout = 0.5
            print(f"  Stream server on http://{STREAM_HOST}:{STREAM_PORT}")
            stream_server.serve_forever()
            stream_server.server_close()
            stream_server = None
        stream_thread = threading.Thread(target=run_server, daemon=True)
        stream_thread.start()
        time.sleep(1)
        return True
    elif not start and stream_active:
        stream_active = False
        if stream_server:
            stream_server.shutdown()
        if capture_thread:
            capture_thread.join(timeout=3)
            capture_thread = None
        if stream_thread:
            stream_thread.join(timeout=3)
            stream_thread = None
        return True
    return False

# UI state
live_cam_mode = False
current_preset = "principal"

INSTA360_EXE = r"C:\Program Files\Insta360 Link Controller\Insta360 Link Controller.exe"

def ensure_insta360_app():
    """Make sure Insta360 Link Controller app is running, launch if needed"""
    wins = gw.getWindowsWithTitle('Insta360 Link Controller')
    if wins:
        return True
    print("  Insta360 app not open, launching...")
    try:
        import subprocess
        subprocess.Popen([INSTA360_EXE], shell=False)
        # Wait for window to appear
        for _ in range(20):  # up to 10 seconds
            time.sleep(0.5)
            wins = gw.getWindowsWithTitle('Insta360 Link Controller')
            if wins:
                print("  Insta360 app launched OK")
                time.sleep(2)  # extra time for UI to fully load
                return True
        print("  Insta360 app did not appear in time")
        return False
    except Exception as e:
        print(f"  Failed to launch Insta360 app: {e}")
        return False

def click_insta360_preset(preset_key):
    """Click a preset in the Insta360 Link Controller app (auto-launches if needed)"""
    preset = CAM_PRESETS.get(preset_key)
    if not preset:
        return False
    try:
        if not ensure_insta360_app():
            return False
        wins = gw.getWindowsWithTitle('Insta360 Link Controller')
        win = wins[0]
        win.activate()
        time.sleep(0.3)
        abs_x, abs_y = get_preset_click_pos(win, preset["col"], preset["row"])
        pyautogui.click(abs_x, abs_y)
        time.sleep(3)  # wait for camera to finish moving
        print(f"  Clicked preset: {preset['name']} at ({abs_x}, {abs_y}) [win:{win.left},{win.top} {win.width}x{win.height}]")
        return True
    except Exception as e:
        print(f"  Preset click error: {e}")
        return False

def _capture_worker(result_holder):
    """Worker thread for camera capture with implicit timeout"""
    try:
        cap = cv2.VideoCapture(CAM_INDEX, CAM_BACKEND)
        if not cap.isOpened():
            return
        cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
        ret, test = cap.read()
        if not ret or test is None:
            cap.release()
            return
        frame = test
        for _ in range(5):
            ret, f = cap.read()
            if ret and f is not None:
                frame = f
        cap.release()
        _, buf = cv2.imencode('.jpg', frame, [cv2.IMWRITE_JPEG_QUALITY, 90])
        result_holder.append(io.BytesIO(buf.tobytes()))
    except:
        pass

def capture_live_frame():
    """Capture a fresh frame - closes Insta360 app if camera blocked"""
    # First attempt
    result = []
    t = threading.Thread(target=_capture_worker, args=(result,), daemon=True)
    t.start()
    t.join(timeout=5)
    if result:
        return result[0]

    # Camera blocked - close Insta360 app and retry
    print("  Camera blocked, closing Insta360 app...")
    close_insta360_app()

    result2 = []
    t2 = threading.Thread(target=_capture_worker, args=(result2,), daemon=True)
    t2.start()
    t2.join(timeout=5)
    if result2:
        return result2[0]

    print("  Camera capture failed even after closing Insta360")
    return None

def capture_and_send(light_name, action):
    """Capture webcam photo and send to Telegram after light change"""
    try:
        img_bytes = capture_live_frame()
        if img_bytes is None:
            print("No frame captured")
            return
        emoji = "💡" if action == "ON" else "🌑"
        caption = f"{emoji} {light_name} {action}\n📸 Vista en directo"
        requests.post(f"{BOT_API}/sendPhoto",
            data={"chat_id": CHAT_ID, "caption": caption},
            files={"photo": (f"cam_{int(time.time()*1000)}.jpg", img_bytes, "image/jpeg")})
        print(f"  Foto enviada: {light_name} {action}")
    except Exception as e:
        print(f"  Camera error: {e}")

def make_live_keyboard():
    """Keyboard for live camera control mode with Insta360 presets"""
    row_title = [{"text": f"📷 Insta360 Link 2 - {current_preset.upper()}", "callback_data": "cam_noop"}]

    # Preset buttons in rows of 3
    preset_items = list(CAM_PRESETS.items())
    row_presets = []
    for key, info in preset_items:
        marker = "▶ " if key == current_preset else ""
        row_presets.append({"text": f"{marker}{info['icon']} {info['name']}", "callback_data": f"cam_pre_{key}"})

    preset_rows = []
    for i in range(0, len(row_presets), 3):
        preset_rows.append(row_presets[i:i+3])

    row_snap = [{"text": "📸 FOTO", "callback_data": "cam_snap"}]
    stream_icon = "🔴" if stream_active else "📡"
    stream_text = f"{stream_icon} LIVE STREAM" if not stream_active else f"{stream_icon} STOP STREAM"
    row_stream = [{"text": stream_text, "callback_data": "cam_stream"}]
    row_exit = [{"text": "🍄 VOLVER A SUPER HUE BROS", "callback_data": "cam_exit"}]

    rows = [row_title] + preset_rows + [row_snap, row_stream, row_exit]
    return {"inline_keyboard": rows}

def send_live_panel(caption=None):
    """Send a live camera snapshot with PTZ controls"""
    kb = make_live_keyboard()
    img = capture_live_frame()
    if img is None:
        # Send text-only fallback
        r = requests.post(f"{BOT_API}/sendMessage",
            json={"chat_id": CHAT_ID, "text": "📷 Cámara no disponible", "reply_markup": kb})
        res = r.json()
        return res["result"]["message_id"] if res.get("ok") else None

    if not caption:
        preset_name = CAM_PRESETS.get(current_preset, {}).get("name", "?")
        caption = f"📷 LIVE CAM - Insta360 Link 2\n🎬 Preset: {preset_name}"
    r = requests.post(f"{BOT_API}/sendPhoto",
        data={"chat_id": CHAT_ID, "caption": caption, "reply_markup": json.dumps(kb)},
        files={"photo": (f"live_{int(time.time()*1000)}.jpg", img, "image/jpeg")})
    res = r.json()
    if res.get("ok"):
        return res["result"]["message_id"]
    print(f"Live panel error: {res}")
    return None

BLOCK_POSITIONS = {
    "7": 100,
    "8": 270,
    "9": 440,
}

COLORS_HUE = {
    "red": {"hue": 0, "sat": 254},
    "green": {"hue": 21845, "sat": 254},
    "blue": {"hue": 46920, "sat": 254},
    "purple": {"hue": 50000, "sat": 254},
    "white": {"ct": 153, "sat": 0},
}

# Hue preset scenes (group 2 = lights 1-6)
SCENES = {
    "8Wt9v2QftJn5FHS": {"name": "Relax", "icon": "🧘", "group": "2"},
    "vwAJvucqkCZ8Uo3": {"name": "Lectura", "icon": "📖", "group": "2"},
    "5TDr6y2b8PROHAT": {"name": "Concentración", "icon": "🎯", "group": "2"},
    "QZcgMsyXWAxVbMd": {"name": "Energía", "icon": "⚡", "group": "2"},
    "YPt8s4BPPGDCwvh": {"name": "Blue Planet", "icon": "🌍", "group": "2"},
    "RvdK8LtaCEDClen": {"name": "Vapor Wave", "icon": "🌊", "group": "2"},
    "Ftz1XeKLVgT13-d": {"name": "Tyrell", "icon": "🏙️", "group": "2"},
    "A4zsHvqgtOP-6hV": {"name": "Disturbia", "icon": "👻", "group": "2"},
    "kSjB6jiiXjtMndT": {"name": "Magneto", "icon": "🧲", "group": "2"},
    "zSfbx-xFlRU0reA": {"name": "Hal", "icon": "🔴", "group": "2"},
}

# UI state: whether we're showing scenes menu
show_scenes_menu = False

MARIO_STAND = [
    "...RRRRR...",
    "..RRRRRRRRR",
    "..BBBSSbS..",
    ".BSBSSbSSS.",
    ".BSBBSSbSSS",
    ".BBSSSbbB..",
    "...SSSSSS..",
    "..RRBRRR...",
    ".RRRBRRRR..",
    "RRRRBRRRRR.",
    "SSRBBBBRS..",
    "SSSBBBBSSS.",
    "SSBBBBBBSS.",
    "..BBB.BBB..",
    ".BBB...BBB.",
    "BBBB...BBBB",
]

MARIO_JUMP = [
    "......RRRR.",
    ".....RRRRRR",
    "...RRRRRRRR",
    "...BBBSSbS.",
    "..BSBSSbSSS",
    "..BSBBSSbSS",
    "..BBSSSbbB.",
    "....SSSSSS.",
    "...RRRBRR..",
    "SSRRRRBRRRR",
    "SSSRRBBBBRR",
    "SS.SBBBBSS.",
    "...BBBBBBS.",
    "..BBBBBBB..",
    "..BBB......",
    ".BBB.......",
]

MARIO_FALL = [
    "...RRRRR...",
    "..RRRRRRRRR",
    "..BBBSSbS..",
    ".BSBSSbSSS.",
    ".BSBBSSbSSS",
    ".BBSSSbbB..",
    "...SSSSSS..",
    "..RRRBRRR..",
    ".RRRRBRRR..",
    ".RRRBBBBR..",
    "..SBBBBS...",
    "..SBBBBSS..",
    "...BBBB....",
    ".BBB..BBB..",
    "BBB....BBB.",
    "BB......BB.",
]

MARIO_COLORS = {
    'R': (229, 37, 33),
    'B': (0, 0, 180),
    'S': (255, 200, 150),
    'b': (139, 90, 43),
    '.': None,
}

# State for Mario position
mario_state = {
    "on_block": None,  # which light ID mario is on, None = ground
    "action": "stand", # stand, jump, fall
    "last_toggled": None,
}

def draw_mario_sprite(draw, x, y, sprite, scale=3):
    for row_idx, row in enumerate(sprite):
        for col_idx, char in enumerate(row):
            color = MARIO_COLORS.get(char)
            if color:
                px = x + col_idx * scale
                py = y + row_idx * scale
                draw.rectangle([px, py, px + scale - 1, py + scale - 1], fill=color)

def get_states():
    states = {}
    for lid in MAIN:
        try:
            r = requests.get(f"{HUE_API}/lights/{lid}", timeout=5)
            states[lid] = r.json()["state"]
        except:
            states[lid] = {"on": False, "reachable": False, "bri": 127}
    return states

def make_frame(states, mario_x, mario_y, sprite, star_particles=None):
    W, H = 600, 350
    img = Image.new("RGB", (W, H), (92, 148, 252))
    draw = ImageDraw.Draw(img)
    try:
        font = ImageFont.truetype("arial.ttf", 24)
        font_sm = ImageFont.truetype("arial.ttf", 14)
        font_xs = ImageFont.truetype("arial.ttf", 11)
    except:
        font = ImageFont.load_default()
        font_sm = font
        font_xs = font

    # Clouds
    for cx, cy, sz in [(30, 18, 55), (220, 28, 40), (420, 12, 50), (540, 32, 35)]:
        draw.ellipse([cx, cy, cx+sz, cy+sz//2], fill=(252, 252, 252))
        draw.ellipse([cx+sz//4, cy-sz//4, cx+sz*3//4, cy+sz//4], fill=(252, 252, 252))
        draw.ellipse([cx+sz//3, cy-sz//6, cx+sz*2//3+8, cy+sz//3], fill=(252, 252, 252))

    # Hills
    for hx, hw in [(30, 130), (320, 100), (480, 110)]:
        draw.ellipse([hx, H-68-hw//3, hx+hw, H-48+hw//4], fill=(0, 180, 0))

    # Ground
    draw.rectangle([0, H-48, W, H-40], fill=(0, 168, 0))
    draw.rectangle([0, H-40, W, H], fill=(200, 76, 12))
    for bx in range(0, W, 32):
        draw.line([(bx, H-40), (bx, H)], fill=(160, 60, 8), width=1)
    draw.line([(0, H-20), (W, H-20)], fill=(160, 60, 8), width=1)

    # Title
    draw.text((152, 8), "SUPER HUE BROS", fill=(0, 0, 0), font=font)
    draw.text((150, 6), "SUPER HUE BROS", fill=(229, 37, 33), font=font)

    on_count = sum(1 for s in states.values() if s.get("on"))
    draw.text((150, 34), f"WORLD 1-1   LIGHTS {on_count}/3   x{on_count*100:03d}", fill=(251, 208, 0), font=font_xs)

    # Pipes
    for px, py in [(8, H-100), (555, H-100)]:
        draw.rectangle([px, py+16, px+35, H-48], fill=(0, 168, 0), outline=(0, 56, 0), width=2)
        draw.rectangle([px-5, py, px+40, py+16], fill=(0, 200, 0), outline=(0, 56, 0), width=2)
        draw.rectangle([px+3, py+3, px+9, py+13], fill=(255, 255, 255))

    # Brick platform under blocks
    block_size = 64
    y_block = 100

    # Draw brick row
    for bx in range(70, 540, 32):
        draw.rectangle([bx, y_block+block_size+2, bx+30, y_block+block_size+18], fill=(200, 76, 12), outline=(140, 50, 8), width=1)

    # Question blocks
    for lid in MAIN_ORDER:
        name = MAIN[lid]
        x = BLOCK_POSITIONS[lid]
        is_on = states.get(lid, {}).get("on", False)
        reachable = states.get(lid, {}).get("reachable", False)

        # Glow
        if is_on:
            for g in range(5):
                draw.rectangle([x-g-2, y_block-g-2, x+block_size+g+1, y_block+block_size+g+1], outline=(255, 230, 100))

        # Block
        bg = (251, 208, 0) if is_on else (107, 68, 0)
        border = (231, 156, 33) if is_on else (74, 54, 0)
        draw.rectangle([x, y_block, x+block_size, y_block+block_size], fill=bg, outline=border, width=3)

        # Highlights
        if is_on:
            draw.rectangle([x+4, y_block+4, x+block_size-4, y_block+9], fill=(255, 255, 255))
            draw.rectangle([x+4, y_block+4, x+9, y_block+block_size-4], fill=(255, 255, 255))
            draw.rectangle([x+block_size-10, y_block+block_size-10, x+block_size-5, y_block+block_size-5], fill=border)
            # Rivets
            draw.rectangle([x+14, y_block+14, x+18, y_block+18], fill=border)
            draw.rectangle([x+block_size-18, y_block+14, x+block_size-14, y_block+18], fill=border)
            draw.rectangle([x+14, y_block+block_size-18, x+18, y_block+block_size-14], fill=border)

        # ? mark
        qcolor = (107, 68, 0) if is_on else (50, 36, 0)
        draw.text((x+20, y_block+12), "?", fill=qcolor, font=font)

        # Coin pop if on
        if is_on:
            draw.ellipse([x+22, y_block-26, x+44, y_block-6], fill=(251, 208, 0), outline=(200, 160, 0), width=2)
            draw.text((x+28, y_block-24), "C", fill=(180, 140, 0), font=font_xs)

        # Name + status below bricks
        draw.text((x-10, y_block+block_size+22), name, fill=(255, 255, 255), font=font_sm)
        if not reachable:
            draw.text((x-5, y_block+block_size+42), "NO SIGNAL", fill=(150, 150, 150), font=font_xs)
        elif is_on:
            draw.text((x+10, y_block+block_size+42), "ON", fill=(0, 216, 0), font=font_sm)
        else:
            draw.text((x+8, y_block+block_size+42), "OFF", fill=(229, 37, 33), font=font_sm)

    # Star particles (when toggling)
    if star_particles:
        for sx, sy in star_particles:
            draw.polygon(star_points(sx, sy, 6), fill=(251, 208, 0))
            draw.polygon(star_points(sx+15, sy-10, 4), fill=(255, 255, 255))
            draw.polygon(star_points(sx-10, sy+5, 5), fill=(251, 208, 0))

    # Draw door sensor indicator (near right pipe)
    dx, dy = 490, H - 100
    dw, dh = 30, 48
    door_open = last_door_open
    door_bg = (139, 90, 43)
    door_frame = (80, 50, 20)
    draw.rectangle([dx, dy, dx+dw, dy+dh], fill=door_bg, outline=door_frame, width=2)
    # Arch top
    draw.ellipse([dx, dy - dw//2, dx+dw, dy + dw//2], fill=door_bg, outline=door_frame, width=2)
    if door_open is True:
        # Show door swung open (diagonal line suggesting open door)
        draw.rectangle([dx+2, dy+2, dx+dw-2, dy+dh-2], fill=(92, 148, 252))  # sky colour = open
        draw.line([(dx+2, dy+2), (dx+dw//2, dy+dh-2)], fill=door_bg, width=3)
        draw.text((dx-8, dy+dh+3), "ABIERTA", fill=(229, 37, 33), font=font_xs)
    elif door_open is False:
        # Closed door with handle
        draw.ellipse([dx+dw-10, dy+dh//2-3, dx+dw-5, dy+dh//2+3], fill=(251, 208, 0))
        draw.text((dx-6, dy+dh+3), "CERRADA", fill=(0, 200, 0), font=font_xs)

    # Draw Mario
    draw_mario_sprite(draw, mario_x, mario_y, sprite, scale=3)

    return img

def star_points(cx, cy, size):
    import math
    points = []
    for i in range(10):
        angle = -3.14159/2 + i * 3.14159 / 5
        r = size if i % 2 == 0 else size * 0.4
        points.append((cx + r * math.cos(angle), cy + r * math.sin(angle)))
    return points

def make_gif_action(states, action_lid, turned_on):
    frames = []
    W, H = 600, 350
    block_size = 64
    y_block = 100
    ground_y = H - 48 - 48
    block_top_y = y_block - 48
    block_x = BLOCK_POSITIONS[action_lid]
    mario_center_x = block_x + block_size // 2 - 16

    if turned_on:
        # Mario JUMPS onto block: ground -> arc -> land on block
        positions = []
        n = 12
        start_x = mario_center_x - 60
        for i in range(n):
            t = i / (n - 1)
            mx = start_x + (mario_center_x - start_x) * t
            # Parabolic arc
            arc = -180 * (4 * t * (1 - t))
            my = ground_y + arc
            if i < 3:
                sp = MARIO_JUMP
            elif i >= n - 2:
                sp = MARIO_STAND
                my = block_top_y
                mx = mario_center_x
            else:
                sp = MARIO_JUMP
            positions.append((mx, my, sp))
        # Hold on block
        for _ in range(4):
            positions.append((mario_center_x, block_top_y, MARIO_STAND))

        stars = [(block_x + 10, y_block - 20), (block_x + 50, y_block - 15), (block_x + 30, y_block - 30)]
        for i, (mx, my, sp) in enumerate(positions):
            particles = stars if i >= 8 and i <= 12 else None
            frame = make_frame(states, int(mx), int(my), sp, star_particles=particles)
            frames.append(frame)

    else:
        # Mario FALLS off block: on block -> fall -> land on ground
        positions = []
        n = 10
        for i in range(n):
            t = i / (n - 1)
            mx = mario_center_x + 30 * t
            # Fall curve
            my = block_top_y + (ground_y - block_top_y) * (t * t)
            if i < 2:
                sp = MARIO_STAND
                my = block_top_y
            elif i >= n - 2:
                sp = MARIO_STAND
                my = ground_y
                mx = mario_center_x + 30
            else:
                sp = MARIO_FALL
            positions.append((mx, my, sp))
        # Stay on ground
        for _ in range(4):
            positions.append((mario_center_x + 30, ground_y, MARIO_STAND))

        for mx, my, sp in positions:
            frame = make_frame(states, int(mx), int(my), sp)
            frames.append(frame)

    buf = io.BytesIO()
    frames[0].save(buf, format='GIF', save_all=True, append_images=frames[1:], duration=100, loop=0, optimize=True)
    buf.seek(0)
    return buf

def make_static(states):
    W, H = 600, 350
    ground_y = H - 48 - 48
    block_size = 64
    y_block = 100
    block_top_y = y_block - 48

    # Find which block Mario is on
    on_block = mario_state.get("on_block")
    if on_block and states.get(on_block, {}).get("on"):
        mx = BLOCK_POSITIONS[on_block] + block_size // 2 - 16
        my = block_top_y
    else:
        mx = 280
        my = ground_y
        mario_state["on_block"] = None

    frame = make_frame(states, mx, my, MARIO_STAND)
    buf = io.BytesIO()
    frame.save(buf, format='PNG')
    buf.seek(0)
    return buf

def make_keyboard(states):
    global show_scenes_menu
    row1 = []
    for lid in MAIN_ORDER:
        name = MAIN[lid]
        s = states.get(lid, {})
        reachable = s.get("reachable", True)
        is_on = s.get("on", False)
        if not reachable:
            icon = "🔌"  # Unreachable = physical switch off
        elif is_on:
            icon = "🟡"
        else:
            icon = "⬛"
        row1.append({"text": f"{icon} {name}", "callback_data": f"toggle_{lid}"})

    row2 = [
        {"text": "🔥", "callback_data": "color_7_red"},
        {"text": "🍀", "callback_data": "color_7_green"},
        {"text": "❄", "callback_data": "color_7_blue"},
        {"text": "🍇", "callback_data": "color_7_purple"},
        {"text": "⬜", "callback_data": "color_7_white"},
    ]
    row3 = [
        {"text": "⭐ STAR POWER", "callback_data": "all_on"},
        {"text": "💀 GAME OVER", "callback_data": "all_off"},
    ]
    row4 = [
        {"text": "🌈 RAINBOW", "callback_data": "rainbow"},
        {"text": "🪙+", "callback_data": "bri_up"},
        {"text": "🪙-", "callback_data": "bri_down"},
        {"text": "🔄", "callback_data": "refresh"},
    ]

    row_cam = [{"text": "📷 LIVE CAM", "callback_data": "cam_enter"}]

    if last_door_open is True:
        door_text = "🚪 PUERTA ABIERTA"
    elif last_door_open is False:
        door_text = "🔒 PUERTA CERRADA"
    else:
        door_text = "🚪 PUERTA ..."
    row_door = [{"text": door_text, "callback_data": "door_status"}]

    rows = [row1, row2, row3, row4, row_cam, row_door]

    # Scenes toggle button
    if show_scenes_menu:
        rows.append([{"text": "🎬 OCULTAR ESCENAS ▲", "callback_data": "toggle_scenes"}])
        # Scene buttons in rows of 2
        scene_items = list(SCENES.items())
        for i in range(0, len(scene_items), 2):
            scene_row = []
            for sid, sinfo in scene_items[i:i+2]:
                scene_row.append({"text": f"{sinfo['icon']} {sinfo['name']}", "callback_data": f"scene_{sid}"})
            rows.append(scene_row)
    else:
        rows.append([{"text": "🎬 ESCENAS ▼", "callback_data": "toggle_scenes"}])

    return {"inline_keyboard": rows}

def send_gif_panel(states, gif_buf):
    kb = make_keyboard(states)
    r = requests.post(f"{BOT_API}/sendAnimation",
        data={"chat_id": CHAT_ID, "caption": "🍄 SUPER HUE BROS 🍄", "reply_markup": json.dumps(kb)},
        files={"animation": ("mario.gif", gif_buf, "image/gif")})
    res = r.json()
    if res.get("ok"):
        return res["result"]["message_id"]
    print(f"GIF error: {res}")
    return None

def send_static_panel(states):
    kb = make_keyboard(states)
    img = make_static(states)
    r = requests.post(f"{BOT_API}/sendPhoto",
        data={"chat_id": CHAT_ID, "caption": "🍄 SUPER HUE BROS 🍄", "reply_markup": json.dumps(kb)},
        files={"photo": ("panel.png", img, "image/png")})
    res = r.json()
    if res.get("ok"):
        return res["result"]["message_id"]
    print(f"Static error: {res}")
    return None

def delete_msg(msg_id):
    try:
        requests.post(f"{BOT_API}/deleteMessage", json={"chat_id": CHAT_ID, "message_id": msg_id})
    except:
        pass

# State polling - detects physical switch changes
poll_lock = threading.Lock()
last_known_states = {}  # {lid: (on, reachable)}
panel_msg_id = None
panel_needs_update = False

# Door contact sensor
DOOR_SENSOR_ID = None   # discovered at startup
last_door_open = None   # True=abierta, False=cerrada, None=desconocido

def discover_contact_sensor():
    """Find the Philips Hue Secure contact sensor (ZLLOpenClose / modelid 9290035639)."""
    try:
        r = requests.get(f"{HUE_API}/sensors", timeout=5)
        sensors = r.json()
        for sid, sensor in sensors.items():
            if sensor.get("modelid") == "9290035639" or sensor.get("type") == "ZLLOpenClose":
                print(f"  Contact sensor found: '{sensor.get('name')}' (ID: {sid})")
                return sid
    except Exception as e:
        print(f"  Sensor discovery error: {e}")
    return None

def get_door_state():
    if not DOOR_SENSOR_ID:
        return None
    try:
        r = requests.get(f"{HUE_API}/sensors/{DOOR_SENSOR_ID}", timeout=3)
        return r.json()["state"].get("open", None)
    except:
        return None

def send_door_notification(is_open):
    if is_open:
        text = "🚪 *PUERTA ABIERTA*"
    else:
        text = "🔒 *PUERTA CERRADA*"
    try:
        requests.post(f"{BOT_API}/sendMessage", json={
            "chat_id": CHAT_ID, "text": text, "parse_mode": "Markdown"
        }, timeout=5)
    except:
        pass

def is_really_on(state):
    """A light is really on only if on=True AND reachable=True"""
    return state.get("on", False) and state.get("reachable", True)

def state_poller():
    """Background thread: polls Hue every 3s, flags panel update if lights changed externally"""
    global last_known_states, panel_needs_update, last_door_open
    while True:
        try:
            if live_cam_mode:
                time.sleep(3)
                continue
            new_states = {}
            for lid in MAIN:
                try:
                    r = requests.get(f"{HUE_API}/lights/{lid}", timeout=3)
                    s = r.json()["state"]
                    new_states[lid] = (s.get("on", False), s.get("reachable", True))
                except:
                    pass
            if last_known_states and new_states:
                changed = False
                for lid in new_states:
                    if lid in last_known_states and new_states[lid] != last_known_states[lid]:
                        name = MAIN.get(lid, lid)
                        on, reach = new_states[lid]
                        if not reach:
                            st = "UNREACHABLE ⬛ (interruptor)"
                        elif on:
                            st = "ON 🟡"
                        else:
                            st = "OFF ⬛"
                        print(f"  External change: {name} -> {st}")
                        changed = True
                if changed:
                    with poll_lock:
                        panel_needs_update = True
            last_known_states = new_states

            # Door contact sensor
            door_open = get_door_state()
            if door_open is not None and door_open != last_door_open:
                if last_door_open is not None:  # skip first-run silent init
                    print(f"  Door: {'ABIERTA 🚪' if door_open else 'CERRADA 🔒'}")
                    send_door_notification(door_open)
                    with poll_lock:
                        panel_needs_update = True
                last_door_open = door_open
        except Exception as e:
            print(f"  Poller error: {e}")
        time.sleep(3)

def main():
    global last_known_states, panel_msg_id, panel_needs_update, DOOR_SENSOR_ID, last_door_open
    print("=== SUPER HUE BROS v3 - Jump Edition + Live Cam ===")

    # Discover door contact sensor
    DOOR_SENSOR_ID = discover_contact_sensor()
    if DOOR_SENSOR_ID:
        last_door_open = get_door_state()
        print(f"  Door sensor ready (ID {DOOR_SENSOR_ID}): {'ABIERTA 🚪' if last_door_open else 'CERRADA 🔒'}")
    else:
        print("  Door sensor NOT found on bridge")

    states = get_states()
    msg_id = send_static_panel(states)
    panel_msg_id = msg_id
    # Initialize known states
    last_known_states = {lid: (states[lid].get("on", False), states[lid].get("reachable", True)) for lid in MAIN}
    print(f"Panel sent! msg_id={msg_id}")
    print("Listening...")

    # Start state poller
    poller = threading.Thread(target=state_poller, daemon=True)
    poller.start()
    print("  State poller started (3s interval)")

    offset = 0
    while True:
        try:
            # Check if poller detected a change
            with poll_lock:
                needs_update = panel_needs_update
                panel_needs_update = False
            if needs_update and not live_cam_mode:
                print(f"  Refreshing panel (external change)")
                states = get_states()
                last_known_states = {lid: (states[lid].get("on", False), states[lid].get("reachable", True)) for lid in MAIN}
                delete_msg(msg_id)
                msg_id = send_static_panel(states)
                panel_msg_id = msg_id

            r = requests.get(f"{BOT_API}/getUpdates", params={"offset": offset, "timeout": 30}, timeout=35)
            updates = r.json().get("result", [])
            for update in updates:
                offset = update["update_id"] + 1
                if "callback_query" not in update:
                    continue

                cb = update["callback_query"]
                data = cb["data"]
                user = cb.get("from", {}).get("first_name", "?")
                answer = ""
                use_gif = False
                gif_buf = None

                if data.startswith("toggle_"):
                    lid = data.split("_")[1]
                    cur = states.get(lid, {}).get("on", False)
                    new = not cur
                    requests.put(f"{HUE_API}/lights/{lid}/state", json={"on": new}, timeout=5)
                    st = "ON 🟡" if new else "OFF ⬛"
                    answer = f"🍄 {MAIN.get(lid, lid)} {st}"
                    print(f"{time.strftime('%H:%M:%S')} {user} -> {MAIN.get(lid, lid)} {st}")

                    time.sleep(0.3)
                    states = get_states()
                    last_known_states = {lid2: (states[lid2].get("on", False), states[lid2].get("reachable", True)) for lid2 in MAIN}

                    if new:
                        mario_state["on_block"] = lid
                    else:
                        if mario_state["on_block"] == lid:
                            mario_state["on_block"] = None

                    gif_buf = make_gif_action(states, lid, new)
                    use_gif = True

                    # Capture webcam photo after light change
                    action_str = "ON" if new else "OFF"
                    capture_and_send(MAIN.get(lid, lid), action_str)

                elif data.startswith("color_"):
                    _, lid, cname = data.split("_")
                    c = COLORS_HUE.get(cname, {})
                    if "ct" in c:
                        requests.put(f"{HUE_API}/lights/{lid}/state", json={"ct": c["ct"], "sat": c["sat"]}, timeout=5)
                    else:
                        requests.put(f"{HUE_API}/lights/{lid}/state", json={"hue": c["hue"], "sat": c["sat"]}, timeout=5)
                    answer = f"🔥 POWER UP: {cname.upper()}!"
                    print(f"{time.strftime('%H:%M:%S')} {user} -> Color {cname}")

                elif data == "all_on":
                    for lid in ALL_LIGHTS:
                        requests.put(f"{HUE_API}/lights/{lid}/state", json={"on": True}, timeout=5)
                    last_known_states = {lid2: (True, True) for lid2 in MAIN}
                    answer = "⭐ STAR POWER! ALL ON!"
                    print(f"{time.strftime('%H:%M:%S')} {user} -> ALL ON")
                    capture_and_send("ALL LIGHTS", "ON")

                elif data == "all_off":
                    for lid in ALL_LIGHTS:
                        requests.put(f"{HUE_API}/lights/{lid}/state", json={"on": False}, timeout=5)
                    last_known_states = {lid2: (False, True) for lid2 in MAIN}
                    mario_state["on_block"] = None
                    answer = "💀 GAME OVER! ALL OFF!"
                    print(f"{time.strftime('%H:%M:%S')} {user} -> ALL OFF")
                    capture_and_send("ALL LIGHTS", "OFF")

                elif data == "rainbow":
                    for lid in ["7", "1", "2", "3", "4", "5", "6"]:
                        requests.put(f"{HUE_API}/lights/{lid}/state", json={"effect": "colorloop"}, timeout=5)
                    answer = "🌈 RAINBOW STAR!"
                    print(f"{time.strftime('%H:%M:%S')} {user} -> RAINBOW")

                elif data == "bri_up":
                    for lid in MAIN:
                        if states.get(lid, {}).get("on"):
                            bri = min(254, states[lid].get("bri", 127) + 60)
                            requests.put(f"{HUE_API}/lights/{lid}/state", json={"bri": bri}, timeout=5)
                    answer = "🪙🪙 Brillo +60"

                elif data == "bri_down":
                    for lid in MAIN:
                        if states.get(lid, {}).get("on"):
                            bri = max(1, states[lid].get("bri", 127) - 60)
                            requests.put(f"{HUE_API}/lights/{lid}/state", json={"bri": bri}, timeout=5)
                    answer = "🪙 Brillo -60"

                elif data == "toggle_scenes":
                    show_scenes_menu = not show_scenes_menu
                    answer = "🎬 Escenas!" if show_scenes_menu else "🎬 Oculto"

                elif data.startswith("scene_"):
                    scene_id = data[6:]  # remove "scene_" prefix
                    scene_info = SCENES.get(scene_id)
                    if scene_info:
                        group_id = scene_info["group"]
                        requests.put(f"{HUE_API}/groups/{group_id}/action",
                            json={"scene": scene_id}, timeout=5)
                        answer = f"{scene_info['icon']} {scene_info['name']}!"
                        print(f"{time.strftime('%H:%M:%S')} {user} -> Scene: {scene_info['name']}")
                        time.sleep(1.5)  # wait for lights to change
                        states = get_states()
                        last_known_states = {lid2: (states[lid2].get("on", False), states[lid2].get("reachable", True)) for lid2 in MAIN}
                        capture_and_send(f"SCENE: {scene_info['name']}", "ON")
                    else:
                        answer = "Scene not found"

                elif data == "refresh":
                    answer = "🔄 Actualizado!"

                # === LIVE CAM MODE ===
                elif data == "cam_enter":
                    live_cam_mode = True
                    current_preset = "principal"
                    click_insta360_preset("principal")
                    answer = "📷 Live Cam!"
                    print(f"{time.strftime('%H:%M:%S')} {user} -> LIVE CAM MODE (preset: Principal)")
                    requests.post(f"{BOT_API}/answerCallbackQuery", json={"callback_query_id": cb["id"], "text": answer, "show_alert": False})
                    delete_msg(msg_id)
                    msg_id = send_live_panel()
                    continue

                elif data == "cam_exit":
                    live_cam_mode = False
                    if stream_active:
                        toggle_stream(start=False)
                    answer = "🍄 Volviendo!"
                    print(f"{time.strftime('%H:%M:%S')} {user} -> EXIT LIVE CAM")
                    requests.post(f"{BOT_API}/answerCallbackQuery", json={"callback_query_id": cb["id"], "text": answer, "show_alert": False})
                    states = get_states()
                    delete_msg(msg_id)
                    msg_id = send_static_panel(states)
                    continue

                elif data == "door_status":
                    door_open = get_door_state()
                    if door_open is True:
                        answer = "🚪 PUERTA ABIERTA"
                    elif door_open is False:
                        answer = "🔒 PUERTA CERRADA"
                    else:
                        answer = "❓ Sensor no disponible"
                    requests.post(f"{BOT_API}/answerCallbackQuery", json={"callback_query_id": cb["id"], "text": answer, "show_alert": True})
                    continue

                elif data == "cam_noop":
                    requests.post(f"{BOT_API}/answerCallbackQuery", json={"callback_query_id": cb["id"], "text": "", "show_alert": False})
                    continue

                elif data.startswith("cam_"):
                    cam_cmd = data[4:]
                    caption = None

                    if cam_cmd == "stream":
                        if not stream_active:
                            toggle_stream(start=True)
                            stream_url = f"http://{STREAM_HOST}:{STREAM_PORT}"
                            answer = "📡 Stream ON!"
                            print(f"{time.strftime('%H:%M:%S')} {user} -> STREAM ON: {stream_url}")
                            requests.post(f"{BOT_API}/answerCallbackQuery", json={"callback_query_id": cb["id"], "text": answer, "show_alert": False})
                            # Send stream link
                            requests.post(f"{BOT_API}/sendMessage",
                                json={"chat_id": CHAT_ID,
                                      "text": f"📡 <b>LIVE STREAM ACTIVO</b>\n\n🔗 <a href=\"{stream_url}\">Abrir Stream en Navegador</a>\n\n💀 Abre el link en el navegador del móvil",
                                      "parse_mode": "HTML",
                                      "disable_web_page_preview": False})
                            delete_msg(msg_id)
                            msg_id = send_live_panel()
                        else:
                            toggle_stream(start=False)
                            answer = "⏹ Stream OFF"
                            print(f"{time.strftime('%H:%M:%S')} {user} -> STREAM OFF")
                            requests.post(f"{BOT_API}/answerCallbackQuery", json={"callback_query_id": cb["id"], "text": answer, "show_alert": False})
                            delete_msg(msg_id)
                            msg_id = send_live_panel()
                        continue

                    elif cam_cmd == "snap":
                        answer = "📸 Foto!"
                    elif cam_cmd.startswith("pre_"):
                        preset_key = cam_cmd[4:]
                        preset = CAM_PRESETS.get(preset_key)
                        if preset:
                            answer = f"{preset['icon']} {preset['name']}!"
                            ok = click_insta360_preset(preset_key)
                            if ok:
                                current_preset = preset_key
                                caption = f"📷 Preset: {preset['name']}"
                            else:
                                answer = "❌ Insta360 app no abierta"
                        else:
                            answer = "Preset?"
                    else:
                        answer = "?"

                    print(f"{time.strftime('%H:%M:%S')} {user} -> CAM {cam_cmd}")
                    requests.post(f"{BOT_API}/answerCallbackQuery", json={"callback_query_id": cb["id"], "text": answer, "show_alert": False})
                    delete_msg(msg_id)
                    msg_id = send_live_panel(caption)
                    continue

                requests.post(f"{BOT_API}/answerCallbackQuery", json={"callback_query_id": cb["id"], "text": answer, "show_alert": False})

                if not use_gif:
                    time.sleep(0.3)
                    states = get_states()

                delete_msg(msg_id)
                if use_gif and gif_buf:
                    msg_id = send_gif_panel(states, gif_buf)
                    if not msg_id:
                        msg_id = send_static_panel(states)
                else:
                    msg_id = send_static_panel(states)

        except Exception as e:
            print(f"Error: {e}")
            time.sleep(5)

if __name__ == "__main__":
    main()
