"""Updates from GitHub Releases, against a stand-in GitHub on this computer: the hub checks and
downloads a release, its root helper installs it and goes back if the new version doesn't come
up; the Pis get the hub's version over the encrypted link, show the log on their screen, and go
back by themselves if the new version doesn't check in; Roll back, for the hub and for a Pi."""
import http.cookiejar, http.server, io, json, os, re, shutil, sys, tarfile, threading, time, urllib.error, urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from lobbytest import SRC, workdir, simulated_pi, make_player, link

TMP = workdir("updates")
sim = simulated_pi(TMP)
GH_PORT, HUB_PORT, DISC_PORT = 18750, 18751, 18752
os.environ.update(TV_UPDATE_API=f"http://127.0.0.1:{GH_PORT}", TV_PASSWORD="pw", TV_HUB_NAME="update-hub",
                  TV_DISCOVERY_PORT=str(DISC_PORT), TV_BEACON_TO="127.0.0.1:9")
import tvctl

fails = []
def check(label, cond, extra=""):
    print(("PASS " if cond else "FAIL ") + label + (f"  [{extra}]" if extra and not cond else ""))
    if not cond: fails.append(label)

def read(path):
    with open(path, "rb") as f: return f.read()

# ---------------------------------------------------------------- a stand-in for GitHub
def tarball(version, says=None):
    """A source tarball like GitHub's: one top folder, the repo inside."""
    source = re.sub(r'^VERSION = "[0-9.]+"', f'VERSION = "{says or version}"', read(os.path.join(SRC, "tvctl.py")).decode(),
                    flags=re.M).encode()
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name, data in (("tvctl.py", source), ("dashboard.html", read(os.path.join(SRC, "dashboard.html"))),
                           ("README.md", b"readme")):
            info = tarfile.TarInfo(f"CarsonKopec-pitv-1a2b3c4/{name}")
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()

RELEASES = [
    {"tag_name": "v9.9", "name": "Faster pictures", "body": "Notes for 9.9", "draft": False, "prerelease": False,
     "published_at": "2026-12-01T10:00:00Z"},
    {"tag_name": "v9.8", "name": "", "body": "", "draft": False, "prerelease": False, "published_at": "2026-11-01T10:00:00Z"},
    {"tag_name": "v10.0", "draft": False, "prerelease": True},
    {"tag_name": "v11.0", "draft": True, "prerelease": False},
    {"tag_name": "nightly", "draft": False, "prerelease": False},
]
TARBALLS = {"v9.9": tarball("9.9"), "v9.8": tarball("9.8", says="9.7")}  # 9.8's tvctl.py says another version
hits = []

class FakeGitHub(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args): pass
    def do_GET(self):
        hits.append((self.path, self.headers.get("User-Agent", "")))
        tag = self.path.rsplit("/", 1)[-1]
        if self.path.startswith("/repos/CarsonKopec/pitv/releases"):
            body = json.dumps(RELEASES).encode()
        elif self.path.startswith("/repos/CarsonKopec/pitv/tarball/") and tag in TARBALLS:
            body = TARBALLS[tag]
        else:
            self.send_response(404); self.end_headers(); return
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

github = http.server.ThreadingHTTPServer(("127.0.0.1", GH_PORT), FakeGitHub)
threading.Thread(target=github.serve_forever, daemon=True).start()

# ---------------------------------------------------------------- the hub
DATA = os.path.join(TMP, "hub")
threading.Thread(target=tvctl.run_hub, args=(HUB_PORT, DATA), daemon=True).start()
time.sleep(1)
hub = tvctl.HubHandler.hub
opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
def call(path, body=None, raw=None, headers=None):
    h = dict(headers or {}); data = raw
    if body is not None:
        data = json.dumps(body).encode(); h.update({"Content-Type": "application/json", "X-TV": "1"})
    req = urllib.request.Request(f"http://127.0.0.1:{HUB_PORT}" + path, data=data, headers=h)
    try:
        with opener.open(req, timeout=60) as r: return r.status, r.read()
    except urllib.error.HTTPError as e: return e.code, e.read()
call("/login", raw=b"password=pw", headers={"Content-Type": "application/x-www-form-urlencoded"})
def state(): return json.loads(call("/api/state")[1])
def tv(name="lobby-left"): return next(d for d in state()["displays"] if d["name"] == name)

u = state()["updates"]
check("before checking, no update is offered", u["newer"] == [] and not u["checked"], u)
s, body = call("/api/updates/check", {})
check("Check for updates asks GitHub", s == 200, (s, body))
check("...with a User-Agent, as GitHub's API needs", hits and hits[-1][1].startswith("tvctl-hub/"), hits[-1:])
u = state()["updates"]
check("releases newer than the hub, newest first; no pre-releases, drafts or odd tags",
      [r["version"] for r in u["newer"]] == ["9.9", "9.8"], u["newer"])
