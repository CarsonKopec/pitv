"""Videos, and exporting and importing picture sets: a video uploads in pieces, the hub converts
it with ffmpeg (the real one: this suite needs ffmpeg and ffprobe), a Pi downloads it in pieces,
checks it and plays it (a stand-in for mpv), and a set goes out as a ZIP and comes back in."""
import http.cookiejar, io, json, os, subprocess, sys, threading, time, urllib.error, urllib.request, zipfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from lobbytest import workdir, simulated_pi, make_player, link, command
from PIL import Image

TMP = workdir("videos")
sim = simulated_pi(TMP)
HUB_PORT, DISC_PORT, PI_PORT = 18740, 18741, 18742
PLAYED = os.path.join(TMP, "played.txt")      # what the stand-in player was asked to play
MODE = PLAYED + ".mode"                        # how it behaves: play:SECONDS or fail
FAKE_PLAYER = os.path.join(TMP, "fake_player.py")
with open(FAKE_PLAYER, "w") as f:
    f.write("import json, os, sys, time\n"
            "log, path = sys.argv[1], sys.argv[-1]\n"
            "mode = open(log + '.mode').read().strip() if os.path.exists(log + '.mode') else 'play:1'\n"
            "open(log, 'a').write(json.dumps({'file': path, 'mode': mode}) + '\\n')\n"
            "if mode == 'fail':\n"
            "    sys.stderr.write('fake player: no display here\\n'); sys.exit(2)\n"
            "time.sleep(float(mode.split(':')[1]))\n")
os.environ.update(TV_PASSWORD="pw", TV_HUB_NAME="video-hub", TV_DISCOVERY_PORT=str(DISC_PORT),
                  TV_BEACON_TO="127.0.0.1:9", TV_VIDEO_PLAYER=command(sys.executable, FAKE_PLAYER, PLAYED))
import tvctl

FFMPEG, FFPROBE = tvctl._ffmpeg(), tvctl._ffmpeg(tool="ffprobe")
fails = []
def check(label, cond, extra=""):
    print(("PASS " if cond else "FAIL ") + label + (f"  [{extra}]" if extra and not cond else ""))
    if not cond: fails.append(label)

def read(path):
    with open(path, "rb") as f: return f.read()

def mode(m):
    with open(MODE, "w") as f: f.write(m)

def played():
    return [json.loads(l) for l in open(PLAYED)] if os.path.exists(PLAYED) else []

def until(cond, seconds=120):
    end = time.time() + seconds
    while time.time() < end:
        if cond(): return True
        time.sleep(0.3)
    return False

def probe(path):
    r = subprocess.run([FFPROBE, "-v", "error", "-show_entries", "stream=codec_type,codec_name,width,height,pix_fmt,"
                        "avg_frame_rate", "-of", "json", path], capture_output=True)
    streams = json.loads(r.stdout).get("streams", [])
    return next((s for s in streams if s["codec_type"] == "video"), {}), [s for s in streams if s["codec_type"] == "audio"]

# ---------------------------------------------------------------- videos to upload, made by ffmpeg
def make(name, *args):
    path = os.path.join(TMP, name)
    r = subprocess.run([FFMPEG, "-hide_banner", "-loglevel", "error", "-y", *args, path], capture_output=True)
    if r.returncode: sys.exit(f"couldn't make {name}: {r.stderr.decode(errors='replace')}")
    return path

CLIP = make("clip.mov", "-f", "lavfi", "-i", "testsrc2=size=1280x720:rate=60:duration=3", "-f", "lavfi",
            "-i", "sine=frequency=440:duration=3", "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-shortest")
TALL = make("tall.mkv", "-f", "lavfi", "-i", "testsrc2=size=1080x1920:rate=25:duration=2", "-c:v", "libx264",
            "-preset", "ultrafast")
HDR = make("hdr.mp4", "-f", "lavfi", "-i", "testsrc2=size=1280x720:rate=30:duration=2", "-c:v", "libx265",
           "-preset", "ultrafast", "-pix_fmt", "yuv420p10le", "-color_trc", "arib-std-b67", "-color_primaries", "bt2020",
           "-colorspace", "bt2020nc", "-x265-params", "log-level=error")
