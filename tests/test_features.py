"""The dashboard's features end to end: picture sets, uploads, schedules, event dates, Turn on/off now,
what the simulated Pi shows, logins, and the hub keeping its data. Uses a linked simulated Pi."""
import io, json, os, shutil, sys, threading, time, urllib.request, urllib.error, http.cookiejar
from datetime import datetime, timedelta

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from lobbytest import workdir, simulated_pi, make_player, link

TMP = workdir("features")
sim = simulated_pi(TMP, fill=0xAA)  # a fake 16-bit framebuffer, fake cec-ctl
fb, cec_state = sim.fb, sim.cec_state
os.environ.update(TV_HUB_DATA=os.path.join(TMP, "hub"), TV_PASSWORD="hymn sheet 42", TV_DISCOVERY_PORT="18767",
                  TV_BEACON_TO="127.0.0.1:9")
import tvctl
from PIL import Image

fails = []
def check(label, cond, extra=""):
    print(("PASS " if cond else "FAIL ") + label + (f"  [{extra}]" if extra and not cond else ""))
    if not cond: fails.append(label)

# ---- schedule logic
sch = [{"days": [6], "start": "08:00", "end": "13:00", "sets": ["a"]},
       {"days": [2], "start": "18:00", "end": "00:00", "sets": ["b"]},          # Wed 6pm to midnight
       {"days": [4], "start": "22:00", "end": "02:00", "sets": ["c"]}]          # Fri 10pm past midnight
sun = datetime(2026, 12, 6, 9, 30)  # a Sunday
check("Sunday 9:30 is in the Sunday block", [b["sets"] for b in tvctl.active_blocks(sch, sun)] == [["a"]])
check("Sunday 9:30 next change is 13:00", tvctl.next_change(sch, sun) == datetime(2026, 12, 6, 13, 0))
check("Sunday 13:00 exactly is off", tvctl.active_blocks(sch, datetime(2026, 12, 6, 13, 0)) == [])
check("Wed 23:59 on, to midnight", tvctl.active_blocks(sch, datetime(2026, 12, 9, 23, 59)) != [] and
      tvctl.next_change(sch, datetime(2026, 12, 9, 23, 59)) == datetime(2026, 12, 10, 0, 0))
check("Sat 01:00 still in Friday's overnight block", tvctl.active_blocks(sch, datetime(2026, 12, 12, 1, 0)) != [])
check("Sat 02:00 off", tvctl.active_blocks(sch, datetime(2026, 12, 12, 2, 0)) == [])
check("Mon noon: next change is Wed 18:00", tvctl.next_change(sch, datetime(2026, 12, 7, 12, 0)) == datetime(2026, 12, 9, 18, 0))
check("whole-day block 00:00-00:00", tvctl.active_blocks([{"days": [0], "start": "00:00", "end": "00:00", "sets": []}], datetime(2026, 12, 7, 23, 59)) != [])
check("empty schedule never changes", tvctl.next_change([], sun) is None)

# ---- hub
hub_thread = threading.Thread(target=tvctl.run_hub, args=(18766,), daemon=True)
hub_thread.start()
time.sleep(0.8)
B = "http://127.0.0.1:18766"
jar = http.cookiejar.CookieJar()
opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))

def call(path, body=None, raw=None, ctype=None, headers=None, use=opener):
    h = {"X-TV": "1"} if (body is not None or raw is not None) else {}
    h.update(headers or {})
    data = raw
    if body is not None:
        data = json.dumps(body).encode(); h["Content-Type"] = "application/json"
    if ctype: h["Content-Type"] = ctype
    req = urllib.request.Request(B + path, data=data, headers=h, method="POST" if data is not None else "GET")
    try:
        with use.open(req, timeout=30) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()

def j(resp):
    return json.loads(resp[1])

s, page = call("/")
check("not logged in: login page", s == 200 and b'name="password"' in page)
check("not logged in: API refused", call("/api/state")[0] == 401)
s, _ = call("/login", raw=b"password=wrong", ctype="application/x-www-form-urlencoded")
check("wrong password refused", s == 401)
s, page = call("/login", raw=urllib.parse.urlencode({"password": "hymn sheet 42"}).encode(),
               ctype="application/x-www-form-urlencoded")
check("right password logs in and shows dashboard", s == 200 and b"Lobby TVs" in page and b"renderTVs" in page)
check("state works after login", call("/api/state")[0] == 200)
check("POST without X-TV refused", call("/api/sets", raw=b'{"name":"x"}', ctype="application/json", headers={"X-TV": "0"})[0] == 403)

sid_sun = j(call("/api/sets", {"name": "Sunday announcements"}))["id"]
sid_youth = j(call("/api/sets", {"name": "Youth night"}))["id"]

def jpeg(color, size=(1920, 1080)):
    b = io.BytesIO(); Image.new("RGB", size, color).save(b, "JPEG", quality=92); return b.getvalue()