check("a release's notes and date come along", u["newer"][0]["notes"] == "Notes for 9.9" and u["newer"][0]["published"] == "2026-12-01")

tvctl.HUB_UPDATER_UNIT = os.path.join(TMP, "no-such-helper.path")
s, body = call("/api/updates/hub", {"version": "9.9"})
check("without its update helper, the hub says how to set it up", s == 409 and (b"setup-hub" in body), (s, body))
tvctl.HUB_UPDATER_UNIT = os.path.join(TMP, "tvctl-hub-update.path")
open(tvctl.HUB_UPDATER_UNIT, "w").close()
REQUEST = os.path.join(DATA, "update-request.json")
s, body = call("/api/updates/hub", {"version": "9.8"})
check("a release whose tvctl.py says another version is refused", s == 502 and b"9.7" in body, (s, body))
check("...and nothing is asked of the helper", not os.path.exists(REQUEST))
s, body = call("/api/updates/hub", {"version": "9.9"})
check("Update hub: the release is downloaded and checked", s == 200, (s, body))
check("...kept in the hub's data folder", tvctl._version_of(read(os.path.join(DATA, "updates", "9.9", "tvctl.py"))) == "9.9")
check("...and the helper is asked to install it", tvctl._read_json(REQUEST, {}) == {"action": "update", "version": "9.9"})
check("the dashboard shows it waiting for the helper", state()["updates"]["hub_update"]["state"] == "waiting")
check("a second Update while one waits is refused", call("/api/updates/hub", {"version": "9.9"})[0] == 409)

# The helper, as systemd runs it (as root) on a real hub; here with stand-ins for the service.
hub.lib = HUBLIB = os.path.join(TMP, "hublib")
def fresh_hublib():
    shutil.rmtree(HUBLIB, ignore_errors=True)
    os.makedirs(HUBLIB)
    for name in tvctl.UPDATE_FILES:
        shutil.copy(os.path.join(SRC, name), HUBLIB)
fresh_hublib()
service_restarts = []
tvctl._restart_hub_service = lambda: service_restarts.append(1)
def helper(*answers):
    """Run the helper; answers: does the hub answer on the version asked (once per restart)."""
    queue = list(answers)
    tvctl._hub_answers = lambda port, version, seconds=60: queue.pop(0)
    return tvctl.apply_hub_update(DATA, HUB_PORT, lib=HUBLIB)
def hub_status(): return tvctl._read_json(os.path.join(DATA, "hub-update.json"), {})
def hub_version(): return tvctl._version_of(read(os.path.join(HUBLIB, "tvctl.py")))

code = helper(True)
check("the helper installs the release", code == 0 and hub_version() == "9.9", hub_status().get("log"))
check("...keeps the version before, for Roll back", tvctl._previous_version(HUBLIB) == tvctl.VERSION)
check("...restarts the hub and says it's done", service_restarts == [1] and hub_status()["state"] == "done")
check("...and takes the request away", not os.path.exists(REQUEST))
check("no request: the helper does nothing", helper() == 0 and hub_version() == "9.9")
check("the dashboard offers Roll back hub", state()["updates"]["hub_previous"] == tvctl.VERSION)

s, _ = call("/api/updates/hub", {"rollback": True})
check("Roll back hub asks the helper", s == 200 and tvctl._read_json(REQUEST, {}) == {"action": "rollback"})
code = helper(True)
check("Roll back hub puts the version before back", code == 0 and hub_version() == tvctl.VERSION, hub_status().get("log"))

fresh_hublib()
call("/api/updates/hub", {"version": "9.9"})
code = helper(False, True)
st = hub_status()
check("a new version that doesn't answer is taken out again", code == 1 and hub_version() == tvctl.VERSION
      and st["state"] == "rolled back", st)
check("...and the log says why", any("didn't answer" in line for line in st["log"]), st["log"])
check("the dashboard shows that log", state()["updates"]["hub_update"]["state"] == "rolled back")

# ---------------------------------------------------------------- a Pi
A = make_player(tvctl, TMP, "lobby-left", 18753, 18754)
link(tvctl, call, A)
A.sync()
check("a linked Pi says it can update from here", tv()["status"].get("can_update") is True)
LIB = sim.lib
with open(os.path.join(LIB, "tvctl.py"), "ab") as f:
    f.write(b"\n# the copy before the update\n")
before = read(os.path.join(LIB, "tvctl.py"))
guards, restarted = [], []
def watch(p):
    p._start_guard = lambda lib, uid: guards.append((lib, uid))
    p._restart_self = lambda: restarted.append(p)
watch(A)
s, body = call("/api/displays/lobby-left/update", {})
check("Update sent to the Pi", s == 200, (s, body))
check("the dashboard shows it on its way", tv()["update_sent"] == "update")
screen_before = read(sim.fb)
A.sync()
us = A.update_state or {}
check("the Pi gets the hub's version over the encrypted link and installs it",
      read(os.path.join(LIB, "tvctl.py")) == read(os.path.join(SRC, "tvctl.py")), us.get("log"))