LONG = make("long.mp4", "-f", "lavfi", "-i", "testsrc2=size=1920x1080:rate=30:duration=40", "-c:v", "libx264",
            "-preset", "ultrafast")
SOUND = make("sound.m4a", "-f", "lavfi", "-i", "sine=duration=2", "-c:a", "aac")
JUNK = os.path.join(TMP, "junk.mp4")
with open(JUNK, "wb") as f: f.write(os.urandom(200_000))

# ---------------------------------------------------------------- the hub
DATA = os.path.join(TMP, "hub")
threading.Thread(target=tvctl.run_hub, args=(HUB_PORT, DATA), daemon=True).start()
time.sleep(1)
hub = tvctl.HubHandler.hub
jar = http.cookiejar.CookieJar()
opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
def call(path, body=None, raw=None, headers=None, use=opener, full=False):
    h = dict(headers or {}); data = raw
    if body is not None:
        data = json.dumps(body).encode(); h.update({"Content-Type": "application/json", "X-TV": "1"})
    req = urllib.request.Request(f"http://127.0.0.1:{HUB_PORT}" + path, data=data, headers=h)
    try:
        with use.open(req, timeout=120) as r: return (r.status, r.read(), r.headers) if full else (r.status, r.read())
    except urllib.error.HTTPError as e: return (e.code, e.read(), e.headers) if full else (e.code, e.read())
call("/login", raw=b"password=pw", headers={"Content-Type": "application/x-www-form-urlencoded"})
def j(resp): return json.loads(resp[1])
def state(): return j(call("/api/state"))
def the_set(sid): return next(s for s in state()["sets"] if s["id"] == sid)
def item(pid): return next((p for s in state()["sets"] for p in s["pictures"] if p["id"] == pid), None)

def upload(kind, path, piece=None, **finish):
    data = read(path)
    s, b = call("/api/uploads", {"kind": kind, "size": len(data), "set": finish.get("set")})
    if s != 200: return s, b
    uid, piece = j((s, b))["id"], piece or j((s, b))["chunk"]
    for off in range(0, len(data), piece):
        s, b = call(f"/api/uploads/{uid}", raw=data[off:off + piece], headers={"X-TV": "1", "X-Offset": str(off)})
        if s != 200: return s, b
    return call(f"/api/uploads/{uid}/done", finish)

def jpeg(color, size=(1920, 1080)):
    b = io.BytesIO(); Image.new("RGB", size, color).save(b, "JPEG", quality=90); return b.getvalue()

def add_picture(sid, name, color, start="", end=""):
    boundary = "----tvtestB"
    out = b""
    for field, (value, fname) in {"name": (name.encode(), None), "start": (start.encode(), None), "end": (end.encode(), None),
                                  "thumb": (jpeg(color, (400, 225)), "t.jpg"), "image": (jpeg(color), "i.jpg")}.items():
        out += f"--{boundary}\r\nContent-Disposition: form-data; name=\"{field}\"".encode()
        if fname: out += f"; filename=\"{fname}\"\r\nContent-Type: image/jpeg".encode()
        out += b"\r\n\r\n" + value + b"\r\n"
    out += f"--{boundary}--\r\n".encode()
    return j(call(f"/api/sets/{sid}/pictures", raw=out, headers={"X-TV": "1", "Content-Type": f"multipart/form-data; boundary={boundary}"}))["id"]

check("the dashboard knows ffmpeg is there", state()["media"] == {"ffmpeg": True, "note": ""}, state()["media"])
sid = j(call("/api/sets", {"name": "Easter"}))["id"]
pic = add_picture(sid, "Welcome", (200, 40, 40), end="2099-12-31")

