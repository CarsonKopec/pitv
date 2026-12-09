"""The dashboard's "Restart Pi": hub request -> encrypted command -> the Pi restarts once -> back up.
No restart loops, and clear refusals (offline, old version, already restarting, failed restart)."""
import io, json, os, shutil, sys, threading, time, urllib.request, urllib.error, urllib.parse, http.cookiejar

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from lobbytest import workdir, simulated_pi, make_player, link

TMP = workdir("restart")
sim = simulated_pi(TMP)
PORT = 18767
marker, good_reboot = sim.reboots, sim.reboot_cmd
bad_reboot = f'"{sys.executable}" -c "import sys; print(\'Failed to talk to init daemon\'); sys.exit(1)"'.replace("\\", "/")
os.environ.update(TV_PASSWORD="hymn sheet 42", TV_DISCOVERY_PORT="18768", TV_BEACON_TO="127.0.0.1:9")
import tvctl

fails = []
def check(label, cond, extra=""):
    print(("PASS " if cond else "FAIL ") + label + (f"  [{extra}]" if extra and not cond else ""))
    if not cond: fails.append(label)

threading.Thread(target=tvctl.run_hub, args=(PORT, os.path.join(TMP, "hub")), daemon=True).start()
time.sleep(0.8)
hub = tvctl.HubHandler.hub
B = f"http://127.0.0.1:{PORT}"
opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))

def call(path, body=None):
    h, data = {}, None
    if body is not None:
        h = {"X-TV": "1", "Content-Type": "application/json"}; data = json.dumps(body).encode()
    req = urllib.request.Request(B + path, data=data, headers=h, method="POST" if data is not None else "GET")
    try:
        with opener.open(req, timeout=30) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")

req = urllib.request.Request(B + "/login", data=b"password=hymn+sheet+42",
                             headers={"Content-Type": "application/x-www-form-urlencoded"})
opener.open(req, timeout=10).read()

PAIR_PORTS = {}
def player(name):
    """A Pi called name; a new one is linked first, a "rebooted" one finds its link on disk."""
    port = PAIR_PORTS.setdefault(name, 18900 + 2 * len(PAIR_PORTS))
    p = make_player(tvctl, TMP, name, port)
    if not p.link:
        link(tvctl, lambda path, body: (lambda s, b: (s, json.dumps(b).encode()))(*call(path, body)), p)
    return p

def reboots():
    try:
        return open(marker).read().count("reboot")
    except OSError:
        return 0

def tv(name):
    return next(d for d in call("/api/state")[1]["displays"] if d["name"] == name)

restart = lambda name: call(f"/api/displays/{name}/restart", {})

# ---- refusals
check("unknown TV: 404", restart("nope")[0] == 404)
a = player("lobby-left")
a.sync()
reply = json.loads(a._call({"op": "sync", "status": a.status()}))
check("sync reply has no command when nothing is asked", "command" not in reply)
with hub.lock:  # a TV whose Pi last reported an older version (it can't link to 3.0, but its record stays)
    hub.status["old-pi"] = {"seen": time.time(), "ip": "10.0.0.5", "status": {"tv": "on", "version": "2.0"}}
    hub.data["displays"].setdefault("old-pi", {"label": "old-pi", "schedule": [], "override": None})
s, body = restart("old-pi")
check("old version: 409 that says to update", s == 409 and "older version" in body.get("error", ""), body)
check("new player reports started and done_command", tv("lobby-left")["status"].get("started") == a.started
      and tv("lobby-left")["status"].get("done_command") == "")
check("restart is null on the dashboard before anything is asked", tv("lobby-left")["restart"] is None)
hub.status["lobby-left"]["seen"] -= 100
s, body = restart("lobby-left")
check("offline: 409 that says to unplug it", s == 409 and "unplug" in body.get("error", ""), body)
a.sync()  # back online

# ---- a restart that works
s, body = restart("lobby-left")
check("online: restart accepted", s == 200 and body.get("ok"), body)
check("dashboard shows restarting", (tv("lobby-left")["restart"] or {}).get("phase") == "restarting")
rid = hub.restarts["lobby-left"]["id"]
a.sync()
check("the Pi ran the reboot command once", reboots() == 1, reboots())
check("the Pi saved the command id to disk before acting",
      open(os.path.join(TMP, "lobby-left", "last-command")).read().strip() == rid)
