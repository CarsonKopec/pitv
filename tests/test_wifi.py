"""A Pi's Wi-Fi from its Settings on the dashboard, with fake_nmcli.py standing in for NetworkManager:
looking for networks; joining one with a wrong password, one that can't reach the hub, the right one,
a saved one, a hidden one and odd names; going back to the old network when it doesn't work; a switch
cut short by a restart; forgetting one; refusals; and passwords never kept or put on a command line."""
import http.cookiejar, json, os, sys, threading, time, urllib.error, urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from lobbytest import workdir, simulated_pi, make_player, link, FAKE_NMCLI

TMP = workdir("wifi")
sim = simulated_pi(TMP)
PORT = 18744
os.environ.update(TV_PASSWORD="choir loft 7", TV_DISCOVERY_PORT="18745", TV_BEACON_TO="127.0.0.1:9")
import tvctl

tvctl.WIFI_CHECK = 4  # seconds a new network gets to reach the hub (90 on a Pi)
logged = []
real_log = tvctl.log
tvctl.log = lambda *parts: (logged.append(" ".join(map(str, parts))), real_log(*parts))

fails = []
def check(label, cond, extra=""):
    print(("PASS " if cond else "FAIL ") + label + (f"  [{extra}]" if extra and not cond else ""))
    if not cond:
        fails.append(label)

# ---- the Pi's NetworkManager, acted out by fake_nmcli.py
NM = os.path.join(TMP, "nm")  # stands in for /etc/NetworkManager/system-connections
os.makedirs(NM)
NM_STATE = os.path.join(TMP, "nm-state.json")
STAFF = "5d0c3f0e-7a51-4f3e-9d0a-111111111111"  # the network the Pi was set up on (Raspberry Pi Imager's)
PW = {"staff": "staff-pass-1", "youth": " youth room: 2024 \\o/ ;# ", "cafe": "back\\slash;pw x",
      "digits": "digits-only-net", "secret": "hidden-pass-9"}
nets = [
    {"ssid": "Church-Staff", "signal": 72, "security": "WPA2", "password": PW["staff"], "hub": True},
    {"ssid": "Church-Staff", "signal": 40, "security": "WPA2", "password": PW["staff"], "hub": True},
    {"ssid": "Church-Guest", "signal": 80, "security": "", "hub": False},  # an isolated guest network
    {"ssid": "Youth Room", "signal": 55, "security": "WPA2 WPA3", "password": PW["youth"], "hub": True},
    {"ssid": "Neighbor Corp", "signal": 30, "security": "WPA2 802.1X", "hub": True},
    {"ssid": "Old Router", "signal": 20, "security": "WEP", "hub": True},
    {"ssid": "Café;Wi\\Fi", "signal": 45, "security": "WPA2", "password": PW["cafe"], "hub": True},
    {"ssid": "12345", "signal": 35, "security": "WPA3", "password": PW["digits"], "hub": True},
    {"ssid": "Secret Room", "signal": 50, "security": "WPA2", "password": PW["secret"], "hub": True, "hidden": True},
]
with open(NM_STATE, "w", encoding="utf-8") as f:
    json.dump({"device": "wlan0", "networks": nets, "active": STAFF, "profiles": [
        {"uuid": STAFF, "id": "preconfigured", "ssid": "Church-Staff", "psk": PW["staff"], "key_mgmt": "wpa-psk",
         "autoconnect": True, "priority": 0, "hidden": False, "file": None}]}, f, ensure_ascii=False)

def nm():
    for _ in range(50):
        try:
            with open(NM_STATE, encoding="utf-8") as f:
                return json.load(f)
        except (ValueError, PermissionError):
            time.sleep(0.02)

def nm_set(**changes):
    st = nm()
    st.update(changes)
    with open(NM_STATE, "w", encoding="utf-8") as f:
        json.dump(st, f, ensure_ascii=False)

def calls():
    with open(NM_STATE + ".calls", encoding="utf-8") as f:
        return [json.loads(line) for line in f]

def profile(ssid):
    return [p for p in nm()["profiles"] if p["ssid"] == ssid]

os.environ.update(TV_NMCLI=FAKE_NMCLI, TV_NM_DIR=NM, FAKE_NM_STATE=NM_STATE)

# ---- small pieces
check("terse fields: escaped colons and backslashes", tvctl._nm_split(r"*:Café\:Wi\\Fi:45") == ["*", "Café:Wi\\Fi", "45"])
check("network kinds", [tvctl._wifi_kind(x) for x in ("", "WPA2", "WPA1 WPA2", "WPA2 WPA3", "WPA3", "WPA2 802.1X",
                                                       "WEP", "OWE")]
      == ["open", "wpa", "wpa", "wpa", "sae", "enterprise", "wep", "owe"])
