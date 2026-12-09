"""Discovery, linking with a code, the encrypted hub-Pi link, and attacks on it.

Also saves what the simulated TV showed (waiting screen, code, wrong code, linked, paused)
as PNGs in the test folder.
"""
import io, json, os, shutil, socket, sys, threading, time, urllib.request, urllib.error, http.cookiejar
from datetime import datetime, timedelta

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from lobbytest import workdir, simulated_pi, make_player, link

TMP = workdir("linking")
sim = simulated_pi(TMP)
fb, cec_state, marker = sim.fb, sim.cec_state, sim.reboots
HUB_PORT, DISC_PORT = 18780, 18781
os.environ.update(TV_PASSWORD="hymn sheet 42", TV_DISCOVERY_PORT=str(DISC_PORT),
                  TV_BEACON_TO="127.0.0.1:18782,127.0.0.1:18792", TV_HUB_NAME="church-hub")
import tvctl
from PIL import Image, ImageChops

fails = []
def check(label, cond, extra=""):
    print(("PASS " if cond else "FAIL ") + label + (f"  [{extra}]" if extra and not cond else ""))
    if not cond: fails.append(label)

def wait_for(cond, seconds):
    end = time.time() + seconds
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.2)
    return cond()

def fb_png(name):
    raw = open(fb, "rb").read()
    lo, hi = Image.frombytes("LA", (1920, 1080), raw).split()
    r = hi.point(lambda v: v & 0xF8)
    g = ImageChops.add(hi.point(lambda v: (v & 7) << 5), lo.point(lambda v: (v >> 3) & 0x1C))
    b = lo.point(lambda v: (v & 0x1F) << 3)
    Image.merge("RGB", (r, g, b)).resize((960, 540)).save(os.path.join(TMP, name))

def cec_log():
    try:
        return json.load(open(cec_state))["log"]
    except OSError:
        return []

threading.Thread(target=tvctl.run_hub, args=(HUB_PORT, os.path.join(TMP, "hub")), daemon=True).start()
time.sleep(0.8)
hub = tvctl.HubHandler.hub
B = f"http://127.0.0.1:{HUB_PORT}"
opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))

def call(path, body=None, raw=None, headers=None, use=None, base=B):
    h = dict(headers or {})
    data = raw
    if body is not None:
        data = json.dumps(body).encode(); h.update({"Content-Type": "application/json", "X-TV": "1"})
    req = urllib.request.Request(base + path, data=data, headers=h, method="POST" if data is not None else "GET")
    try:
        with (use or opener).open(req, timeout=60) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()

j = lambda resp: json.loads(resp[1])
plain = urllib.request.build_opener()
call("/login", raw=b"password=hymn+sheet+42", headers={"Content-Type": "application/x-www-form-urlencoded"})
state = lambda: j(call("/api/state"))
nearby_ids = lambda: [n["id"] for n in state()["nearby"]]

# ---------------------------------------------------------------- discovery
A = make_player(tvctl, TMP, "lobby-left", 18783, 18782, f"127.0.0.1:{DISC_PORT}")
Bp = make_player(tvctl, TMP, "cafe-tv", 18793, 18792, f"127.0.0.1:{DISC_PORT}")
check("each Pi has its own identity", A.identity.id != Bp.identity.id and len(A.identity.id) == 16)
A.start_background(); Bp.start_background()
check("both Pis show up under Nearby within a few seconds",
      wait_for(lambda: {A.identity.id, Bp.identity.id} <= set(nearby_ids()), 8), nearby_ids())
n = next(x for x in state()["nearby"] if x["id"] == A.identity.id)
check("nearby entry: hostname, IP, version and system details",
      n["name"] == "lobby-left" and n["ip"] == "127.0.0.1" and n["version"] == tvctl.VERSION
      and n["info"].get("model") and n["info"].get("os") and n["info"].get("hostname"), n)
check("dashboard state names the hub", state()["hub"]["name"] == "church-hub")
hub.saw_pi({"lobbytv": "pi", "id": "x" * 16, "name": "evil<script>", "port": 1}, "10.0.0.9")
hub.saw_pi({"lobbytv": "pi", "id": "ab" * 8, "name": "ok", "port": 99999}, "10.0.0.9")
check("malformed announcements are ignored", "x" * 16 not in nearby_ids() and "ab" * 8 not in nearby_ids())
A.waiting_step()
fb_png("1-waiting.png")
check("waiting screen drawn on the TV", open(fb, "rb").read() != bytes(3840 * 1080))