check("...keeps the version before", read(os.path.join(LIB, "previous", "tvctl.py")) == before)
check("...starts the guard, then restarts on the new version", guards == [(LIB, us.get("id"))] and restarted == [A])
check("...and is trying it until it checks in", us.get("state") == "trying")
check("the update's log was on the TV", read(sim.fb) != screen_before)
d = tv()
check("the dashboard followed it step by step", (d["status"].get("update") or {}).get("state") == "trying"
      and len(d["status"]["update"]["log"]) >= 5 and not d["update_sent"], d["status"].get("update"))

A2 = make_player(tvctl, TMP, "lobby-left", 18753, 18754)  # the new version starting (same folder)
A2._after_update()
A2.sync()
check("once the new version checks in, the update is done", A2.update_state["state"] == "done", A2.update_state)
A2.sync()
check("...and the dashboard says so", tv()["status"]["update"]["state"] == "done")
check("a guard finds it checked in and leaves it alone",
      tvctl.update_guard(LIB, A2.cache, us["id"]) == 0 and read(os.path.join(LIB, "tvctl.py")) == read(os.path.join(SRC, "tvctl.py")))

# A new version that never checks in: the guard (systemd runs it from the version before) goes back.
st = dict(A2.update_state, state="trying")
tvctl._write_json(A2.update_path, st)
player_restarts = []
tvctl._restart_player_service = lambda: player_restarts.append(1)
tvctl.update_guard(LIB, A2.cache, st["id"])
st = tvctl._read_json(A2.update_path, {})
check("the guard puts the version before back if the new one didn't check in",
      read(os.path.join(LIB, "tvctl.py")) == before and st["state"] == "rolled back" and player_restarts == [1], st.get("log"))
A3 = make_player(tvctl, TMP, "lobby-left", 18753, 18754)  # the old version starting again
watch(A3)
screen_before = read(sim.fb)
A3._after_update()
check("after going back, the Pi shows what happened on its TV for 10 minutes",
      A3.update_state.get("shown") and A3.hold_until > time.monotonic() + 500 and read(sim.fb) != screen_before)
A3.sync()
check("...and the dashboard shows it", tv()["status"]["update"]["state"] == "rolled back")

# A download that doesn't match its checksum: nothing is installed.
hub._own_files()
hub.own["sha"]["tvctl.py"] = "0" * 64
call("/api/displays/lobby-left/update", {})
A3.hold_until = 0
A3.sync()
st = A3.update_state
check("a file that doesn't match its checksum fails the update", st["state"] == "failed" and "checksum" in st["log"][-1], st["log"][-2:])
check("...nothing is installed and nothing restarts", read(os.path.join(LIB, "tvctl.py")) == before and restarted == [A])
check("...and the TV shows the log", A3.hold_until > time.monotonic() + 500)
hub.own = None
A3.sync()
check("the dashboard shows the failure and its log", tv()["status"]["update"]["state"] == "failed")

# Roll back from the dashboard.
with open(os.path.join(LIB, "tvctl.py"), "wb") as f:
    f.write(read(os.path.join(SRC, "tvctl.py")))
s, body = call("/api/displays/lobby-left/rollback", {})
check("Roll back sent to the Pi", s == 200, (s, body))
A3.sync()
check("Roll back puts the version before back and restarts", read(os.path.join(LIB, "tvctl.py")) == before
      and restarted == [A, A3] and A3.update_state["action"] == "rollback", A3.update_state.get("log"))

# What the hub refuses.
A3.update_state = None
A3.sync()
with hub.lock:
    hub.status["lobby-left"]["status"]["can_update"] = False
s, body = call("/api/displays/lobby-left/update", {})
check("a Pi whose version can't update from here: told to update it by hand", s == 409 and b"by hand" in body, body)
with hub.lock:
    hub.status["lobby-left"]["seen"] = 0
check("an offline Pi isn't sent an update", call("/api/displays/lobby-left/update", {})[0] == 409)
A3.sync()
with hub.lock:
    hub.status["lobby-left"]["status"]["version"] = "3.0.1"
s, body = call("/api/updates/tvs", {})
check("Update TVs sends it to every online TV on another version", s == 200 and json.loads(body)["count"] == 1, body)
hub.pi_updates.clear()
try:
    A3._call({"op": "update-file", "name": "../hub.json"})
    check("a Pi can only download the program's own files", False)
except urllib.error.HTTPError as e:
    check("a Pi can only download the program's own files", e.code == 400)

print(f"\nfiles in {TMP}")
print("\nALL PASSED" if not fails else f"\n{len(fails)} FAILED: {fails}")
os._exit(1 if fails else 0)