# --- uploading in pieces
size = os.path.getsize(CLIP)
uid = j(call("/api/uploads", {"kind": "video", "size": size, "set": sid}))["id"]
check("a video upload starts, in pieces", tvctl.ID_RE.fullmatch(uid[:12]) and len(uid) == 16)
s, b = call(f"/api/uploads/{uid}", raw=b"x" * 10, headers={"X-TV": "1", "X-Offset": "5"})
check("a piece out of order is refused, saying how much has arrived", s == 409 and j((s, b))["received"] == 0, (s, b))
s, b = call(f"/api/uploads/{uid}", raw=b"x" * 10, headers={"X-Offset": "0"})
check("a piece without the dashboard's X-TV header is refused", s == 403, s)
s, b = call(f"/api/uploads/{uid}/done", {"set": sid, "name": "clip"})
check("an upload can't finish before all of it has arrived", s == 409, (s, b))
s, b = call(f"/api/uploads/{uid}", raw=b"x" * (size + 1), headers={"X-TV": "1", "X-Offset": "0"})
check("more than the size given is refused", s == 400, (s, b))
check("cancelling an upload throws it away", call(f"/api/uploads/{uid}/cancel", {})[0] == 200
      and call(f"/api/uploads/{uid}/done", {"set": sid})[0] == 404)
tvctl.MAX_VIDEO, max_video = 1000, tvctl.MAX_VIDEO
s, b = call("/api/uploads", {"kind": "video", "size": 5000, "set": sid})
check("a video over the limit is refused before it's sent", s == 413 and b"limit" in b, (s, b))
tvctl.MAX_VIDEO = max_video
check("a video for a set that's gone is refused", call("/api/uploads", {"kind": "video", "size": 10, "set": "0" * 12})[0] == 404)

s, b = upload("video", CLIP, piece=100_000, set=sid, name="Clip", start="", end="")
vid = j((s, b)).get("id")
check("a video uploaded in pieces is taken", s == 200 and vid, (s, b))
v = item(vid)
check("...and shows in its set as converting", v["kind"] == "video" and v["status"] in ("converting", "ready")
      and v["sound"] is False, v)
check("...it gets converted", until(lambda: item(vid)["status"] != "converting"), item(vid))
v = item(vid)
mp4 = hub.video_path(vid)
vs, au = probe(mp4)
check("...into H.264 in an MP4, for the Pi's hardware decoder", v["status"] == "ready" and vs.get("codec_name") == "h264"
      and vs.get("pix_fmt") == "yuv420p", (v, vs))
check("...at its own size (no bigger than 1920x1080), 30 frames a second at most",
      (vs["width"], vs["height"]) == (1280, 720) and tvctl._fps(vs["avg_frame_rate"]) <= 30.01, vs)
check("...with AAC sound", [a["codec_name"] for a in au] == ["aac"], au)
check("...its length, size and SHA-256 are known", abs(v["seconds"] - 3) < 0.3 and v["size"] == os.path.getsize(mp4)
      and v["sha256"] == tvctl._file_hash(mp4)[1], v)
with Image.open(hub.picture_path(vid)) as poster, Image.open(hub.thumb_path(vid)) as thumb:
    check("...a still from it: 1920x1080 where a picture goes, and a thumbnail",
          poster.size == (1920, 1080) and thumb.size == (400, 224), (poster.size, thumb.size))
check("...and the upload is cleaned up", os.listdir(os.path.join(DATA, "incoming")) == [], os.listdir(os.path.join(DATA, "incoming")))

tall = j(upload("video", TALL, set=sid, name="Tall"))["id"]
hdr = j(upload("video", HDR, set=sid, name="HDR"))["id"]
check("more videos convert one after another", until(lambda: item(tall)["status"] != "converting"
                                                     and item(hdr)["status"] != "converting"))
vs, _ = probe(hub.video_path(tall))
check("a phone-style tall video fits 1080 high, keeping its shape", vs.get("height") == 1080 and 600 <= vs.get("width", 0) <= 610
      and vs["width"] % 2 == 0, vs)
vs, _ = probe(hub.video_path(hdr))
check("an HDR video (as iPhones record) comes out as a normal 8-bit video", item(hdr)["status"] == "ready"
      and vs.get("pix_fmt") == "yuv420p", (item(hdr), vs))

sound = j(upload("video", SOUND, set=sid, name="Just sound"))["id"]
junk = j(upload("video", JUNK, set=sid, name="Junk"))["id"]
until(lambda: item(sound)["status"] != "converting" and item(junk)["status"] != "converting")
check("a file with sound but no video is refused, saying so", item(sound)["status"] == "failed"
      and "no video" in item(sound)["error"], item(sound))