# ---------------------------------------------------------------- linking
s, body = call(f"/api/nearby/{A.identity.id}/start", {})
check("Link click: Pi shows a code", s == 200 and A.pairing and len(A.pairing["code"]) == 6, (s, body))
A.waiting_step()
fb_png("2-code.png")
check("the Pi woke the TV to show the code", any("--image-view-on" in l for l in cec_log()), cec_log()[-3:])
code = A.pairing["code"]
wrong = f"{(int(code) + 1) % 10**6:06d}"
s, body = call(f"/api/nearby/{A.identity.id}/link", {"code": wrong})
check("wrong code refused, 2 tries left", s == 403 and j((s, body)).get("tries") == 2, (s, body))
A.waiting_step()
fb_png("3-wrong.png")
check("too-short code refused before asking the Pi", call(f"/api/nearby/{A.identity.id}/link", {"code": "12"})[0] == 400)
s, body = call(f"/api/nearby/{A.identity.id}/link", {"code": code[:3] + " " + code[3:]})
check("right code (spaces are fine) links the Pi", s == 200 and j((s, body))["name"] == "lobby-left", (s, body))
fb_png("4-linked.png")
check("the Pi remembers its hub", A.link and A.link["hub"] == hub.identity.id and A.link["url"] == B
      and A.link["name"] == "church-hub" and A.link["confirmed"] is False, A.link)
check("the hub remembers the Pi", hub.data["pairings"][A.identity.id]["display"] == "lobby-left")
check("a linked Pi leaves the Nearby list", A.identity.id not in nearby_ids())
check("a linked Pi stops announcing", wait_for(lambda: hub.nearby.get(A.identity.id) is None
                                                 or time.time() - hub.nearby[A.identity.id]["seen"] > 4, 5))
s, body = call("/pair/start", {}, base="http://127.0.0.1:18783", use=plain)
check("a linked Pi refuses new Link requests", s == 409 and b"unlink" in body, (s, body))
A.hold_until = 0

A.sync()
check("first check-in over the encrypted link works", A.hub_error == "", A.hub_error)
check("link confirmed after the first handshake", A.link["confirmed"] and json.load(open(A.link_path))["confirmed"])
d = next(x for x in state()["displays"] if x["name"] == "lobby-left")
check("TV on the dashboard: linked, online, with system details",
      d["linked"] and d["online"] and d["status"]["system"].get("model"), d)

# ---------------------------------------------------------------- nothing readable on the wire
sid = j(call("/api/sets", {"name": "Sunday secret set"}))["id"]
def jpeg(color):
    b = io.BytesIO(); Image.new("RGB", (1920, 1080), color).save(b, "JPEG", quality=92); return b.getvalue()
def thumb(color):
    b = io.BytesIO(); Image.new("RGB", (400, 225), color).save(b, "JPEG"); return b.getvalue()
boundary = "----lobbytest"
def multipart(fields):
    out = b""
    for name, (value, fname) in fields.items():
        out += f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"'.encode()
        if fname: out += f'; filename="{fname}"\r\nContent-Type: image/jpeg'.encode()
        out += b"\r\n\r\n" + value + b"\r\n"
    return out + f"--{boundary}--\r\n".encode()
pic = jpeg((200, 30, 30))
s, body = call(f"/api/sets/{sid}/pictures", raw=multipart({"name": (b"Secret welcome", None), "thumb": (thumb((200, 30, 30)), "t.jpg"),
                                                          "image": (pic, "i.jpg")}),
               headers={"Content-Type": f"multipart/form-data; boundary={boundary}", "X-TV": "1"})
pid = j((s, body))["id"]
now = datetime.now()
blk = {"days": list(range(7)), "start": (now - timedelta(hours=1)).strftime("%H:%M"),
       "end": (now + timedelta(hours=1)).strftime("%H:%M"), "sets": [sid]}
call("/api/displays/lobby-left", {"label": "Lobby left", "schedule": [blk]})

captured = bytearray()
def proxy(listen_port, target_port):
    srv = socket.socket(); srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("127.0.0.1", listen_port)); srv.listen()
    def pipe(a, b):
        try:
            while True:
                data = a.recv(65536)
                if not data: break
                captured.extend(data); b.sendall(data)
        except OSError: pass
        finally:
            for s_ in (a, b):
                try: s_.close()
                except OSError: pass
    while True:
        c, _ = srv.accept()
        u = socket.create_connection(("127.0.0.1", target_port))
        threading.Thread(target=pipe, args=(c, u), daemon=True).start()
        threading.Thread(target=pipe, args=(u, c), daemon=True).start()