def multipart(fields):
    boundary = "----tvtestBoundary7MA4YWxk"
    out = b""
    for name, (value, fname) in fields.items():
        out += f"--{boundary}\r\nContent-Disposition: form-data; name=\"{name}\"".encode()
        if fname: out += f"; filename=\"{fname}\"\r\nContent-Type: image/jpeg".encode()
        out += b"\r\n\r\n" + value + b"\r\n"
    out += f"--{boundary}--\r\n".encode()
    return out, f"multipart/form-data; boundary={boundary}"

def upload(sid, name, color, start="", end=""):
    body, ctype = multipart({"name": (name.encode(), None), "start": (start.encode(), None), "end": (end.encode(), None),
                             "thumb": (jpeg(color, (400, 225)), "thumb.jpg"), "image": (jpeg(color), "image.jpg")})
    return call(f"/api/sets/{sid}/pictures", raw=body, ctype=ctype)

today = datetime.now().date()
r1 = upload(sid_sun, "Welcome", (200, 30, 30))
r2 = upload(sid_sun, "Christmas concert", (30, 30, 200), end=(today + timedelta(days=10)).isoformat())
r3 = upload(sid_sun, "Harvest supper", (30, 160, 30), end=(today - timedelta(days=3)).isoformat())   # ended
r4 = upload(sid_sun, "New year", (220, 200, 20), start=(today + timedelta(days=20)).isoformat())     # not yet
r5 = upload(sid_youth, "Youth", (120, 40, 160))
check("5 uploads accepted", all(r[0] == 200 for r in (r1, r2, r3, r4, r5)), [r[1][:80] for r in (r1, r2, r3, r4, r5)])
p_welcome, p_concert, p_harvest, p_newyear, p_youth = (j(r)["id"] for r in (r1, r2, r3, r4, r5))
bad = upload(sid_sun, "bad dates", (0, 0, 0), start="2026-12-20", end="2026-12-01")
check("upload with from > until refused", bad[0] == 400 and b"after" in bad[1])
body, ctype = multipart({"name": (b"x", None), "thumb": (b"GIF89a", "t.gif"), "image": (b"GIF89a", "i.gif")})
check("non-JPEG upload refused", call(f"/api/sets/{sid_sun}/pictures", raw=body, ctype=ctype)[0] == 400)
s, img = call(f"/thumb/{p_welcome}.jpg")
check("thumbnail served", s == 200 and img[:3] == b"\xff\xd8\xff")
check("bad picture id refused", call("/thumb/../../hub.json")[0] in (401, 404))

# reorder: concert first
call(f"/api/sets/{sid_sun}", {"order": [p_concert, p_welcome]})
st = j(call("/api/state"))
order = [p["id"] for p in next(s for s in st["sets"] if s["id"] == sid_sun)["pictures"]]
check("reorder keeps unmentioned pictures at the end", order == [p_concert, p_welcome, p_harvest, p_newyear], order)

# ---- player: not linked yet, then linked with the code from its screen
player = make_player(tvctl, TMP, "lobby-left", 18768)
check("an unlinked Pi says so", player.check() == 1 and player.link is None)
check("link with the code on screen", link(tvctl, call, player) == "lobby-left")
player.sync()
check("player connects", player.hub_error == "", player.hub_error)
st = j(call("/api/state"))
check("new TV shows up on the dashboard", [d["name"] for d in st["displays"]] == ["lobby-left"] and st["displays"][0]["online"])

# no schedule yet -> off
player.step()
cec = json.load(open(cec_state))
check("no schedule: TV told standby", "--to --standby" in cec["log"][-1] or any("--standby" in l for l in cec["log"]))
check("no schedule: screen black", open(fb, "rb").read(64) == bytes(64))

# schedule covering now, all days, showing Sunday set
now = datetime.now()
blk = {"days": list(range(7)), "start": (now - timedelta(hours=1)).strftime("%H:%M"),
       "end": (now + timedelta(hours=1)).strftime("%H:%M"), "sets": [sid_sun]}
check("save schedule", call("/api/displays/lobby-left", {"label": "Lobby left", "schedule": [blk]})[0] == 200)
player.sync()
cached = sorted(os.listdir(os.path.join(TMP, "lobby-left", "pictures")))
check("player downloaded only its set's pictures", cached == sorted(p + ".jpg" for p in (p_welcome, p_concert, p_harvest, p_newyear)), cached)
player.step()
cec = json.load(open(cec_state))
check("schedule on: TV woken + input switched", cec["power"] == "on" and any("--active-source" in l for l in cec["log"]))
plist = [pid for pid, *_ in player._playlist([sid_sun], today.isoformat())]
check("playlist skips ended + not-yet pictures, keeps order", plist == [p_concert, p_welcome], plist)

def pixel(x=960, y=540):
    raw = open(fb, "rb").read()
    v = int.from_bytes(raw[(y * 1920 + x) * 2:(y * 1920 + x) * 2 + 2], "little")
    return ((v >> 11) << 3, ((v >> 5) & 0x3F) << 2, (v & 0x1F) << 3)