check("a file that isn't a video is refused, saying so", item(junk)["status"] == "failed"
      and "can't read" in item(junk)["error"], item(junk))
check("...and their files are gone", not os.path.exists(hub.incoming_path(junk)) and not os.path.exists(hub.video_path(junk)))

long = j(upload("video", LONG, set=sid, name="Long"))["id"]
saw = until(lambda: hub.converting and hub.converting[0] == long, 30)
proc = hub.converting[1] if saw else None
check("while it converts, the dashboard sees how far along it is", saw and until(lambda: (item(long) or {}).get("progress", 0) > 0, 30),
      item(long))
check("deleting a video while it converts", call(f"/api/pictures/{long}/delete", {})[0] == 200 and item(long) is None)
check("...stops ffmpeg", proc and until(lambda: proc.poll() is not None, 15) and until(lambda: hub.converting is None, 15))
check("...and leaves no files behind", until(lambda: not any(long in f for f in os.listdir(os.path.join(DATA, "incoming"))
                                                            + os.listdir(os.path.join(DATA, "pictures"))), 15),
      os.listdir(os.path.join(DATA, "pictures")))

check("a video's Play sound switch is saved", call(f"/api/pictures/{vid}", {"sound": True})[0] == 200 and item(vid)["sound"] is True)
call(f"/api/pictures/{pic}", {"sound": True})
check("...and a picture doesn't get one", "sound" not in item(pic))

# --- the dashboard plays videos from the hub
s, body, h = call(f"/video/{vid}.mp4", full=True)
check("the dashboard can play a video", s == 200 and body == read(mp4) and h["Content-Type"] == "video/mp4"
      and h["Accept-Ranges"] == "bytes")
s, body, h = call(f"/video/{vid}.mp4", headers={"Range": "bytes=0-99"}, full=True)
check("...in parts, as browsers ask for videos", s == 206 and body == read(mp4)[:100]
      and h["Content-Range"] == f"bytes 0-99/{os.path.getsize(mp4)}", (s, h.get("Content-Range")))
s, body, h = call(f"/video/{vid}.mp4", headers={"Range": "bytes=-10"}, full=True)
check("...the end of it, too", s == 206 and body == read(mp4)[-10:])
check("...but not past its end", call(f"/video/{vid}.mp4", headers={"Range": f"bytes={10**9}-"})[0] == 416)
outsider = urllib.request.build_opener()
check("nobody gets a video without the password", call(f"/video/{vid}.mp4", use=outsider)[0] == 401)

# --- without ffmpeg
real_ffmpeg = tvctl._ffmpeg
tvctl._ffmpeg = lambda *a, **k: None
hub.media_at = 0
st = state()["media"]
check("without ffmpeg, the dashboard says how to install it", st["ffmpeg"] is False and "apt install ffmpeg" in st["note"]
      or "ffmpeg.exe" in st["note"], st)
s, b = call("/api/uploads", {"kind": "video", "size": 100, "set": sid})
check("...and a video upload is refused before it's sent, saying so", s == 409 and b"ffmpeg" in b, (s, b))
tvctl._ffmpeg = real_ffmpeg
hub.media_at = 0

hub.data["sets"][sid]["pictures"].append({"id": "a1b2c3d4e5f6", "name": "Cut off", "start": "", "end": "", "added": "",
                                          "kind": "video", "status": "converting"})
open(os.path.join(DATA, "incoming", "0123456789abcdef.part"), "wb").close()
hub.start_media()
check("after a restart, a video whose upload is gone says to upload it again",
      item("a1b2c3d4e5f6")["status"] == "failed" and "Upload it again" in item("a1b2c3d4e5f6")["error"])
check("...and half-done uploads are cleared", os.listdir(os.path.join(DATA, "incoming")) == [])
call("/api/pictures/a1b2c3d4e5f6/delete", {})