check("passwords: 8 to 63 typed characters, or 64 hex digits",
      [tvctl._wifi_password_ok(x) for x in ("1234567", "12345678", "x" * 63, "x" * 64, "ab" * 32, "pässwörd123", 12345678)]
      == [False, True, True, False, True, False, False])
check("network names: 1 to 32 bytes", [tvctl._wifi_name_ok(x) for x in ("", "a", "é" * 16, "é" * 17, "a\nb", None)]
      == [False, True, True, False, False, False])
check("profile names: plain when that's clear, else bytes",
      [tvctl._kf_ssid(x) for x in ("Church Staff", "12345", "a;b", " lead")]
      == ["Church\\sStaff", "49;50;51;52;53;", "97;59;98;", "32;108;101;97;100;"])
check("TV_NMCLI=off: Wi-Fi settings off", "turned off" in tvctl.WiFi({"TV_NMCLI": "off"}, "x").state()["why"])
check("no nmcli: says what to do instead", "raspi-config" in
      tvctl.WiFi({"TV_NMCLI": os.path.join(TMP, "no-such-nmcli")}, "x").state()["why"])

# ---- a hub, and a Pi whose check-ins only reach it from networks that lead there
threading.Thread(target=tvctl.run_hub, args=(PORT, os.path.join(TMP, "hub")), daemon=True).start()
time.sleep(0.8)
hub = tvctl.HubHandler.hub
B = f"http://127.0.0.1:{PORT}"
opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))

def call(path, body=None):
    h, data = {}, None
    if body is not None:
        h = {"X-TV": "1", "Content-Type": "application/json"}
        data = json.dumps(body).encode()
    req = urllib.request.Request(B + path, data=data, headers=h, method="POST" if data is not None else "GET")
    try:
        with opener.open(req, timeout=30) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")

opener.open(urllib.request.Request(B + "/login", data=b"password=choir+loft+7",
                                   headers={"Content-Type": "application/x-www-form-urlencoded"}), timeout=10).read()

def reaches_hub():
    st = nm()
    act = next((p for p in st["profiles"] if p["uuid"] == st.get("active")), None)
    net = act and next((n for n in st["networks"] if n["ssid"] == act["ssid"]), None)
    return bool(net and net.get("hub"))

def unreachable_unless_hub(real):
    def through_the_network(*args, **kwargs):
        if not reaches_hub():
            raise OSError("Network is unreachable")
        return real(*args, **kwargs)
    return through_the_network

p = make_player(tvctl, TMP, "lobby-left", 18746)
check("the Pi sees its Wi-Fi", p.wifi.state()["can"] and p.wifi.state()["ssid"] == "Church-Staff"
      and p.wifi.state()["device"] == "wlan0", p.wifi.state())
link(tvctl, lambda path, body: (lambda s, b: (s, json.dumps(b).encode()))(*call(path, body)), p)
p._call_here = unreachable_unless_hub(p._call_here)
p._handshake = unreachable_unless_hub(p._handshake)

running = True
def main_loop():  # the check-in part of Player.run
    nxt = 0.0
    while running:
        if time.monotonic() >= nxt or p.sync_soon:
            p.sync_soon = False
            p.sync()
            nxt = time.monotonic() + 1
        time.sleep(0.05)
loop = threading.Thread(target=main_loop, daemon=True)
loop.start()

def tv(name="lobby-left"):
    return next(d for d in call("/api/state")[1]["displays"] if d["name"] == name)

def wifi():
    return tv()["status"].get("wifi") or {}

def ask(body, name="lobby-left"):
    return call(f"/api/displays/{name}/wifi", body)

def until(cond, secs=20):
    end = time.time() + secs
    while time.time() < end:
        v = cond()
        if v:
            return v
        time.sleep(0.1)
    return cond()

def finished(rid, secs=30):
    def done():
        j = wifi().get("job")
        return j if j and j.get("id") == rid and j.get("state") in ("done", "failed") else None
    return until(done, secs) or {}

def join(ssid, password=None, hidden=False):
    s, b = ask({"action": "connect", "ssid": ssid, "password": password, "hidden": hidden})
    if s != 200:
        return {"state": "refused", "message": b.get("error")}
    return finished(b["id"])

w = until(lambda: wifi().get("ssid") and wifi())
check("dashboard: what the Pi is on", w.get("can") and w.get("ssid") == "Church-Staff" and w.get("signal") == 72
      and w.get("active") == STAFF, w)
