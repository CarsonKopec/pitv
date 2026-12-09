"""The hub as the installers run it: its own process, the password in its data folder, a log file
(as on Windows), then a simulated Pi links to it. Needs only the cryptography package."""
import json, os, stat, subprocess, sys, time, urllib.error, urllib.parse, urllib.request, http.cookiejar

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from lobbytest import SRC, workdir, simulated_pi

TMP = workdir("hub-service")
simulated_pi(TMP)
PORT, DISC = 18795, 18794
PASSWORD = "test pw 9"
data_dir = os.path.join(TMP, "data")
os.makedirs(data_dir)
with open(os.path.join(data_dir, "password"), "w", encoding="utf-8") as f:
    f.write(PASSWORD)  # where setup-hub.sh and setup-hub-windows.ps1 put it

B = f"http://127.0.0.1:{PORT}"
fails = []
def check(label, cond, extra=""):
    print(("PASS " if cond else "FAIL ") + label + (f"  [{extra}]" if extra and not cond else ""))
    if not cond: fails.append(label)

def get(url, data=None, opener=urllib.request.build_opener(), headers=None, timeout=30):
    req = urllib.request.Request(url, data=data, headers=headers or {})
    try:
        with opener.open(req, timeout=timeout) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()

hub_env = dict(os.environ, TV_DISCOVERY_PORT=str(DISC), TV_BEACON_TO="127.0.0.1:9", PYTHONUNBUFFERED="1")
hub_env.pop("TV_PASSWORD", None)
hub = subprocess.Popen([sys.executable, os.path.join(SRC, "tvctl.py"), "hub", str(PORT), "--data", data_dir, "--log"],
                       env=hub_env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
try:
    status = None
    deadline = time.time() + 30
    while time.time() < deadline and hub.poll() is None:  # wait for it to come up, like the setup scripts do
        try:
            status, _ = get(B + "/favicon.ico", timeout=3); break
        except OSError:
            time.sleep(0.3)
    if status is None:
        try:
            print(open(os.path.join(data_dir, "hub.log"), encoding="utf-8").read()[-2000:])
        except OSError:
            pass
        check("the hub starts", False, "exited" if hub.poll() is not None else "no answer in 30 s")
        raise SystemExit(1)
    check("favicon answers 204 (what the setup scripts wait for)", status == 204, status)

    jar = http.cookiejar.CookieJar()
    op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
    form = {"Content-Type": "application/x-www-form-urlencoded"}
    s, _ = get(B + "/login", urllib.parse.urlencode({"password": "wrong"}).encode(), op, form)
    check("wrong password refused", s == 401)
    s, page = get(B + "/login", urllib.parse.urlencode({"password": PASSWORD}).encode(), op, form)
    check("password from the data folder's password file works", s == 200 and b"renderTVs" in page, s)

    os.environ.update(TV_NAME="office-test-pi", TV_CACHE=os.path.join(TMP, "pi"), TV_PAIR_PORT="18797",
                      TV_BEACON_PORT="18798", TV_ANNOUNCE_TO=f"127.0.0.1:{DISC}")
    import tvctl
    pi = tvctl.Player()
    pi._waiting_screen = lambda: None  # no Pillow needed
    pi.start_background()
    post = lambda path, body: get(B + path, json.dumps(body).encode(), op, {"Content-Type": "application/json", "X-TV": "1"})
    seen = False
    for _ in range(30):
        seen = any(n["id"] == pi.identity.id for n in json.loads(get(B + "/api/state", opener=op)[1])["nearby"])
        if seen: break
        time.sleep(0.3)
    check("the hub hears the Pi", seen)
    check("Link click", post(f"/api/nearby/{pi.identity.id}/start", {})[0] == 200)
    check("the code from the Pi's screen links it",
          post(f"/api/nearby/{pi.identity.id}/link", {"code": pi.pairing["code"]})[0] == 200)
    check("tvctl check: the encrypted link works", pi.check() == 0)
    s, body = get(B + "/api/state", opener=op)
    check("it shows on the dashboard", s == 200 and [d["name"] for d in json.loads(body)["displays"]] == ["office-test-pi"])

    log = open(os.path.join(data_dir, "hub.log"), encoding="utf-8").read()
    check("hub.log has the start-up line", f"tvctl {tvctl.VERSION} hub" in log and "no password" not in log, log[:200])
    check("hub.log records refused logins", '"POST /login HTTP/1.1" 401' in log)
    check("hub.json written in the data folder", os.path.exists(os.path.join(data_dir, "hub.json")))
    check("the hub's private key is in the data folder", os.path.getsize(os.path.join(data_dir, "identity.key")) == 32)
    if os.name == "posix":
        for f in ("identity.key", "hub.json"):
            mode = stat.S_IMODE(os.stat(os.path.join(data_dir, f)).st_mode)
            check(f"{f} is readable by the hub's user only", mode & 0o077 == 0, oct(mode))
finally:
    hub.terminate()
    hub.wait(10)

print(f"\nfiles in {TMP}")
print("\nALL PASSED" if not fails else f"\n{len(fails)} FAILED: {fails}")
os._exit(1 if fails else 0)