# ---------------------------------------------------------------- a Pi
A = make_player(tvctl, TMP, "lobby", PI_PORT)
name = link(tvctl, lambda p, b: call(p, b), A)
call(f"/api/displays/{name}/override", {"power": "on", "sets": [sid]})
tvctl.VIDEO_CHUNK = 16 * 1024  # small pieces, so a video takes many
A.sync()
cfg = A.config["sets"][sid]["pictures"]
check("a Pi gets the set: the picture, then the ready videos in order (not the failed ones)",
      [p["id"] for p in cfg] == [pic, vid, tall, hdr], [p["id"] for p in cfg])
v = cfg[1]
check("...a video comes with its size, SHA-256 and Play sound", v["kind"] == "video" and v["size"] == item(vid)["size"]
      and v["sha256"] == item(vid)["sha256"] and v["sound"] is True and v["name"] == "Clip", v)
old = hub.sync(A.identity.id, {"version": "3.2.1"}, "127.0.0.1")["sets"][sid]["pictures"]
check("a Pi on a version before videos gets each video's still, as a picture",
      [p["id"] for p in old] == [pic, vid, tall, hdr] and all("kind" not in p for p in old), old)
check("...which it can download like a picture", A._call({"op": "picture", "id": vid})[:3] == b"\xff\xd8\xff")
check("videos aren't downloaded during a check-in: the slideshow carries on",
      not os.path.exists(os.path.join(A.images, vid + ".mp4")) and [p["id"] for p in A.fetch] == [vid, tall, hdr])
check("a Pi asks for a video piece by piece", A._fetch_videos(0.05) is True and 0 < A.status()["download"]["done"] < v["size"],
      A.status()["download"])
check("...and the dashboard sees how far along it is", until(lambda: A.sync() is not None and
      (next(d for d in state()["displays"] if d["name"] == name)["status"].get("download") or {}).get("id") == vid, 10))
A.fetching = None  # as after a restart: it carries on from what it has
done = os.path.getsize(os.path.join(A.images, vid + ".mp4.part"))
A._fetch_videos(0)  # no time to download: it only looks at what it has
check("...a download that stopped carries on where it was", A.fetching and A.fetching["done"] == done > 0,
      (A.fetching and A.fetching["done"], done))
while A._fetch_videos(5) and A.fetch and A.fetch[0]["id"] == vid:
    pass
check("...the whole video arrives, matching its SHA-256", tvctl._file_hash(os.path.join(A.images, vid + ".mp4"))[1] == v["sha256"])
A.fetch[0]["sha256"] = "0" * 64  # as if it changed on the way
while A.fetch and A.fetch[0]["id"] == tall and not A.fetch_error:
    A._fetch_videos(5)
check("a video that doesn't match its SHA-256 is thrown away and downloaded again",
      "didn't arrive intact" in A.fetch_error and not os.path.exists(os.path.join(A.images, tall + ".mp4"))
      and not os.path.exists(os.path.join(A.images, tall + ".mp4.part")), A.fetch_error)
A.sync()
while A._fetch_videos(5):
    pass
check("...and arrives right the next time", all(os.path.exists(os.path.join(A.images, x + ".mp4")) for x in (vid, tall, hdr))
      and A.fetch == [] and A.fetch_error == "", (A.fetch, A.fetch_error))

# --- playing
def step(n=1):
    for _ in range(n):
        A.step()

mode("play:1")
A.picture, A.next_slide = None, 0
step()
check("the slideshow starts with the picture", A.picture == pic and A.video is None)
A.next_slide = 0
step()
until(lambda: played(), 15)  # the player has started
check("then the video plays, full screen", A.video and A.video["id"] == vid and played()[-1]["file"].endswith(vid + ".mp4")
      and A.status()["picture"] == vid, played()[-1:])
check("...the TV's card shows it", A.sync() is not None and next(d for d in state()["displays"] if d["name"] == name)["status"]["picture"] == vid)
step()
check("...the picture's seconds don't cut it short", A.video and A.picture == vid)
time.sleep(1.5)
step()
check("when it ends, the next one plays", A.picture == tall and A.video and A.video_error == "", (A.picture, A.video_error))
time.sleep(1.5)
mode("fail")
time.sleep(1.5)
step()
check("(the HDR one starts)", A.picture == hdr and A.video)
time.sleep(1)
step()
check("a video that won't play: the TV says why", "fake player: no display here" in A.status()["problem"] and A.video is None,
      A.status()["problem"])