check("dashboard: its saved networks (Wi-Fi only)", [(x["ssid"], x["name"]) for x in w.get("saved", [])]
      == [("Church-Staff", "preconfigured")], w.get("saved"))

# ---- refusals
with hub.lock:  # TVs whose Pis are older, offline, or can't change Wi-Fi
    for name, seen, st in [("old-pi", time.time(), {"version": "3.2"}),
                           ("far-pi", time.time() - 100, {"wifi": {"can": True}}),
                           ("wired-pi", time.time(), {"wifi": {"can": False, "why": "NetworkManager is not running"}})]:
        hub.status[name] = {"seen": seen, "ip": "10.0.0.5", "status": st}
        hub.data["displays"].setdefault(name, {"label": name, "schedule": [], "override": None})
s, b = ask({"action": "scan"}, "old-pi")
check("older Pi: 409 that says to update", s == 409 and "older version" in b.get("error", ""), b)
s, b = ask({"action": "scan"}, "far-pi")
check("offline Pi: 409", s == 409 and "offline" in b.get("error", ""), b)
s, b = ask({"action": "scan"}, "wired-pi")
check("Pi that can't: 409 with its reason", s == 409 and b.get("error") == "NetworkManager is not running", b)
check("unknown TV: 404", ask({"action": "scan"}, "nope")[0] == 404)
check("unknown action: 400", ask({"action": "hack"})[0] == 400)
check("password too short: 400", ask({"action": "connect", "ssid": "Youth Room", "password": "short"})[0] == 400)
check("password with letters a keyboard can't type: 400",
      ask({"action": "connect", "ssid": "Youth Room", "password": "pässwörd123"})[0] == 400)
check("name too long: 400", ask({"action": "connect", "ssid": "x" * 33})[0] == 400)
check("no name: 400", ask({"action": "connect", "ssid": ""})[0] == 400)
check("forget without a saved network's id: 400", ask({"action": "forget", "uuid": "../etc"})[0] == 400)
check("none of those reached the Pi", "lobby-left" not in hub.wifi_requests)

# ---- looking for networks
s, b = ask({"action": "scan"})
check("scan: accepted", s == 200 and b.get("id"), b)
sent = tv()["wifi_sent"]
check("dashboard shows it's on its way", sent is None or sent == {"id": b["id"], "action": "scan"}, sent)
j = finished(b["id"])
check("scan: done", j.get("state") == "done" and j.get("message") == "Found 7 networks.", j)
found = (wifi().get("scan") or {}).get("networks") or []
check("networks: the one it's on first, then by signal; hidden ones left out",
      [n["ssid"] for n in found] == ["Church-Staff", "Church-Guest", "Youth Room", "Café;Wi\\Fi", "12345",
                                     "Neighbor Corp", "Old Router"], [n["ssid"] for n in found])
staff = found[0] if found else {}
check("two access points of one network: one row, the stronger signal",
      staff.get("signal") == 72 and staff.get("in_use") and staff.get("saved"), staff)
check("kinds of security", {n["ssid"]: n["kind"] for n in found} == {
    "Church-Staff": "wpa", "Church-Guest": "open", "Youth Room": "wpa", "Café;Wi\\Fi": "wpa", "12345": "sae",
    "Neighbor Corp": "enterprise", "Old Router": "wep"})
check("the hub dropped the request once the Pi had it",
      until(lambda: tv()["wifi_sent"] is None) and "lobby-left" not in hub.wifi_requests)
check("it scanned for real (a rescan)", any("--rescan" in c and c[c.index("--rescan") + 1] == "yes" for c in calls()))
nm_set(rescan_fails=True)
s, b = ask({"action": "scan"})
check("a refused rescan: still lists what it saw last", finished(b["id"]).get("state") == "done"
      and len(wifi()["scan"]["networks"]) == 7)
nm_set(rescan_fails=False)

# ---- a wrong password: back to the old network
j = join("Youth Room", "not-the-password")
check("wrong password: failed, says so, and went back",
      j.get("state") == "failed" and "the password was wrong" in j.get("message", "")
      and "went back to “Church-Staff”" in j.get("message", ""), j)
check("...back on its old network", nm()["active"] == STAFF)
check("...and the new profile is gone, file and all", [x["ssid"] for x in nm()["profiles"]] == ["Church-Staff"]
      and os.listdir(NM) == [], os.listdir(NM))