threading.Thread(target=proxy, args=(18784, HUB_PORT), daemon=True).start()
time.sleep(0.3)
A.link["url"], A.channel = "http://127.0.0.1:18784", None
A.sync()
got = os.path.join(A.images, pid + ".jpg")
check("picture arrives through the encrypted link, byte for byte", os.path.exists(got) and open(got, "rb").read() == pic)
wire = bytes(captured)
check("the proxy saw the traffic", len(wire) > len(pic), len(wire))
check("set name not readable on the wire", b"Sunday secret set" not in wire)
check("picture name and schedule not readable on the wire", b"Secret welcome" not in wire and b"schedule" not in wire
      and blk["start"].encode() not in wire)
check("the JPEG isn't readable on the wire", b"\xff\xd8\xff" not in wire and pic[200:264] not in wire)
check("the Pi's status isn't readable on the wire", b"wanted" not in wire and b"system" not in wire)
A.link["url"], A.channel = B, None
A.sync()

# ---------------------------------------------------------------- tampering
A.sync()
ch = A.channel
used = ch.n
def raw_call(n, payload, sid_=None, flip=False):
    sealed = bytearray(n.to_bytes(8, "big") + ch.seal(n, payload))
    if flip: sealed[-5] ^= 1
    return call("/api/player/call", raw=bytes(sealed), use=plain,
                headers={"X-Session": sid_ or ch.sid, "Content-Type": "application/octet-stream"})
check("a replayed message number is refused", raw_call(used, b'{"op":"ping"}')[0] == 401)
check("a changed message is refused", raw_call(used + 1, b'{"op":"ping"}', flip=True)[0] == 400)
check("an unknown session is refused", raw_call(used + 1, b'{"op":"ping"}', sid_="ff" * 16)[0] == 401)
A.sync()
check("the real Pi carries on after those", A.hub_error == "", A.hub_error)

# someone claiming to be this Pi, without its key
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305
fake_e = X25519PrivateKey.generate(); fe = tvctl._raw(fake_e.public_key())
s, body = call("/api/player/hello", raw=json.dumps({"id": A.identity.id, "e": tvctl._b64(fe)}).encode(),
               headers={"Content-Type": "application/json"}, use=plain)
r = j((s, body))
he = tvctl._unb64(r["e"])
keys = tvctl._session_keys(fake_e.exchange(X25519PublicKey.from_public_bytes(he)), fe, he)
forged = Ed25519PrivateKey.generate().sign(b"lobbytv pi v1" + fe + he + hub.identity.id.encode())
box = ChaCha20Poly1305(keys[0]).encrypt(tvctl._nonce(2), json.dumps({"sig": tvctl._b64(forged)}).encode(), None)
s, _ = call("/api/player/verify", raw=json.dumps({"sid": r["sid"], "box": tvctl._b64(box)}).encode(),
            headers={"Content-Type": "application/json"}, use=plain)
check("an impostor Pi (no private key) is refused", s == 403, s)
fake_ch = tvctl.Channel(keys, r["sid"], pi_side=True)
s, _ = call("/api/player/call", raw=(1).to_bytes(8, "big") + fake_ch.seal(1, b'{"op":"sync"}'), use=plain,
            headers={"X-Session": r["sid"], "Content-Type": "application/octet-stream"})
check("...and can't use the half-open session", s == 401, s)

# a hub that knows the Pi's public key but not the real hub's private key
imp_dir = os.path.join(TMP, "impostor"); os.makedirs(imp_dir)
for f in ("hub.json", "secret"):
    shutil.copy(os.path.join(TMP, "hub", f), imp_dir)
class Impostor(tvctl.HubHandler):
    hub = tvctl.Hub(imp_dir, "x", 18785)
imp = tvctl._HubServer(("127.0.0.1", 18785), Impostor)
threading.Thread(target=imp.serve_forever, daemon=True).start()
before = json.dumps(A.config, sort_keys=True)
A.link["url"], A.channel = "http://127.0.0.1:18785", None
A.sync()
check("the Pi refuses a fake hub that can't prove who it is", "couldn't prove" in (A.hub_error or ""), A.hub_error)
check("...and takes nothing from it", json.dumps(A.config, sort_keys=True) == before)
A.link["url"], A.channel = B, None
A.sync()
check("back on the real hub", A.hub_error == "", A.hub_error)