check("...and carries on with the others", A.picture == pic, A.picture)
check("...skipping that one for a while", hdr not in [i[0] for i in A._playlist([sid], "2026-01-01")])
A.skip_video.clear()

mode("play:30")
A.picture, A.next_slide = pic, 0
step()
proc = A.video and A.video["proc"]
call(f"/api/displays/{name}/override", {"power": "off"})
A.sync()
step()
check("turning the TV off stops a video at once", proc and proc.poll() is not None and A.video is None and A.picture == "blank")
check("...and keeps its videos, so turning it on again doesn't download them again",
      all(os.path.exists(os.path.join(A.images, x + ".mp4")) for x in (vid, tall, hdr))
      and not os.path.exists(os.path.join(A.images, pic + ".jpg")))

solo = j(call("/api/sets", {"name": "Just a video"}))["id"]
call(f"/api/pictures/{vid}", {"set": solo})
call(f"/api/displays/{name}/override", {"power": "on", "sets": [solo]})
A.sync()
mode("play:0.5")
before = len(played())
step()
until(lambda: len(played()) > before, 15)
time.sleep(1)
step()
until(lambda: len(played()) > before + 1, 15)
check("a video alone in a set plays again and again", len(played()) == before + 2 and A.video and A.video["id"] == vid,
      played()[before:])
A._end_video()
call(f"/api/pictures/{vid}", {"set": sid})
call(f"/api/sets/{sid}", {"order": [pic, vid, tall, hdr]})
call(f"/api/displays/{name}/override", {"power": "on", "sets": [sid]})
A.sync()

check("mpv plays without sound unless Play sound is on", "--no-audio" in tvctl._mpv_args("mpv", "x.mp4", False)
      and "--no-audio" not in tvctl._mpv_args("mpv", "x.mp4", True)
      and "--audio-device=auto" in tvctl._mpv_args("mpv", "x.mp4", True))
args = tvctl._mpv_args("mpv", "x.mp4", False)
check("...full screen on the console, with the hardware decoder", args[-2:] == ["--", "x.mp4"] and "--vo=gpu,drm" in args
      and "--hwdec=v4l2m2m-copy" in args and "--fullscreen" in args)
A.video_cmd, A._mpv_path, A._mpv_at = None, None, time.monotonic()  # as if mpv weren't installed
check("without a video player, a Pi skips its videos and shows the pictures", [i[0] for i in A._playlist([sid], "2026-01-01")] == [pic])
st = A.status()
check("...and says how to install one", st["video_player"] == "missing" and "sudo apt install mpv" in st["problem"], st["problem"])
A.video_cmd = tvctl.shlex.split(os.environ["TV_VIDEO_PLAYER"])

# ---------------------------------------------------------------- exporting and importing a set
call(f"/api/sets/{sid}", {"name": "Pâques / Easter"})
s, data, h = call(f"/api/sets/{sid}/export", full=True)
check("Export downloads the set as a ZIP", s == 200 and h["Content-Type"] == "application/zip" and data[:2] == b"PK", (s, h.get("Content-Type")))
check("...named after the set, safely", 'filename="P_ques _ Easter.zip"' in h["Content-Disposition"]
      and "filename*=UTF-8''P%C3%A2ques%20_%20Easter.zip" in h["Content-Disposition"], h["Content-Disposition"])
z = zipfile.ZipFile(io.BytesIO(data))
names = z.namelist()
meta = json.loads(z.read("set.json"))
check("...set.json first, then the pictures and videos in order, numbered",
      names[0] == "set.json" and [i["file"] for i in meta["items"]] == ["001 Welcome.jpg", "002 Clip.mp4", "003 Tall.mp4", "004 HDR.mp4"],
      names)
check("...with their names, dates and Play sound", meta["name"] == "Pâques / Easter" and meta["items"][0]["end"] == "2099-12-31"
      and meta["items"][1]["sound"] is True and meta["items"][2]["sound"] is False and meta["items"][1]["kind"] == "video")