# ---- a network that can't reach the hub: back to the old one
n_calls = len(calls())
j = join("Church-Guest")
check("no hub from there: failed, and went back", j.get("state") == "failed"
      and "couldn't reach the hub" in j.get("message", "") and "went back to “Church-Staff”" in j.get("message", ""), j)
check("...it did join the guest network first", [c[-1] == STAFF for c in calls()[n_calls:]
                                                 if c[:4] == ["--wait", "45", "connection", "up"]] == [False, True])
check("...back on its old network, nothing left behind", nm()["active"] == STAFF and not profile("Church-Guest")
      and os.listdir(NM) == [])

# ---- the right password (spaces at both ends, symbols, a backslash)
j = join("Youth Room", PW["youth"])
check("right password: done", j.get("state") == "done" and j.get("message") == "Now on “Youth Room”.", j)
youth = (profile("Youth Room") or [{}])[0]
check("...on it", nm()["active"] == youth.get("uuid"))
check("...NetworkManager read the password back exactly", youth.get("psk") == PW["youth"])
check("...WPA2/WPA3 network: WPA2 password settings", youth.get("key_mgmt") == "wpa-psk")
check("...joins by itself from now on, ahead of the others",
      youth.get("autoconnect") and youth.get("priority") == 1 and profile("Church-Staff")[0]["priority"] == 0, youth)
files = os.listdir(NM)
text = open(os.path.join(NM, files[0]), encoding="utf-8").read() if files else ""
check("...its profile file says autoconnect=false until the check passed", "autoconnect=false" in text)
if os.name == "posix":
    check("...profile file readable by root only", os.stat(os.path.join(NM, files[0])).st_mode & 0o777 == 0o600)
check("dashboard: on Youth Room now", until(lambda: wifi().get("ssid") == "Youth Room"))
check("dashboard: two saved networks", sorted(x["ssid"] for x in wifi().get("saved", [])) == ["Church-Staff", "Youth Room"])

# ---- a saved network: no password needed, no new profile
j = join("Church-Staff")
check("saved network: done", j.get("state") == "done" and nm()["active"] == STAFF, j)
check("...used its saved profile", len(nm()["profiles"]) == 2)
check("...and it's first choice now", profile("Church-Staff")[0]["priority"] == 2)

# ---- odd names
j = join("Café;Wi\\Fi", PW["cafe"])
cafe = (profile("Café;Wi\\Fi") or [{}])[0]
check("semicolon, backslash and é in the name: done", j.get("state") == "done" and nm()["active"] == cafe.get("uuid"), j)
check("...written as bytes", "ssid=67;97;102;195;169;59;87;105;92;70;105;" in
      open(cafe.get("file") or os.devnull, encoding="utf-8").read())
check("...password read back exactly", cafe.get("psk") == PW["cafe"])
j = join("12345", PW["digits"])
digits = (profile("12345") or [{}])[0]
check("all-digit name, WPA3 only: done, with WPA3 settings", j.get("state") == "done" and digits.get("key_mgmt") == "sae", j)

# ---- ones it can't set up
before = len(nm()["profiles"])
j = join("Neighbor Corp", "whatever-pass")
check("WPA-Enterprise: failed, says why", j.get("state") == "failed" and "username" in j.get("message", ""), j)
j = join("Old Router", "whatever-pass")
check("WEP: failed, says why", j.get("state") == "failed" and "WEP" in j.get("message", ""), j)
j = join("Youth Room")
check("needs a password but none given: Youth Room is saved, so that's fine", j.get("state") == "done", j)
nm_set(profiles=[x for x in nm()["profiles"] if x["ssid"] != "12345"])
j = join("12345")
check("needs a password, none given, none saved: failed", j.get("state") == "failed"
      and "needs a password" in j.get("message", ""), j)
check("...none of those left a profile behind", len(nm()["profiles"]) == before - 1)

# ---- a hidden network
j = join("Secret Room", PW["secret"])
check("hidden network, not marked hidden: can't see it", j.get("state") == "failed" and "Can't see" in j.get("message", ""), j)
j = join("Secret Room", PW["secret"], hidden=True)
secret = (profile("Secret Room") or [{}])[0]
check("hidden network: done", j.get("state") == "done" and nm()["active"] == secret.get("uuid"), j)
check("...marked hidden in its profile", secret.get("hidden"))