# ---------------------------------------------------------------- sessions
hub.sessions.clear()
old = A.channel.sid
A.sync()
check("hub restarted (sessions gone): the Pi makes a new session by itself", A.hub_error == "" and A.channel.sid != old)
A.channel_born -= tvctl.ROTATE_SECONDS + 1
old = A.channel.sid
A.sync()
check("fresh session keys every 30 minutes", A.channel.sid != old and A.hub_error == "")
check("the hub keeps at most a couple of sessions per Pi",
      sum(1 for v in hub.sessions.values() if v["pi"] == A.identity.id) <= 3)

# ---------------------------------------------------------------- the hub moves
# None of the other addresses the hub gave work either (test_minimal.py covers trying them).
A.link["url"], A.link["urls"], A.channel = "http://127.0.0.1:1", [], None
A.sync()
check("hub unreachable: clear error", "can't reach" in (A.hub_error or ""), A.hub_error)
s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
s.sendto(json.dumps({"lobbytv": "hub", "id": "f" * 16, "port": 9}).encode(), ("127.0.0.1", 18782))
time.sleep(0.5)
check("a beacon from some other hub is ignored", A.link["url"] == "http://127.0.0.1:1")
check("the hub's beacon brings the Pi to its new address",
      wait_for(lambda: A.link["url"] == B, 13), A.link["url"])
A.sync()
check("...and it works there", A.hub_error == "" and json.load(open(A.link_path))["url"] == B, A.hub_error)

# ---------------------------------------------------------------- Restart Pi goes through the encrypted link
check("Restart Pi accepted", call("/api/displays/lobby-left/restart", {})[0] == 200)
A.sync()
check("the Pi got the restart command (sealed)", os.path.exists(marker) and open(marker).read().count("reboot") == 1)
A.sync()
check("...once", open(marker).read().count("reboot") == 1)

# ---------------------------------------------------------------- two Pis with the same hostname
D = make_player(tvctl, TMP, "lobby-left", 18803, 18804, folder="second-lobby-left")
check("a second Pi called lobby-left gets its own TV", link(tvctl, call, D) == "lobby-left-2")

# ---------------------------------------------------------------- the link didn't stick on the hub
check("cafe-tv links", link(tvctl, call, Bp, background=False) == "cafe-tv")
with hub.lock:
    del hub.data["pairings"][Bp.identity.id]; hub.save()
Bp.sync()
check("unconfirmed link the hub didn't keep: Pi goes back to waiting", Bp.link is None and not os.path.exists(Bp.link_path))
check("...and announces itself again", wait_for(lambda: Bp.identity.id in nearby_ids(), 6))
link(tvctl, call, Bp, background=False)
Bp.sync()
with hub.lock:
    del hub.data["pairings"][Bp.identity.id]; hub.save()
Bp.sync()
check("confirmed link the hub forgot: Pi keeps it and says what to do",
      Bp.link and "doesn't know this Pi" in (Bp.hub_error or ""), Bp.hub_error)
Bp.forget_link()

# ---------------------------------------------------------------- removing a TV unlinks its Pi
check("Remove this TV", call("/api/displays/lobby-left/forget", {})[0] == 200)
check("the removed Pi's key is kept to tell it", A.identity.id in hub.data["revoked"])
A.sync()
check("the Pi is told (over the encrypted link) and forgets the hub", A.link is None and not os.path.exists(A.link_path))
check("...and drops that hub's pictures and schedule", os.listdir(A.images) == [] and A.config["sets"] == {})
check("...and turns the TV off", any("--standby" in l for l in cec_log()[-3:]))
check("...and waits to be linked again", wait_for(lambda: A.identity.id in nearby_ids(), 6))
check("a removed Pi can be linked again", link(tvctl, call, A, background=False) == "lobby-left"
      and A.identity.id not in hub.data["revoked"])
A.sync()

# ---------------------------------------------------------------- `tvctl unlink` on the Pi keeps the TV's schedule
call("/api/displays/lobby-left", {"schedule": [blk]})
A.unlink()
dd = hub.data["displays"]["lobby-left"]
check("tvctl unlink: the hub forgets the Pi but keeps the TV", A.identity.id not in hub.data["pairings"]
      and "pi" not in dd and dd["schedule"])
check("relinking the same Pi gets its old TV and schedule back",
      link(tvctl, call, A, background=False) == "lobby-left" and hub.data["displays"]["lobby-left"]["schedule"])

