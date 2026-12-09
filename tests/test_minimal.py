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

# The address the hub linked from may not reach it (two networks, a router between), or the hub moved.
check("the hub sends its addresses when linking", isinstance(pi.link.get("urls"), list), pi.link)
call("/api/state", headers={"Host": "lobby-hub.test:8080"})
call("/api/state", headers={"Host": "localhost:18796"})  # no use to a Pi: ignored
pi.sync()
check("the Pi learns the address people open the dashboard at",
      pi.link["urls"][:1] == ["http://lobby-hub.test:18796"], pi.link.get("urls"))
real, dead = pi.link["url"], "http://127.0.0.1:1"
pi.link["url"] = dead
pi.link["urls"] = [dead, "http://127.0.0.1:18799", real]  # nothing there; the Pi's own link server; the hub
pi.sync()
check("when the hub stops answering, the Pi finds it at another of its addresses",
      pi.hub_error == "" and pi.link["url"] == real, (pi.hub_error, pi.link["url"]))
check("and remembers that address", tvctl._read_json(pi.link_path, {}).get("url") == real)
pi.link["url"] = dead
check("set-hub: refused where no hub answers", pi.set_hub("127.0.0.1:1") == 1)
check("set-hub: refused for something that isn't a hub", pi.set_hub("127.0.0.1:18799") == 1)
check("set-hub: refused for an address that isn't one", pi.set_hub("ftp://127.0.0.1") == 1)
saved, other = dict(pi.link), tvctl.Identity(os.path.join(TMP, "other-hub.key"))
pi.link.update(hub=other.id, pub=tvctl._b64(other.pub))
check("set-hub: refused for a hub other than this Pi's", pi.set_hub("127.0.0.1:18796") == 1)
pi.link.clear(); pi.link.update(saved)
check("set-hub: moves to the hub's address after checking it",
      pi.set_hub("127.0.0.1:18796") == 0 and tvctl._read_json(pi.link_path, {}).get("url") == real)
pi.sync()
check("and the Pi checks in there", pi.hub_error == "", pi.hub_error)
check("set-hub: a whole URL is kept as given, without a / at the end",
      pi.set_hub("http://127.0.0.1:18796/") == 0 and pi.link["url"] == "http://127.0.0.1:18796", pi.link["url"])
pi.link["url"] = "http://127.0.0.1:18796/"  # typed into link.json by hand
pi.channel = None
pi.sync()
check("a / at the end of the hub's address doesn't matter", pi.hub_error == "", pi.hub_error)
pi.link["url"] = real
call("/api/state", headers={"Host": "tv.example.test", "X-Forwarded-Proto": "https"})  # through a proxy like Cloudflare
pi.sync()
check("through an HTTPS proxy, the Pi learns the https:// address",
      pi.link["urls"][:1] == ["https://tv.example.test"], pi.link.get("urls"))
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