# ---- forgetting
s, b = ask({"action": "forget", "uuid": secret.get("uuid")})
j = finished(b.get("id"))
check("forget the one it's on: refused", j.get("state") == "failed" and "right now" in j.get("message", ""), j)
youth_file = youth.get("file")
s, b = ask({"action": "forget", "uuid": youth.get("uuid")})
j = finished(b.get("id"))
check("forget another: done", j.get("state") == "done" and j.get("message") == "Forgot “Youth Room”.", j)
check("...profile and file gone", not profile("Youth Room") and not os.path.exists(youth_file))
check("dashboard: no longer saved", until(lambda: "Youth Room" not in [x["ssid"] for x in wifi().get("saved", [])]))

# ---- the same request again (as if the Pi's answer got lost): done once only
last = wifi()["job"]
n_calls = len(calls())
with hub.lock:
    hub.wifi_requests["lobby-left"] = {"id": last["id"], "action": "forget", "uuid": youth.get("uuid"), "at": time.time()}
check("a request the Pi already has: the hub stops sending it", until(lambda: "lobby-left" not in hub.wifi_requests, 10))
real_call = p._call
again = {"id": last["id"], "action": "forget", "uuid": cafe.get("uuid")}
p._call = lambda op, retry=True: (lambda r: json.dumps({**json.loads(r), "wifi": again}).encode()
                                  if op.get("op") == "sync" else r)(real_call(op, retry))
time.sleep(2.5)  # a few check-ins, each bringing it again
p._call = real_call
check("...and a Pi that gets it again ignores it", wifi()["job"] == last and profile("Café;Wi\\Fi")
      and not any("delete" in c for c in calls()[n_calls:]), wifi()["job"])

# ---- busy: one change at a time
nm_set(up_delay=2)
s, b = ask({"action": "connect", "ssid": "Church-Staff"})
until(lambda: (wifi().get("job") or {}).get("state") in ("switching", "checking", "working")
      and wifi()["job"]["id"] == b["id"], 10)
s2, b2 = ask({"action": "scan"})
check("while it switches: another request is refused", s2 == 409 and "busy" in b2.get("error", ""), b2)
check("...and the switch carries on", finished(b["id"]).get("state") == "done" and nm()["active"] == STAFF)
nm_set(up_delay=0)

# ---- passwords: not kept, not logged, never on a command line
check("the hub keeps no Wi-Fi request once the Pi has it", hub.wifi_requests == {})
def files_with(secret, folder):
    found = []
    for root, _, names in os.walk(folder):
        for name in names:
            try:
                with open(os.path.join(root, name), "rb") as f:
                    if secret.encode() in f.read():
                        found.append(name)
            except OSError:
                pass
    return found
for key in ("youth", "cafe", "secret"):
    check(f"password ({key}): not in the hub's files", not files_with(PW[key], os.path.join(TMP, "hub")))
    check(f"password ({key}): not in the Pi's files", not files_with(PW[key], os.path.join(TMP, "lobby-left")))
    check(f"password ({key}): never on an nmcli command line", not any(PW[key] in " ".join(c) for c in calls()))
    check(f"password ({key}): not in the logs", not any(PW[key] in line for line in logged))
check("...and not in the dashboard's state", PW["youth"] not in json.dumps(call("/api/state")[1]))

# ---- a switch cut short by a restart: undone when tvctl starts again
running = False
loop.join(5)
uid = p.wifi._add("Youth Room", PW["youth"], False, "wpa", "wlan0")
tvctl.WiFi({"TV_NMCLI": FAKE_NMCLI, "TV_NM_DIR": NM}, "x")._run("--wait", "45", "connection", "up", "uuid", uid)
record = os.path.join(TMP, "lobby-left", "wifi-switch.json")
with open(record, "w") as f:
    json.dump({"new": uid, "target": uid, "old": STAFF, "ssid": "Youth Room", "old_ssid": "Church-Staff"}, f)
p2 = make_player(tvctl, TMP, "lobby-left", 18746)  # tvctl starting again, same folder
p2._wifi_recover()
check("cut short: back on the old network", nm()["active"] == STAFF)
check("...the half-made profile is gone", not profile("Youth Room") and not os.path.exists(record))
check("...and the dashboard will hear about it", "cut short" in (p2.wifi_job or {}).get("message", "")
      and "went back to “Church-Staff”" in p2.wifi_job["message"], p2.wifi_job)
p2._wifi_recover()
check("nothing to undo: nothing done", (p2.wifi_job or {}).get("message", "").count("cut short") == 1)

# ---- NetworkManager not running
nm_set(down=True)
st = p2.wifi.state(fresh=True)
check("NetworkManager not running: can't, and says why", not st["can"] and "not running" in st["why"], st)

print()
print("FAILED:" if fails else "ALL PASSED", *fails, sep="\n  " if fails else "")
sys.exit(1 if fails else 0)