# ---------------------------------------------------------------- guessing codes
E = make_player(tvctl, TMP, "side-tv", 18813, 18814)
E.start_background()
hub.saw_pi(E.pair_info(), "127.0.0.1")
results = []
for rnd in range(4):
    if rnd: time.sleep(2.1)
    s, body = call(f"/api/nearby/{E.identity.id}/start", {})
    results.append(("start", s))
    for _ in range(3 if rnd < 3 else 1):
        guess = f"{(int(E.pairing['code']) + 7) % 10**6:06d}"
        s, body = call(f"/api/nearby/{E.identity.id}/link", {"code": guess})
        results.append((s, j((s, body)).get("tries")))
check("3 wrong codes use up a code", results[1:4] == [(403, 2), (403, 1), (403, 0)], results)
check("10 wrong codes in a row pause linking", results[-1][0] == 429, results)
time.sleep(2.1)
s, body = call(f"/api/nearby/{E.identity.id}/start", {})
check("while paused, Link is refused with a reason", s == 429 and b"wrong codes" in body, (s, body))
E.waiting_step()
fb_png("5-paused.png")
E.locked_until = 0
s, _ = call(f"/api/nearby/{E.identity.id}/start", {})
s2, body2 = call(f"/api/nearby/{E.identity.id}/start", {})
check("two Link clicks within 2 seconds: the second waits", s == 200 and s2 == 429, (s, s2, body2))
E.pairing["expires"] = 0
s, body = call(f"/api/nearby/{E.identity.id}/link", {"code": "000000"})
check("an expired code is refused", s == 410, (s, body))
time.sleep(2.1)
check("after the pause, linking works", link(tvctl, call, E, background=False) == "side-tv")

# ---------------------------------------------------------------- Add by IP address (no broadcast)
C = make_player(tvctl, TMP, "hall-tv", tvctl.PAIR_PORT, 18824)  # announces to nowhere
C.start_background()
time.sleep(0.3)
check("Add by IP: bad address refused", call("/api/nearby/add", {"ip": "lobby"})[0] == 400)
s, body = call("/api/nearby/add", {"ip": "127.0.0.1"})
check("Add by IP finds the Pi", s == 200 and j((s, body))["id"] == C.identity.id and C.identity.id in nearby_ids(), (s, body))
hub.nearby[C.identity.id]["seen"] -= 60
check("a Pi added by IP stays listed although it never announces", C.identity.id in nearby_ids())
link(tvctl, call, C, background=False)
s, body = call("/api/nearby/add", {"ip": "127.0.0.1"})
check("Add by IP for a Pi already linked here says so", s == 409 and b"already linked to this hub" in body, (s, body))

# ---------------------------------------------------------------- a TV from version 2 (no Pi linked yet)
with hub.lock:
    hub.data["displays"]["legacy-tv"] = {"label": "Fellowship hall", "schedule": [blk], "override": None}
    hub.save()
s_leg = next(x for x in state()["displays"] if x["name"] == "legacy-tv")
check("a version-2 TV shows as not linked", not s_leg["linked"] and not s_leg["online"])
L = make_player(tvctl, TMP, "legacy-tv", 18833, 18834)
check("a Pi with that hostname takes it over when linked", link(tvctl, call, L) == "legacy-tv")
L.sync()
lt = next(x for x in state()["displays"] if x["name"] == "legacy-tv")
check("...keeping its name and schedule", lt["label"] == "Fellowship hall" and lt["schedule"] and lt["linked"] and lt["online"])
check("the dashboard gets display times with their UTC offset", lt["seen"][-6] in "+-" and lt["seen"][-3] == ":", lt["seen"])

# ---------------------------------------------------------------- keys at rest
hub_key = os.path.join(TMP, "hub", "identity.key")
check("hub and Pi each keep a 32-byte private key", os.path.getsize(hub_key) == 32
      and os.path.getsize(os.path.join(A.cache, "identity.key")) == 32)
saved = open(os.path.join(TMP, "hub", "hub.json"), encoding="utf-8").read()
check("hub.json holds only public keys", open(hub_key, "rb").read().hex() not in saved
      and tvctl._b64(open(hub_key, "rb").read()) not in saved)
check("the Pi's link file holds no secrets", "key" not in json.load(open(A.link_path)))
check("old 2.x player API is gone", call("/api/player/sync", raw=b"{}", use=plain,
                                         headers={"Content-Type": "application/json"})[0] == 404)

print(f"\nscreens saved in {TMP}")
print("\nALL PASSED" if not fails else f"\n{len(fails)} FAILED: {fails}")
os._exit(1 if fails else 0)