check("...the files as the hub has them, thumbnails too", z.read("002 Clip.mp4") == read(mp4)
      and z.read("001 Welcome.jpg") == read(hub.picture_path(pic)) and "thumbnails/002 Clip.jpg" in names)
check("...videos that failed aren't in it", not any("Junk" in n or "Just sound" in n for n in names))
check("nobody exports a set without the password", call(f"/api/sets/{sid}/export", use=outsider)[0] == 401)

export = os.path.join(TMP, "export.zip")
with open(export, "wb") as f: f.write(data)
s, b = upload("import", export, piece=300_000)
r = j((s, b))
check("Import makes a new set from the ZIP, with a name of its own", s == 200 and r["name"] == "Pâques / Easter (2)" and r["count"] == 4, (s, b))
new = the_set(r["id"])
check("...the same pictures and videos, in order, with their dates and Play sound",
      [(p["name"], p.get("kind", "picture"), p["end"], p.get("sound")) for p in new["pictures"]]
      == [("Welcome", "picture", "2099-12-31", None), ("Clip", "video", "", True), ("Tall", "video", "", False), ("HDR", "video", "", False)],
      new["pictures"])
n0, n1 = new["pictures"][0], new["pictures"][1]
check("...a picture comes back as it was", read(hub.picture_path(n0["id"])) == read(hub.picture_path(pic)))
check("...a video exported from a hub is ready at once, not converted again", n1["status"] == "ready"
      and n1["sha256"] == item(vid)["sha256"] and os.path.exists(hub.thumb_path(n1["id"])) and os.path.exists(hub.picture_path(n1["id"])), n1)

def zipped(name, meta, files):
    path = os.path.join(TMP, name)
    with zipfile.ZipFile(path, "w") as zf:
        if meta is not None: zf.writestr("set.json", json.dumps(meta))
        for arc, content in files.items(): zf.writestr(arc, content)
    return path

raw = zipped("raw.zip", {"lobbytv": "set", "name": "From a phone", "items": [{"kind": "video", "name": "Raw", "file": "raw.mov"}]},
             {"raw.mov": read(CLIP)})
r = j(upload("import", raw))
rv = the_set(r["id"])["pictures"][0]
check("a video in a ZIP that a hub didn't convert gets converted", rv["status"] in ("converting", "ready")
      and until(lambda: item(rv["id"])["status"] == "ready"), item(rv["id"]))

sets_before, files_before = len(state()["sets"]), sorted(os.listdir(os.path.join(DATA, "pictures")))
bad = [("not a ZIP", JUNK, "isn't a ZIP"),
       ("a ZIP without set.json", zipped("none.zip", None, {"a.jpg": jpeg((1, 2, 3))}), "no set.json"),
       ("a set.json from a newer version", zipped("new.zip", {"lobbytv": "set", "format": 2, "items": []}, {}), "newer version"),
       ("a file missing from the ZIP", zipped("gone.zip", {"lobbytv": "set", "name": "x", "items": [
           {"kind": "picture", "name": "ok", "file": "ok.jpg"}, {"kind": "picture", "name": "gone", "file": "gone.jpg"}]},
           {"ok.jpg": jpeg((9, 9, 9))}), "“gone.jpg” is missing"),
       ("a picture that isn't a JPEG", zipped("png.zip", {"lobbytv": "set", "items": [{"name": "p", "file": "p.jpg"}]},
                                              {"p.jpg": b"\x89PNG not really"}), "isn't a JPEG")]
for label, path, says in bad:
    s, b = upload("import", path)
    check(f"importing {label} is refused, saying why", s in (400, 409) and says in json.loads(b).get("error", ""), (s, b))
check("...and a refused import leaves nothing behind", len(state()["sets"]) == sets_before
      and sorted(os.listdir(os.path.join(DATA, "pictures"))) == files_before)
tvctl._ffmpeg = lambda *a, **k: None
s, b = upload("import", export)
check("without ffmpeg, a set with videos isn't imported, saying why", s == 409 and b"ffmpeg" in b, (s, b))
tvctl._ffmpeg = real_ffmpeg

print("\nALL PASSED" if not fails else f"\n{len(fails)} FAILED: {fails}")
sys.exit(1 if fails else 0)
