"""Linking and the encrypted link with nothing but Python and the cryptography package (no Pillow),
which is all a hub needs. Run it with a distro's own python3 to check its packaged library, for
example on the Debian or Ubuntu that runs your hub."""
import json, os, stat, sys, threading, time, urllib.error, urllib.request, http.cookiejar

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from lobbytest import workdir, simulated_pi

TMP = workdir("minimal")
simulated_pi(TMP)
os.environ.update(TV_PASSWORD="pw", TV_DISCOVERY_PORT="18797", TV_BEACON_TO="127.0.0.1:18798", TV_HUB_NAME="test-hub",
                  TV_NAME="lobby-left", TV_CACHE=os.path.join(TMP, "pi"), TV_PAIR_PORT="18799",
                  TV_BEACON_PORT="18798", TV_ANNOUNCE_TO="127.0.0.1:18797")
import tvctl
import cryptography
print("python", sys.version.split()[0], "cryptography", cryptography.__version__)

fails = []
def check(label, cond, extra=""):
    print(("PASS " if cond else "FAIL ") + label + (f"  [{extra}]" if extra and not cond else ""))
    if not cond: fails.append(label)

threading.Thread(target=tvctl.run_hub, args=(18796, os.path.join(TMP, "hub")), daemon=True).start()
time.sleep(1)
opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
def call(path, body=None, raw=None, headers=None):
    h = dict(headers or {}); data = raw
    if body is not None:
        data = json.dumps(body).encode(); h.update({"Content-Type": "application/json", "X-TV": "1"})
    req = urllib.request.Request("http://127.0.0.1:18796" + path, data=data, headers=h)
    try:
        with opener.open(req, timeout=60) as r: return r.status, r.read()
    except urllib.error.HTTPError as e: return e.code, e.read()
call("/login", raw=b"password=pw", headers={"Content-Type": "application/x-www-form-urlencoded"})

pi = tvctl.Player()
pi._waiting_screen = lambda: None  # drawing needs Pillow; the screens are tested in test_linking.py
pi.start_background()
ok = False
for _ in range(30):
    if any(n["id"] == pi.identity.id for n in json.loads(call("/api/state")[1])["nearby"]): ok = True; break
    time.sleep(0.3)
check("the hub hears the Pi's announcement", ok)
check("Link click", call(f"/api/nearby/{pi.identity.id}/start", {})[0] == 200)
s, body = call(f"/api/nearby/{pi.identity.id}/link", {"code": pi.pairing["code"]})
check("the code links the Pi", s == 200, (s, body))
pi.hold_until = 0
pi.sync()
check("encrypted check-in works", pi.hub_error == "" and pi.link["confirmed"], pi.hub_error)
check("tvctl check over the encrypted link", pi.check() == 0)
pi.channel_born -= tvctl.ROTATE_SECONDS + 1
pi.sync()
check("new session keys", pi.hub_error == "")
if os.name == "posix":
    for path in (os.path.join(TMP, "hub", "identity.key"), os.path.join(TMP, "pi", "identity.key")):
        mode = stat.S_IMODE(os.stat(path).st_mode)
        check(f"{os.path.relpath(path, TMP)} is readable by its owner only", mode == 0o600, oct(mode))
call("/api/displays/lobby-left/forget", {})
pi.sync()
check("removal reaches the Pi", pi.link is None)
print(f"\nfiles in {TMP}")
print("\nALL PASSED" if not fails else f"\n{len(fails)} FAILED: {fails}")
os._exit(1 if fails else 0)
