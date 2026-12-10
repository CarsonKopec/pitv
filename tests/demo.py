"""Try the dashboard without any Pi or TV: a hub and three simulated Pis, all on this computer.

    python tests/demo.py

Then open:
    http://127.0.0.1:18770   the dashboard (password: demo)
    http://127.0.0.1:18769   the simulated TVs, where the link codes appear

lobby-left and cafe-tv show up under Nearby Pis by themselves. hall-tv doesn't announce itself:
add it with "Add one by IP address" and 127.0.0.1. Restart Pi works too (a simulated Pi is back
about 20 seconds later). Settings on a TV's card shows made-up Wi-Fi networks around it: their
password is  demo-wifi-pass  (try a wrong one too). Ctrl+C stops everything. Needs Pillow and the cryptography package;
videos need ffmpeg too (a simulated TV stays black while a video "plays").
Nothing is sent out on the network: announcements and beacons go to 127.0.0.1 only.
"""
import json, os, subprocess, sys, tempfile, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from lobbytest import FAKE_NMCLI, SRC, command, simulated_pi

HUB_PORT, DISCOVERY, VIEWER = 18770, 18771, 18769
PIS = [  # name, link port, beacon port, announces itself
    ("lobby-left", 18772, 18774, True),
    ("cafe-tv", 18773, 18775, True),
    ("hall-tv", 47812, 18776, False),  # the standard link port, so "Add one by IP address" finds it
]
BOOT_SECONDS = 20

try:
    from PIL import Image, ImageChops
except ImportError:
    sys.exit("The demo needs Pillow: pip install pillow")

root = tempfile.mkdtemp(prefix="tvctl-demo-")
tvctl_py = os.path.join(SRC, "tvctl.py")


def start(args, env, log_name):
    log = open(os.path.join(root, log_name), "a", encoding="utf-8")
    return subprocess.Popen([sys.executable, "-u", tvctl_py] + args, env=env, stdout=log, stderr=subprocess.STDOUT)


# ---- the hub
hub_env = dict(os.environ, TV_PASSWORD="demo", TV_HUB_NAME="demo-hub", TV_DISCOVERY_PORT=str(DISCOVERY), TV_UPDATE_CHECK="off",
               TV_BEACON_TO=",".join(f"127.0.0.1:{b}" for _, _, b, _ in PIS), PYTHONIOENCODING="utf-8")
hub = start(["hub", str(HUB_PORT), "--data", os.path.join(root, "hub")], hub_env, "hub.log")

# ---- the Pis, each with its own fake screen and fake cec-ctl; "reboot" stops the process
reboot = os.path.join(root, "reboot.py")
with open(reboot, "w") as f:
    f.write("import os, signal\nos.kill(os.getppid(), signal.SIGTERM)\n")
# Videos "play" for 8 seconds each (a simulated TV can't show them: it stays black meanwhile)
player = os.path.join(root, "player.py")
with open(player, "w") as f:
    f.write("import time\ntime.sleep(8)\n")
pis = {}
for name, link_port, beacon_port, announces in PIS:
    folder = os.path.join(root, name)
    os.makedirs(folder)
    sim = simulated_pi(folder)
    nm, nm_state = os.path.join(folder, "nm"), os.path.join(folder, "nm-state.json")
    os.makedirs(nm)
    with open(nm_state, "w", encoding="utf-8") as f:  # the Wi-Fi around this Pi (see fake_nmcli.py)
        json.dump({"device": "wlan0", "active": "5d0c3f0e-7a51-4f3e-9d0a-000000000001", "networks": [
            {"ssid": "Church-Staff", "signal": 74, "security": "WPA2", "password": "demo-wifi-pass"},
            {"ssid": "Church-Guest", "signal": 81, "security": ""},
            {"ssid": "Youth Room", "signal": 52, "security": "WPA2 WPA3", "password": "demo-wifi-pass"},
            {"ssid": "Sanctuary AV", "signal": 38, "security": "WPA3", "password": "demo-wifi-pass"},
            {"ssid": "Office (staff login)", "signal": 30, "security": "WPA2 802.1X"},
            {"ssid": "", "signal": 22, "security": "WPA2", "password": "demo-wifi-pass", "hidden": True}],
            "profiles": [{"uuid": "5d0c3f0e-7a51-4f3e-9d0a-000000000001", "id": "preconfigured", "ssid": "Church-Staff",
                          "psk": "demo-wifi-pass", "key_mgmt": "wpa-psk", "autoconnect": True, "priority": 0,
                          "hidden": False, "file": None}]}, f)
    env = dict(os.environ, TV_NAME=name, TV_CACHE=os.path.join(folder, "cache"), TV_PAIR_PORT=str(link_port),
               TV_BEACON_PORT=str(beacon_port), TV_ANNOUNCE_TO=f"127.0.0.1:{DISCOVERY if announces else 9}",
               TV_REBOOT_CMD=command(sys.executable, reboot), TV_VIDEO_PLAYER=command(sys.executable, player),
               TV_NMCLI=FAKE_NMCLI, TV_NM_DIR=nm, FAKE_NM_STATE=nm_state, PYTHONIOENCODING="utf-8")
    pis[name] = {"env": env, "fb": sim.fb, "proc": None, "down_since": None}