close = lambda a, b: all(abs(x - y) <= 10 for x, y in zip(a, b))
check("first picture (concert, blue) on screen", close(pixel(), (30, 30, 200)), pixel())
player.next_slide = 0; player.step()
check("next slide (welcome, red)", close(pixel(), (200, 30, 30)), pixel())
player.next_slide = 0; player.step()
check("wraps back to concert", close(pixel(), (30, 30, 200)), pixel())

# status reaches the dashboard
player.sync()
d = j(call("/api/state"))["displays"][0]
check("dashboard sees status", d["label"] == "Lobby left" and d["status"]["wanted"] == "on" and
      d["status"]["mode"] == "schedule" and d["status"]["picture"] == p_concert and d["status"]["until"], d["status"])

# Turn off now
call("/api/displays/lobby-left/override", {"power": "off"})
player.sync(); player.step()
cec = json.load(open(cec_state))
check("Turn off now: TV standby + black screen", cec["power"] == "standby" and pixel() == (0, 0, 0))
ov = j(call("/api/state"))["displays"][0]["override"]
check("override lasts until the block ends", ov["until"] == blk["end"] or ov["until"].endswith(blk["end"]), ov)

# Turn on now with Youth set (needs its picture downloaded)
call("/api/displays/lobby-left/override", {"power": "on", "sets": [sid_youth]})
player.sync(); player.step()
check("Turn on now with another set: youth picture shows", close(pixel(), (120, 40, 160)), pixel())
check("youth picture was fetched", os.path.exists(os.path.join(TMP, "lobby-left", "pictures", p_youth + ".jpg")))

# TV turned off with the remote while on: a fresh "Turn on now" must send CEC again
json.dump({**json.load(open(cec_state)), "power": "standby"}, open(cec_state, "w"))
call("/api/displays/lobby-left/override", {"power": "on", "sets": [sid_youth]})
player.sync(); player.step()
check("repeat Turn on now re-sends wake-up", json.load(open(cec_state))["power"] == "on")

# Back to schedule
call("/api/displays/lobby-left/override", {"power": None})
player.sync(); player.step()
check("back to schedule: Sunday pictures again", close(pixel(), (30, 30, 200)), pixel())

# picture edits: end the concert yesterday -> drops out
call(f"/api/pictures/{p_concert}", {"end": (today - timedelta(days=1)).isoformat()})
player.sync(); player.next_slide = 0; player.step()
check("ending a picture removes it from the slideshow", close(pixel(), (200, 30, 30)), pixel())
# move welcome to youth set: Sunday set has nothing showable -> black
call(f"/api/pictures/{p_welcome}", {"set": sid_youth})
player.sync(); player.step()
check("moving the last showable picture away -> black", pixel() == (0, 0, 0), pixel())

# delete set -> removed from schedule
call(f"/api/sets/{sid_youth}/delete", {})
st = j(call("/api/state"))
check("deleting a set removes its files", not os.path.exists(os.path.join(TMP, "hub", "pictures", p_youth + ".jpg")))
check("schedule still references only live sets", st["displays"][0]["schedule"][0]["sets"] == [sid_sun])
call(f"/api/pictures/{p_harvest}/delete", {})
player.sync()
check("player cleans up pictures it no longer needs", sorted(os.listdir(os.path.join(TMP, "lobby-left", "pictures"))) == sorted([p_concert + ".jpg", p_newyear + ".jpg"]))

# hub down: player keeps its cached config
p2 = make_player(tvctl, TMP, "lobby-left", 18769)
check("a restarted player loads its cached schedule", p2.config["display"]["label"] == "Lobby left")

# bad input
check("bad schedule time refused", call("/api/displays/lobby-left", {"schedule": [{"days": [1], "start": "25:00", "end": "26:00"}]})[0] == 400)
check("schedule without days refused", call("/api/displays/lobby-left", {"schedule": [{"days": [], "start": "08:00", "end": "09:00"}]})[0] == 400)
check("unknown TV 404", call("/api/displays/nobody", {"label": "x"})[0] == 404)
s, body = call("/api/player/hello", raw=json.dumps({"id": "0" * 16, "e": tvctl._b64(bytes(32))}).encode(), ctype="application/json", use=urllib.request.build_opener())
check("player API refuses a Pi that isn't linked", s == 403 and b"not-linked" in body, (s, body))
check("old password-based player API is gone", call("/api/player/sync", raw=b'{"name":"x"}', ctype="application/json", use=urllib.request.build_opener())[0] == 404)

# hub data survives restart
saved = json.load(open(os.path.join(TMP, "hub", "hub.json")))
check("hub.json saved", saved["displays"]["lobby-left"]["label"] == "Lobby left" and sid_sun in saved["sets"])

print("\nALL PASSED" if not fails else f"\n{len(fails)} FAILED: {fails}")
os._exit(1 if fails else 0)