check("no problem reported after a good reboot command", a.restart_error == "")
a.sync(); a.sync()
check("more syncs from the same run: no second reboot", reboots() == 1, reboots())
check("still restarting until it comes back", tv("lobby-left")["restart"]["phase"] == "restarting")

# simulate the reboot: a new player process with the same cache
a2 = player("lobby-left")
check("after reboot the Pi remembers the last command", a2.done_command == rid)
check("after reboot started is different", a2.started != a.started)
# even if the hub kept sending the same command, the Pi must ignore it
real_call = a2._call
a2._call = lambda op, retry=True: json.dumps(
    {**a2.config, "server_time": tvctl._now_iso(), "command": {"id": rid, "action": "restart"}}).encode()     if op.get("op") == "sync" else real_call(op, retry)
a2.sync()
a2._call = real_call
check("same command again after reboot: ignored (no restart loop)", reboots() == 1, reboots())
a2.sync()
check("dashboard shows done once the Pi is back", (tv("lobby-left")["restart"] or {}).get("phase") == "done")
check("Restart button would be enabled again", tv("lobby-left")["online"])
hub.restarts["lobby-left"]["done"] -= 200
check("'back up' note goes away after a few minutes", tv("lobby-left")["restart"] is None)
check("...and the entry is gone", "lobby-left" not in hub.restarts)

# ---- a second restart later gets a new id and works again
restart("lobby-left")
check("second restart has a new id", hub.restarts["lobby-left"]["id"] != rid)
a2.sync()
check("second restart runs", reboots() == 2, reboots())

# ---- the reboot command fails
os.environ["TV_REBOOT_CMD"] = bad_reboot
c = player("cafe-tv")
c.sync()
restart("cafe-tv")
c.sync()
check("failed reboot command: no reboot", reboots() == 2, reboots())
check("failed reboot command: problem reported", c.restart_error.startswith("couldn't restart")
      and "init daemon" in c.restart_error, c.restart_error)
c.sync()
d = tv("cafe-tv")
check("dashboard shows failed with the Pi's message", (d["restart"] or {}).get("phase") == "failed"
      and "couldn't restart" in d["status"]["problem"], d)
c.sync(); c.sync()
check("failed restart isn't retried over and over", c.restart_error and reboots() == 2)
c.restart_error_until -= 601
check("the 'couldn't restart' message clears itself after 10 minutes", c.status()["problem"] == "")
os.environ["TV_REBOOT_CMD"] = good_reboot

# ---- the Pi never comes back
e = player("hall-tv")
e.sync()
restart("hall-tv")
hub.restarts["hall-tv"]["at"] -= tvctl.RESTART_GIVE_UP + 10
check("not back after the give-up time: failed", tv("hall-tv")["restart"]["phase"] == "failed")
e.sync()
check("stale request isn't sent to the Pi", reboots() == 2, reboots())
hub.restarts["hall-tv"]["at"] -= 600
check("failed note goes away after a while", tv("hall-tv")["restart"] is None)

# ---- marker can't be saved: don't restart
f = player("side-tv")
f.sync()
os.makedirs(f.done_path)  # a folder where the file should go: writing it fails
restart("side-tv")
f.sync()
check("can't save the marker: no reboot", reboots() == 2, reboots())
check("can't save the marker: problem reported", "can't save" in f.restart_error, f.restart_error)
f.sync()
check("can't save the marker: not retried", reboots() == 2)

# ---- forgetting a TV clears its restart
restart("lobby-left")
call("/api/displays/lobby-left/forget", {})
check("forget clears a pending restart", "lobby-left" not in hub.restarts)

# ---- dashboard page has the button
s, page = 200, opener.open(B + "/", timeout=10).read().decode()
check("dashboard has the Restart Pi button", "Restart Pi" in page and "/restart`" in page)

print(f"\n{'ALL PASSED' if not fails else str(len(fails)) + ' FAILED'}")
os._exit(1 if fails else 0)