def boot(name):
    pis[name]["proc"] = start(["player"], pis[name]["env"], f"{name}.log")
    pis[name]["down_since"] = None


# ---- a page showing what each simulated TV shows
def screen_png(path):
    raw = open(path, "rb").read()
    lo, hi = Image.frombytes("LA", (1920, 1080), raw).split()  # 16-bit RGB565, little-endian
    r = hi.point(lambda v: v & 0xF8)
    g = ImageChops.add(hi.point(lambda v: (v & 7) << 5), lo.point(lambda v: (v >> 3) & 0x1C))
    b = lo.point(lambda v: (v & 0x1F) << 3)
    out = BytesIO()
    Image.merge("RGB", (r, g, b)).resize((960, 540)).save(out, "PNG")
    return out.getvalue()


PAGE = """<!doctype html><meta charset="utf-8"><title>Simulated TVs</title>
<style>body{font:15px system-ui,sans-serif;background:#111;color:#ddd;margin:1rem}
.tvs{display:grid;grid-template-columns:repeat(auto-fill,minmax(420px,1fr));gap:1rem}
img{width:100%;aspect-ratio:16/9;background:#000;border-radius:6px;display:block}</style>
<h1 style="font-size:1.1rem">Simulated TVs</h1><div class="tvs">""" + "".join(
    f'<div><p><b>{n}</b> <span id="s-{n}"></span></p><img id="i-{n}" alt="{n}"></div>' for n, *_ in PIS) + """</div>
<script>setInterval(async () => { const st = await (await fetch('/state')).json();
for (const [n, s] of Object.entries(st)) { document.getElementById('s-' + n).textContent = s;
document.getElementById('i-' + n).src = '/tv/' + n + '.png?' + Date.now(); } }, 1000);</script>"""


class Viewer(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def send(self, body, ctype):
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = self.path.split("?")[0]
        if path == "/":
            return self.send(PAGE.encode(), "text/html; charset=utf-8")
        if path == "/state":
            import json
            st = {n: "(restarting)" if p["down_since"] else "" for n, p in pis.items()}
            return self.send(json.dumps(st).encode(), "application/json")
        name = path[len("/tv/"):-len(".png")] if path.startswith("/tv/") and path.endswith(".png") else None
        if name in pis:
            return self.send(screen_png(pis[name]["fb"]), "image/png")
        self.send_error(404)


viewer = ThreadingHTTPServer(("127.0.0.1", VIEWER), Viewer)
threading.Thread(target=viewer.serve_forever, daemon=True).start()
time.sleep(1.5)
for name in pis:
    boot(name)

print(f"Dashboard:      http://127.0.0.1:{HUB_PORT}   (password: demo)")
print(f"Simulated TVs:  http://127.0.0.1:{VIEWER}")
print(f"Logs and data:  {root}")
print("Ctrl+C stops everything.")
try:
    while True:
        time.sleep(1)
        if hub.poll() is not None:
            print(f"The hub stopped. See {os.path.join(root, 'hub.log')}")
            break
        for name, p in pis.items():
            if p["proc"].poll() is not None:
                if p["down_since"] is None:
                    p["down_since"] = time.time()
                    print(f"{name} stopped (restart?); booting it again in {BOOT_SECONDS} s")
                elif time.time() - p["down_since"] > BOOT_SECONDS:
                    boot(name)
except KeyboardInterrupt:
    pass
finally:
    for proc in [hub] + [p["proc"] for p in pis.values()]:
        if proc and proc.poll() is None:
            proc.terminate()
    viewer.shutdown()
    print("Stopped.")
