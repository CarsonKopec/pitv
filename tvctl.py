#!/usr/bin/env python3
"""tvctl: lobby TVs run by Raspberry Pis over HDMI, managed from one dashboard.

Every Pi runs `tvctl player`. It turns its TV on and off over HDMI-CEC and shows
pictures on it, following the schedule and picture sets it gets from the hub.
One computer runs `tvctl hub`: the dashboard where you upload pictures, group them
into sets, set each TV's schedule, and link new Pis.

A new Pi announces itself on the local network. The dashboard lists it under
"Nearby Pis"; click Link and type the code the Pi shows on its TV. From then on
the Pi and the hub only talk end-to-end encrypted (see "linking and encryption").

usage:
  tvctl hub [PORT] [--data DIR] [--log]
                                   dashboard, and the API the players use (port 8080);
                                   --log writes output to DIR/hub.log instead of the screen
  tvctl player                     follow the hub (what each Pi's tvctl service runs)
  sudo tvctl check                 is this Pi linked, and can it reach its hub?
  sudo tvctl unlink                forget the hub, so the Pi can be linked again
  sudo tvctl set-hub ADDRESS       the hub moved: reach it at ADDRESS (checked to be the same hub)
  sudo tvctl on | off | status     control this Pi's TV by hand
  sudo tvctl show PICTURE | blank  draw on this Pi's screen by hand
  (tvctl selftest, update-guard and hub-update are run by updates from the dashboard)

settings (environment, or KEY=value lines in /etc/tvctl.env):
  TV_PASSWORD   the dashboard password (otherwise read from the hub's DATA/password file)
  TV_NAME       this TV's name on the dashboard (default: the Pi's hostname)
  TV_CACHE      where a player keeps its pictures and keys (default /var/lib/tvctl)
  TV_HUB_DATA   where the hub keeps pictures, settings and keys (default
                /var/lib/tvctl-hub, or C:\\ProgramData\\LobbyTVs\\data on Windows)
  TV_HUB_NAME   the hub's name, shown on a TV when it gets linked (default: hostname)

network ports: TCP 8080 on the hub (dashboard and encrypted Pi traffic); UDP 47810 on
the hub (Pis announcing themselves); UDP 47811 and TCP 47812 on each Pi (the hub's
beacon, and link requests).
"""
import base64
import hashlib
import hmac
import io
import json
import os
import platform
import re
import secrets
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import tarfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

VERSION = "3.2.1"
HERE = os.path.dirname(os.path.realpath(__file__))
UPDATE_REPO = os.environ.get("TV_UPDATE_REPO", "CarsonKopec/pitv")  # releases on GitHub come from here
UPDATE_API = os.environ.get("TV_UPDATE_API", "https://api.github.com").rstrip("/")
UPDATE_FILES = ("tvctl.py", "dashboard.html")
UPDATE_CHECK_SECONDS = 6 * 3600
GUARD_SECONDS = 180        # a Pi's new version must check in with the hub by then, or it goes back
UPDATE_SHOW_SECONDS = 600  # how long a failed update's log stays on the TV
HUB_UPDATER_UNIT = "/etc/systemd/system/tvctl-hub-update.path"  # set up by setup-hub.sh
USER_AGENT = f"tvctl/{VERSION}"  # proxies such as Cloudflare refuse Python's default one

CEC_CMD = shlex.split(os.environ.get("TV_CEC_CMD", "cec-ctl"))
CEC_DEV = os.environ.get("TV_CEC_DEV", "/dev/cec0")
FB_DEV = os.environ.get("TV_FB", "/dev/fb0")
FB_SYS = os.environ.get("TV_FB_SYS", "/sys/class/graphics/fb0")
OSD_NAME = os.environ.get("TV_OSD_NAME", "Raspberry Pi")  # name the TV shows; CEC allows 14 chars

SYNC_SECONDS = 5        # how often players check in with the hub
ONLINE_SECONDS = 30     # a player not heard from in this long shows as offline
TV_CHECK_SECONDS = 60   # how often players ask their TV whether it is on
SESSION_DAYS = 30       # how long a dashboard login lasts
RESTART_GIVE_UP = 300   # a Pi not back this long after "Restart Pi" gets flagged on the dashboard
MAX_UPLOAD = 25 * 1024 * 1024

DISCOVERY_PORT = int(os.environ.get("TV_DISCOVERY_PORT", "47810"))  # UDP, hub: Pis announce here
BEACON_PORT = 47811     # UDP, Pi: the hub's beacon, so a Pi can follow it to a new address
PAIR_PORT = 47812       # TCP, Pi: link requests from the hub
ANNOUNCE_SECONDS = 3    # how often a Pi waiting to be linked announces itself
BEACON_SECONDS = 10     # how often the hub announces itself
NEARBY_SECONDS = 15     # a Pi not heard from in this long drops off the "Nearby" list
CODE_SECONDS = 300      # how long a link code on a TV lasts
CODE_TRIES = 3          # wrong codes allowed before the Pi wants a new Link click
LOCK_AFTER = 10         # wrong codes in a row before a Pi stops linking for a while
LOCK_SECONDS = 600
ROTATE_SECONDS = 1800   # players make fresh session keys this often

ID_RE = re.compile(r"[0-9a-f]{12}")
NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,62}")
TIME_RE = re.compile(r"([01]\d|2[0-3]):[0-5]\d")
DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")


def log(*parts):
    print(*parts, flush=True)


def _read_json(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return default


def _write_json(path, data):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=1)
    for attempt in range(20):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:  # Windows: a virus scanner or backup may hold the file a moment
            if attempt == 19:
                raise
            time.sleep(0.1)


def _unique(items):
    return list(dict.fromkeys(items))


def _now_iso():
    return datetime.now().isoformat(timespec="seconds")


def _age(iso):
    """Seconds since a time saved by _now_iso (a big number if missing or unreadable)."""
    try:
        return (datetime.now() - datetime.fromisoformat(iso)).total_seconds()
    except (TypeError, ValueError):
        return float("inf")


def _settings():
    """The environment, on top of KEY=value lines from /etc/tvctl.env."""
    values = {}
    try:
        with open(os.environ.get("TV_ENV_FILE", "/etc/tvctl.env"), encoding="utf-8") as f:
            for line in f:
                key, sep, value = line.strip().partition("=")
                if sep and not key.startswith("#"):
                    values[key.strip()] = value.strip()
    except OSError:
        pass
    values.update(os.environ)
    return values


def _password(data_dir=None):
    """The dashboard password: TV_PASSWORD, else the first of TV_PASSWORD_FILE,
    DATA_DIR/password, /etc/tvctl.password (where version 2 kept it)."""
    if "TV_PASSWORD" in os.environ:
        return os.environ["TV_PASSWORD"]
    paths = [os.environ.get("TV_PASSWORD_FILE"),
             data_dir and os.path.join(data_dir, "password"), "/etc/tvctl.password"]
    for path in filter(None, paths):
        try:
            with open(path, encoding="utf-8") as f:
                return f.read().lstrip("\ufeff").strip("\r\n")
        except (FileNotFoundError, PermissionError):
            continue
    return ""


def _default_hub_data():
    if os.name == "nt":
        return os.path.join(os.environ.get("PROGRAMDATA", r"C:\ProgramData"), "LobbyTVs", "data")
    return "/var/lib/tvctl-hub"


def _log_to(path):
    """Send all output to a file (for a hub running with no window), keeping it under ~1 MB."""
    try:
        if os.path.getsize(path) > 1_000_000:
            os.replace(path, path + ".old")
    except OSError:
        pass
    sys.stdout = sys.stderr = open(path, "a", encoding="utf-8", buffering=1)


# ---------------------------------------------------------------- HDMI-CEC (TV power)

def _cec(*args):
    try:
        r = subprocess.run([*CEC_CMD, "-d", CEC_DEV, *args],
                           capture_output=True, text=True, timeout=20)
    except FileNotFoundError:
        raise RuntimeError("cec-ctl is missing: sudo apt install v4l-utils")
    return r.returncode == 0, r.stdout + r.stderr


def _failed(ok, out):
    return not ok or re.search(r"Not Acknowledged|Max Retries|Arbitration Lost|Low Drive", out)


def _tail(text, lines=6):
    return "\n".join(text.strip().splitlines()[-lines:])


def _cec_info():
    ok, out = _cec()  # no options: cec-ctl prints the adapter's state
    if not ok:
        raise RuntimeError(f"can't open {CEC_DEV}: {_tail(out, 2)}")
    pa = re.search(r"Physical Address\s*:\s*([0-9a-f]\.[0-9a-f]\.[0-9a-f]\.[0-9a-f])", out)
    mask = re.search(r"Logical Address Mask\s*:\s*0x([0-9a-fA-F]+)", out)
    return (pa.group(1) if pa else "f.f.f.f"), (int(mask.group(1), 16) if mask else 0)


def cec_register():
    """Join the CEC bus as a playback device (like a media player). Lasts until reboot."""
    ok, out = _cec("--playback", "--osd-name", OSD_NAME)
    if not ok:
        raise RuntimeError(f"couldn't join the TV's CEC bus: {_tail(out, 2)}")


def _cec_ready():
    pa, mask = _cec_info()
    if mask == 0:  # not on the bus yet (fresh boot, or the TV was unplugged)
        cec_register()
        pa, _ = _cec_info()
    return pa


def tv_on():
    pa = _cec_ready()
    ok, out = _cec("--to", "0", "--image-view-on")
    if _failed(ok, out):
        raise RuntimeError("the TV didn't take the wake-up command. Is HDMI-CEC on in the "
                           "TV's settings?")
    if pa == "f.f.f.f":
        return ("TV woken, but the Pi has no HDMI address (f.f.f.f), so it can't switch "
                "the TV's input")
    switch = ("--to", "0", "--active-source", f"phys-addr={pa}")
    _cec(*switch)
    # Some TVs ignore an input switch while they are still starting up, so say it again.
    threading.Timer(5, _cec, switch).start()
    return "TV on, switching to the Pi"


def tv_off():
    _cec_ready()
    ok, out = _cec("--to", "0", "--standby")
    if _failed(ok, out):
        raise RuntimeError("the TV didn't take the standby command")
    return "TV going to standby"


def tv_status():
    _cec_ready()
    _, out = _cec("--to", "0", "--give-device-power-status")
    m = re.search(r"pwr-state:\s*([a-z-]+)", out)
    return m.group(1) if m else "not answering"


# ---------------------------------------------------------------- framebuffer (pictures)

_draw_lock = threading.Lock()


def _console_mode(graphics):
    """Stop (or let) the text console draw over the screen: login prompt, cursor.

    Taking the screen also turns console blanking off. Left on, Linux blanks an idle console
    after 10 minutes, and with the Pi's KMS driver that switches the HDMI signal off: the TV
    says "no signal" and may go to standby or change inputs. A screen blanked before tvctl
    started would also stay dark under its pictures, so wake it first."""
    try:
        import fcntl
        with open("/dev/tty0", "wb", buffering=0) as tty:
            if graphics:
                try:
                    tty.write(b"\033[9;0]\033[14;0]")     # blank and power-down timers off, until the next boot
                    fcntl.ioctl(tty, 0x541C, bytes([4]))  # TIOCLINUX, TIOCL_UNBLANKSCREEN: wake a blanked screen
                except OSError:
                    pass
            fcntl.ioctl(tty, 0x4B3A, 1 if graphics else 0)  # KDSETMODE: KD_GRAPHICS / KD_TEXT
    except (ImportError, OSError):
        pass  # not root, or no console: pictures still show, text may land on top


def _fb_geometry():
    def read(name):
        with open(os.path.join(FB_SYS, name)) as f:
            return f.read().strip()
    try:
        width, height = (int(n) for n in read("virtual_size").split(","))
        return width, height, int(read("bits_per_pixel")), int(read("stride"))
    except FileNotFoundError:
        raise RuntimeError(f"no framebuffer at {FB_DEV}: is the Pi booting to the console "
                           "with the TV's HDMI plugged in?")


def _pack(screen, bpp):
    """Turn an RGB image into the framebuffer's pixel format."""
    from PIL import Image, ImageChops
    r, g, b = screen.split()
    if bpp == 16:  # RGB565, little-endian: low byte gggbbbbb, high byte rrrrrggg
        low = ImageChops.add(g.point(lambda v: (v & 0x1C) << 3), b.point(lambda v: v >> 3))
        high = ImageChops.add(r.point(lambda v: v & 0xF8), g.point(lambda v: v >> 5))
        return Image.merge("LA", (low, high)).tobytes()
    if bpp == 24:  # bytes B, G, R
        return Image.merge("RGB", (b, g, r)).tobytes()
    if bpp == 32:  # XRGB8888, little-endian: bytes B, G, R, X
        return Image.merge("RGBA", (b, g, r, Image.new("L", screen.size, 255))).tobytes()
    raise RuntimeError(f"a {bpp}-bit framebuffer isn't supported")


def _write_fb(data, width, height, bpp, stride):
    row = width * bpp // 8
    with _draw_lock, open(FB_DEV, "r+b", buffering=0) as fb:
        if stride == row:
            fb.write(data)
        else:
            for y in range(height):
                fb.seek(y * stride)
                fb.write(data[y * row:(y + 1) * row])


def show_picture(path):
    """Draw a picture full-screen, scaled to fit, with black bars where it doesn't fill."""
    from PIL import Image, ImageOps
    width, height, bpp, stride = _fb_geometry()
    with Image.open(path) as img:
        img.draft("RGB", (width, height))  # JPEG: decode at a smaller size, much faster on a Zero
        img = ImageOps.exif_transpose(img).convert("RGB")  # phone photos: honour rotation
    scale = min(width / img.width, height / img.height)
    size = (max(1, round(img.width * scale)), max(1, round(img.height * scale)))
    if size != img.size:
        img = img.resize(size, getattr(Image, "Resampling", Image).LANCZOS)
    screen = Image.new("RGB", (width, height))
    screen.paste(img, ((width - img.width) // 2, (height - img.height) // 2))
    _write_fb(_pack(screen, bpp), width, height, bpp, stride)


def blank_screen():
    width, height, bpp, stride = _fb_geometry()
    _write_fb(bytes(width * height * bpp // 8), width, height, bpp, stride)


WHITE, MUTED, ACCENT, WARN = (240, 242, 246), (150, 160, 178), (120, 165, 255), (255, 190, 90)


def _font(size, bold=False, mono=False):
    from PIL import ImageFont
    names = (["/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf", "DejaVuSansMono.ttf", "consola.ttf", "cour.ttf"]
             if mono else
             ["/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", "DejaVuSans-Bold.ttf", "arialbd.ttf"]
             if bold else
             ["/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "DejaVuSans.ttf", "arial.ttf"])
    for name in names:
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    try:
        return ImageFont.load_default(size=size)  # Pillow 10.1 and newer
    except TypeError:
        return ImageFont.load_default()


def show_message(lines):
    """Draw lines of text in the middle of the screen: [(text, size at 1080p, colour, bold)]."""
    from PIL import Image, ImageDraw
    width, height, bpp, stride = _fb_geometry()
    screen = Image.new("RGB", (width, height), (18, 22, 30))
    draw = ImageDraw.Draw(screen)
    scale = min(width / 1920, height / 1080)
    laid = []
    for text, size, colour, bold in lines:
        font = _font(max(10, round(size * scale)), bold)
        box = draw.textbbox((0, 0), text, font=font) if text else (0, 0, 0, 0)
        laid.append((text, font, colour, box, round(size * scale * 0.5)))
    y = (height - sum(box[3] - box[1] + gap for *_, box, gap in laid)) // 2
    for text, font, colour, box, gap in laid:
        if text:
            draw.text(((width - (box[2] - box[0])) // 2 - box[0], y - box[1]), text, font=font, fill=colour)
        y += box[3] - box[1] + gap
    _write_fb(_pack(screen, bpp), width, height, bpp, stride)


def show_log(title, lines, colour=WHITE, note=""):
    """A console screen: a title, then the latest log lines (what an update shows on the TV)."""
    from PIL import Image, ImageDraw
    width, height, bpp, stride = _fb_geometry()
    screen = Image.new("RGB", (width, height), (12, 14, 18))
    draw = ImageDraw.Draw(screen)
    scale = min(width / 1920, height / 1080)
    margin, y = round(90 * scale), round(70 * scale)
    mono = _font(max(9, round(30 * scale)), mono=True)
    draw.text((margin, y), title, font=_font(max(10, round(60 * scale)), True), fill=colour)
    y += round(100 * scale)
    if note:
        draw.text((margin, y), note, font=_font(max(10, round(34 * scale))), fill=MUTED)
        y += round(64 * scale)
    try:
        char = draw.textlength("M", font=mono)
    except AttributeError:  # Pillow older than 8
        char = 18 * scale
    per_line = max(20, int((width - 2 * margin) / max(1, char)))
    rows = []
    for text in lines:
        text = str(text)
        rows += [text[i:i + per_line] for i in range(0, len(text), per_line)] or [""]
    line_height = round(42 * scale)
    for text in rows[-max(1, (height - y - margin) // line_height):]:
        draw.text((margin, y), text, font=mono, fill=WARN if "FAILED" in text else (205, 214, 228))
        y += line_height
    _write_fb(_pack(screen, bpp), width, height, bpp, stride)


# ---------------------------------------------------------------- schedules
#
# A schedule is a list of blocks: {"days": [0..6, Monday is 0], "start": "08:00",
# "end": "13:00", "sets": [set ids]}. The TV is on, showing those sets, during a
# block and off outside every block. An end at or before the start runs past
# midnight; 00:00 to 00:00 is the whole day.

def _minutes(hhmm):
    hours, minutes = hhmm.split(":")
    return int(hours) * 60 + int(minutes)


def _occurrences(schedule, around):
    base = around.replace(hour=0, minute=0, second=0, microsecond=0)
    for block in schedule:
        start_m = _minutes(block["start"])
        length = (_minutes(block["end"]) - start_m) % 1440 or 1440
        for offset in range(-1, 9):
            day = base + timedelta(days=offset)
            if day.weekday() in block["days"]:
                start = day + timedelta(minutes=start_m)
                yield start, start + timedelta(minutes=length), block


def active_blocks(schedule, now):
    return [b for start, end, b in _occurrences(schedule, now) if start <= now < end]


def next_change(schedule, now):
    times = [t for start, end, _ in _occurrences(schedule, now) for t in (start, end) if t > now]
    return min(times) if times else None


# ---------------------------------------------------------------- linking and encryption
#
# Linking a Pi. The Pi shows a 6-digit code on its TV and someone types it into the
# dashboard. The hub and the Pi then run SPAKE2 (RFC 9382) with that code: a
# password-authenticated key exchange, the kind of thing AirPlay and WPA3 Wi-Fi use.
# Both sides end up with the same key only if the code typed matches the code shown,
# and anyone watching or even tampering with the network gets at most one guess per
# attempt (the Pi stops linking after too many wrong ones). Each side proves it has the
# key with an HMAC before anything else is opened. Then, under that key, they swap
# long-term Ed25519 identity keys, each signed, and remember each other.
#
# Every connection after that is end-to-end encrypted, in the style of Signal's X3DH:
# both sides make a fresh X25519 key and sign it with their identity key, so each knows
# it's talking to the one it linked with. The session keys come from those fresh keys,
# so recording traffic and stealing a key later doesn't unlock it (forward secrecy), and
# Pis make new ones every 30 minutes. Every request and answer is sealed with
# ChaCha20-Poly1305 and numbered, so nothing can be read, changed or replayed on the way.
# (Signal also changes keys with every message, its "double ratchet"; that matters for
# phones that are offline for weeks, not for a Pi that checks in every 5 seconds.)

try:
    from cryptography.exceptions import InvalidSignature, InvalidTag
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
    from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
    from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305
    from cryptography.hazmat.primitives.kdf.hkdf import HKDF
    import cryptography
    _CRYPTO_MISSING = None
    if tuple(int(x) for x in re.findall(r"\d+", cryptography.__version__)[:2]) < (3, 1):
        _CRYPTO_MISSING = f"version {cryptography.__version__} is too old, 3.1 or newer is needed"
except ImportError as e:
    _CRYPTO_MISSING = "it isn't installed"


def _need_crypto():
    if _CRYPTO_MISSING:
        how = ("py -m pip install --upgrade cryptography" if os.name == "nt" else
               "sudo apt install python3-cryptography; on Raspberry Pi OS older than Bullseye, use a newer image")
        raise RuntimeError(f"the cryptography package: {_CRYPTO_MISSING} ({how})")


def _b64(data):
    return base64.b64encode(data).decode()


def _unb64(text, size=None):
    data = base64.b64decode(str(text), validate=True)
    if size is not None and len(data) != size:
        raise ValueError("a key or value has the wrong length")
    return data


def _raw(public_key):
    return public_key.public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)


def _kdf(secret, salt, info, length=32):
    return HKDF(algorithm=hashes.SHA512(), length=length, salt=salt, info=info).derive(secret)


def _nonce(n):
    return n.to_bytes(12, "big")


def key_id(public):
    """A Pi's or hub's id: the start of its identity key's fingerprint."""
    return hashlib.sha256(public).hexdigest()[:16]


class Identity:
    """A long-term Ed25519 key, in a file only its owner can read."""

    def __init__(self, path):
        _need_crypto()
        try:
            with open(path, "rb") as f:
                self.key = Ed25519PrivateKey.from_private_bytes(f.read())
        except FileNotFoundError:
            self.key = Ed25519PrivateKey.generate()
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as f:
                f.write(self.key.private_bytes(serialization.Encoding.Raw, serialization.PrivateFormat.Raw,
                                               serialization.NoEncryption()))
        self.pub = _raw(self.key.public_key())
        self.id = key_id(self.pub)

    def sign(self, data):
        return self.key.sign(data)


def _signed_by(public, signature, data):
    try:
        Ed25519PublicKey.from_public_bytes(public).verify(signature, data)
        return True
    except (InvalidSignature, ValueError):
        return False


# SPAKE2 in the 3072-bit MODP group of RFC 3526 (a safe prime: P = 2Q + 1, Q prime),
# working in its order-Q subgroup. M and N are hashed into the group, so nobody knows
# how they relate to G.
_P = int("""
FFFFFFFF FFFFFFFF C90FDAA2 2168C234 C4C6628B 80DC1CD1 29024E08 8A67CC74 020BBEA6 3B139B22
514A0879 8E3404DD EF9519B3 CD3A431B 302B0A6D F25F1437 4FE1356D 6D51C245 E485B576 625E7EC6
F44C42E9 A637ED6B 0BFF5CB6 F406B7ED EE386BFB 5A899FA5 AE9F2411 7C4B1FE6 49286651 ECE45B3D
C2007CB8 A163BF05 98DA4836 1C55D39A 69163FA8 FD24CF5F 83655D23 DCA3AD96 1C62F356 208552BB
9ED52907 7096966D 670C354E 4ABC9804 F1746C08 CA18217C 32905E46 2E36CE3B E39E772C 180E8603
9B2783A2 EC07A28F B5C55DF0 6F4C52C9 DE2BCBF6 95581718 3995497C EA956AE5 15D22618 98FA0510
15728E5A 8AAAC42D AD33170D 04507A33 A85521AB DF1CBA64 ECFB8504 58DBEF0A 8AEA7157 5D060C7D
B3970F85 A6E1E4C7 ABF5AE8C DB0933D7 1E8C94E0 4A25619D CEE3D226 1AD2EE6B F12FFA06 D98A0864
D8760273 3EC86A64 521F2B18 177B200C BBE11757 7A615D6C 770988C0 BAD946E2 08E24FA0 74E5AB31
43DB5BFC E0FD108E 4B82D120 A93AD2CA FFFFFFFF FFFFFFFF""".replace(" ", "").replace("\n", ""), 16)
_Q = (_P - 1) // 2
_G = 4          # 2 squared: in the order-Q subgroup, so it generates it
_LEN = 384      # bytes in a group element
_EXP_BITS = 384  # secret exponents: plenty for a 3072-bit group, and quick on a Pi Zero


def _to_group(label):
    data = b"".join(hashlib.sha512(label + bytes([i])).digest() for i in range(7))
    return pow(int.from_bytes(data, "big") % _P, 2, _P)


_M = _to_group(b"lobbytv SPAKE2 M")
_N = _to_group(b"lobbytv SPAKE2 N")


def _pad(n):
    return n.to_bytes(_LEN, "big")


def _element(data):
    n = int.from_bytes(data, "big")
    if len(data) != _LEN or not 1 < n < _P - 1:
        raise ValueError("bad link message")
    return n


def _code_secret(code):
    return int.from_bytes(hashlib.sha512(b"lobbytv link code v1\n" + code.encode()).digest(), "big") % _Q


def _link_keys(pi_id, X, Y, Z, w):
    if Z in (0, 1, _P - 1):
        raise ValueError("bad link message")
    parts = (b"lobbytv link v1", pi_id.encode(), _pad(X), _pad(Y), _pad(Z), _pad(w))
    transcript = b"".join(len(p).to_bytes(4, "big") + p for p in parts)
    base = hashlib.sha512(transcript).digest()
    keys = {what: _kdf(base, b"lobbytv link", what.encode())
            for what in ("encrypt", "hub confirm", "pi confirm", "hub sign", "pi sign")}
    keys["hub proof"] = hmac.new(keys["hub confirm"], transcript, "sha256").digest()
    keys["pi proof"] = hmac.new(keys["pi confirm"], transcript, "sha256").digest()
    return keys


class LinkCode:
    """The Pi's half of linking: it knows the code it's showing."""

    def __init__(self, code):
        self.code = code
        self.w = _code_secret(code)
        self.x = secrets.randbits(_EXP_BITS)
        self.X = pow(_G, self.x, _P) * pow(_M, self.w, _P) % _P
        self.unmask = pow(pow(_N, self.w, _P), -1, _P)

    def keys(self, pi_id, Y_bytes):
        Y = _element(Y_bytes)
        return _link_keys(pi_id, self.X, Y, pow(Y * self.unmask % _P, 2 * self.x, _P), self.w)


def link_as_hub(code, pi_id, X_bytes):
    """The hub's half of linking, with the code someone typed: (Y, keys)."""
    X, w = _element(X_bytes), _code_secret(code)
    y = secrets.randbits(_EXP_BITS)
    Y = pow(_G, y, _P) * pow(_N, w, _P) % _P
    unmask = pow(pow(_M, w, _P), -1, _P)
    return _pad(Y), _link_keys(pi_id, X, Y, pow(X * unmask % _P, 2 * y, _P), w)


def _session_keys(shared, pi_e, hub_e):
    """Handshake key, Pi-to-hub key and hub-to-Pi key for one session."""
    keys = _kdf(shared, pi_e + hub_e, b"lobbytv session v1", 96)
    return keys[:32], keys[32:64], keys[64:]


class Channel:
    """One session: a key each way, and numbered messages so none can be replayed."""

    def __init__(self, keys, sid, pi_side):
        _, to_hub, to_pi = keys
        self.out = ChaCha20Poly1305(to_hub if pi_side else to_pi)
        self.inn = ChaCha20Poly1305(to_pi if pi_side else to_hub)
        self.sid, self.aad, self.n = sid, sid.encode(), 0

    def seal(self, n, data):
        return self.out.encrypt(_nonce(n), data, self.aad)

    def open(self, n, data):
        return self.inn.decrypt(_nonce(n), data, self.aad)


# ---------------------------------------------------------------- finding each other

def _targets(spec, port):
    """"host:port, host" -> [(host, port)]. By default: everyone on the local network."""
    out = []
    for item in filter(None, (s.strip() for s in (spec or "255.255.255.255").split(","))):
        host, sep, p = item.partition(":")
        out.append((host, int(p) if sep else port))
    return out


def _udp_sender():
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    return sock


def _udp_listener(port):
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    if os.name != "nt":
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("", port))
    return sock


def _local_ip():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.254.254.254", 1))  # sends nothing: just picks the network the Pi would use
        return s.getsockname()[0]
    except OSError:
        return ""
    finally:
        s.close()


def _own_ips():
    """This computer's IPv4 addresses, the one it reaches the network with first."""
    ips = [_local_ip()]
    try:
        out = subprocess.run(["ip", "-4", "-o", "addr", "show", "scope", "global"],
                             capture_output=True, text=True, timeout=5).stdout
        for name, ip in re.findall(r"^\d+:\s+(\S+)\s+inet (\d+\.\d+\.\d+\.\d+)/", out, re.M):
            # Not the bridges Docker, VMs and containers make inside this computer: no Pi reaches those.
            if not name.startswith(("lo", "docker", "br-", "veth", "virbr", "lxcbr", "lxdbr", "cni", "podman")):
                ips.append(ip)
    except (OSError, subprocess.SubprocessError):  # no `ip` command: Windows
        try:
            ips += [a[4][0] for a in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)]
        except OSError:
            pass
    return [ip for ip in _unique(ips) if ip and not ip.startswith(("127.", "169.254.", "0."))]


def _url(host, port):
    return f"http://[{host}]:{int(port)}" if ":" in host else f"http://{host}:{int(port)}"


def _hub_urls(urls):
    """The addresses a hub gave for itself, if they look like ones it makes."""
    if not isinstance(urls, list):
        return []
    ok = re.compile(r"https?://([A-Za-z0-9.\-]+|\[[0-9A-Fa-f:.]+\])(:\d{1,5})?(/[A-Za-z0-9._~\-/]*[A-Za-z0-9._~\-])?")
    return _unique(u for u in urls if isinstance(u, str) and ok.fullmatch(u))[:6]


def _restart_player_service():
    """After the command line changed the link, the running player picks it up."""
    if shutil.which("systemctl") and os.path.exists("/etc/systemd/system/tvctl.service"):
        subprocess.run(["systemctl", "restart", "tvctl.service"], check=False)


def system_info():
    """What the dashboard shows about a Pi."""
    def read(path):
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                return f.read()
        except OSError:
            return ""
    info = {"hostname": socket.gethostname().split(".")[0], "ip": _local_ip(),
            "model": read("/proc/device-tree/model").strip("\x00\n ") or
            f"{platform.system()} {platform.machine()}".strip(),
            "kernel": platform.release()}
    m = re.search(r'^PRETTY_NAME="?([^"\n]*)', read("/etc/os-release"), re.M)
    info["os"] = m.group(1) if m else platform.platform(terse=True)
    mem = dict(re.findall(r"^(\w+):\s+(\d+) kB", read("/proc/meminfo"), re.M))
    if "MemTotal" in mem:
        info["memory_mb"] = int(mem["MemTotal"]) // 1024
    if "MemAvailable" in mem:
        info["memory_free_mb"] = int(mem["MemAvailable"]) // 1024
    try:
        disk = shutil.disk_usage("/")
        info["disk_gb"], info["disk_free_gb"] = round(disk.total / 1e9, 1), round(disk.free / 1e9, 1)
    except OSError:
        pass
    uptime = read("/proc/uptime").split()
    if uptime:
        info["uptime_s"] = int(float(uptime[0]))
    temp = read("/sys/class/thermal/thermal_zone0/temp").strip()
    if temp.lstrip("-").isdigit():
        info["temp_c"] = round(int(temp) / 1000, 1)
    try:
        for iface in sorted(os.listdir("/sys/class/net")):
            if iface != "lo" and read(f"/sys/class/net/{iface}/operstate").strip() == "up":
                info["mac"] = read(f"/sys/class/net/{iface}/address").strip()
                break
    except OSError:
        pass
    try:
        width, height, _, _ = _fb_geometry()
        info["screen"] = f"{width}x{height}"
    except Exception:
        pass
    return info


_INFO_FIELDS = {"hostname": str, "ip": str, "model": str, "kernel": str, "os": str, "mac": str,
                "screen": str, "memory_mb": int, "memory_free_mb": int, "disk_gb": float,
                "disk_free_gb": float, "uptime_s": int, "temp_c": float}


def _clean_info(raw):
    """Keep only the expected fields from a Pi's (unchecked) announcement."""
    out = {}
    if isinstance(raw, dict):
        for key, kind in _INFO_FIELDS.items():
            value = raw.get(key)
            if kind is str and isinstance(value, str):
                out[key] = " ".join(value.split())[:80]
            elif kind is not str and isinstance(value, (int, float)) and not isinstance(value, bool) \
                    and abs(value) < 1e12:
                out[key] = kind(value)
    return out


# ---------------------------------------------------------------- player (every Pi)

class NotLinked(Exception):
    """The hub says it doesn't know this Pi."""


class LinkError(Exception):
    """Something answered as the hub but failed a check: not just a network hiccup."""


def _raise_not_linked(http_error):
    try:
        reason = json.loads(http_error.read() or b"{}").get("reason")
    except (ValueError, AttributeError, OSError):
        reason = None
    if http_error.code == 403 and reason == "not-linked":
        raise NotLinked()


class Player:
    def __init__(self):
        cfg = _settings()
        self.name = cfg.get("TV_NAME") or socket.gethostname().split(".")[0]
        self.cache = cfg.get("TV_CACHE", "/var/lib/tvctl")
        self.pair_port = int(cfg.get("TV_PAIR_PORT", PAIR_PORT))
        self.beacon_port = int(cfg.get("TV_BEACON_PORT", BEACON_PORT))
        self.announce_to = _targets(cfg.get("TV_ANNOUNCE_TO"), DISCOVERY_PORT)
        self.images = os.path.join(self.cache, "pictures")
        os.makedirs(self.images, exist_ok=True)
        self.identity = Identity(os.path.join(self.cache, "identity.key"))
        self.link_path = os.path.join(self.cache, "link.json")
        self.next_hunt = 0.0  # when to look for the hub at its other addresses again
        try:
            self.link = _read_json(self.link_path, None)
        except ValueError:
            self.link = None
        if self.link and isinstance(self.link.get("url"), str):
            self.link["url"] = self.link["url"].rstrip("/")  # typed by hand with a / at the end
        self.update_path = os.path.join(self.cache, "update.json")  # the last update or roll back
        try:
            self.update_state = _read_json(self.update_path, None)
        except ValueError:
            self.update_state = None
        self.previous = _previous_version(_lib())  # the version Roll back goes to
        self.config_path = os.path.join(self.cache, "config.json")
        try:
            self.config = _read_json(self.config_path, None)
        except ValueError:
            self.config = None
        self.config = self.config or {"display": {}, "sets": {}}
        self.wanted = ("off", [], "starting", None, None)
        self.power = None           # what we last told the TV: "on" / "off"
        self.power_retry = 0.0
        self.override_id = None
        self.picture = None         # picture id on screen, or "blank"
        self.next_slide = 0.0
        self.tv = "checking"
        self.tv_checked = -1e9
        self.skew = 0
        self.hub_error = None
        self.cec_error = ""
        self.screen_error = ""
        self.restart_error = ""
        self.restart_error_until = 0.0  # the message clears itself after a while
        # Changes every time this program starts, which tells the hub a restart has finished.
        self.started = f"{_now_iso()} {secrets.token_hex(3)}"
        # The last dashboard command carried out, kept on disk so a restart can't repeat itself.
        self.done_path = os.path.join(self.cache, "last-command")
        try:
            with open(self.done_path) as f:
                self.done_command = f.read().strip()
        except OSError:
            self.done_command = ""
        self.channel = None         # the encrypted session with the hub
        self.channel_born = 0.0
        # Linking. The link server's threads and the main loop share these.
        self.pair_lock = threading.RLock()
        self.pairing = None         # while a code is on the TV: {"code", "spake", "expires", "tries", "wrong"}
        self.pair_note = ""
        self.wrong_in_a_row = 0
        self.locked_until = 0.0
        self.last_start = -1e9
        self.wake_tv = False
        self.drawn = None           # the message on screen while waiting to be linked
        self.hold_until = 0.0       # keep the "Linked" message up until then
        self._info, self._info_at = {}, -1e9

    def system(self):
        if time.monotonic() - self._info_at > 60:
            self._info, self._info_at = system_info(), time.monotonic()
        return self._info

    # --- being linked (the hub calls these through the link server)

    def pair_info(self):
        return {"lobbytv": "pi", "v": 1, "id": self.identity.id, "name": self.name,
                "port": self.pair_port, "version": VERSION, "linked": bool(self.link),
                "info": self.system()}

    def pair_start(self):
        with self.pair_lock:
            now = time.monotonic()
            if self.link:
                raise Problem(409, "This Pi is already linked to a hub. To link it somewhere else, "
                                   "run  sudo tvctl unlink  on the Pi first.")
            if now < self.locked_until:
                raise Problem(429, "Too many wrong codes. This Pi will take a new Link in "
                                   f"{-(-int(self.locked_until - now) // 60)} min.")
            if now - self.last_start < 2:
                raise Problem(429, "Wait a moment, then click Link again.")
            self.last_start = now
            code = f"{secrets.randbelow(10 ** 6):06d}"
            spake = LinkCode(code)
            self.pairing = {"code": code, "spake": spake, "expires": now + CODE_SECONDS,
                            "tries": CODE_TRIES, "wrong": False}
            self.pair_note = ""
            self.wake_tv = True
            log("showing a link code on the TV")
            return {"id": self.identity.id, "X": _b64(_pad(spake.X))}

    def pair_finish(self, body, hub_ip):
        with self.pair_lock:
            p, now = self.pairing, time.monotonic()
            if not p or now >= p["expires"]:
                self.pairing = None
                raise Problem(410, "The code on the TV has expired. Click Link to get a new one.")
            keys = p["spake"].keys(self.identity.id, _unb64(body.get("Y"), _LEN))
            if not hmac.compare_digest(_unb64(body.get("proof"), 32), keys["hub proof"]):
                return self._wrong_code(p, now)
            self.pairing = None
            self.wrong_in_a_row = 0
        hub = json.loads(ChaCha20Poly1305(keys["encrypt"]).decrypt(_nonce(1), _unb64(body.get("box")), None))
        hub_pub = _unb64(hub["pub"], 32)
        if key_id(hub_pub) != hub["hub"] or not _signed_by(
                hub_pub, _unb64(hub["sig"], 64), keys["hub sign"] + hub["hub"].encode() + hub_pub):
            raise Problem(400, "the hub's identity didn't check out")
        # Where the hub's request came from, then where the hub says it is: with two networks or a
        # router in between, the first isn't always an address this Pi can reach it at.
        link = {"hub": hub["hub"], "pub": _b64(hub_pub), "url": _url(hub_ip, hub["port"]),
                "urls": _hub_urls(hub.get("urls")),
                "name": " ".join(str(hub.get("name") or "the hub").split())[:60],
                "linked": _now_iso(), "confirmed": False}
        _write_json(self.link_path, link)
        with self.pair_lock:
            self.link, self.channel, self.hub_error = link, None, None
            self.hold_until = time.monotonic() + 8
        log(f"linked to the hub '{link['name']}' at {link['url']}")
        try:
            show_message([("Linked", 140, WHITE, True), (f"to {link['name']}", 60, ACCENT, False), ("", 20, MUTED, False),
                          ("This TV now follows its schedule on the dashboard.", 48, MUTED, False)])
        except Exception:
            pass
        sig = self.identity.sign(keys["pi sign"] + self.identity.id.encode() + self.identity.pub)
        me = {"id": self.identity.id, "pub": _b64(self.identity.pub), "sig": _b64(sig), "name": self.name}
        return {"proof": _b64(keys["pi proof"]),
                "box": _b64(ChaCha20Poly1305(keys["encrypt"]).encrypt(_nonce(2), json.dumps(me).encode(), None))}

    def _wrong_code(self, p, now):
        self.wrong_in_a_row += 1
        p["tries"] -= 1
        p["wrong"] = True
        log("someone typed a wrong link code")
        if self.wrong_in_a_row >= LOCK_AFTER:
            self.locked_until, self.wrong_in_a_row, self.pairing = now + LOCK_SECONDS, 0, None
            raise Problem(429, f"Too many wrong codes. This Pi won't link for {LOCK_SECONDS // 60} minutes.", tries=0)
        if p["tries"] <= 0:
            self.pairing = None
            self.pair_note = "That code didn't match. Click Link in the dashboard for a new one."
            raise Problem(403, "That code didn't match, and that was the last try. Click Link for a new code.", tries=0)
        raise Problem(403, f"That code didn't match. {p['tries']} {'try' if p['tries'] == 1 else 'tries'} left.",
                      tries=p["tries"])

    def _waiting_screen(self):
        """What the TV shows while the Pi waits to be linked."""
        now = time.monotonic()
        p = self.pairing
        if p and now < p["expires"]:
            lines = [("Link code", 64, MUTED, False), (f"{p['code'][:3]} {p['code'][3:]}", 300, WHITE, True),
                     ("Type this code into the Lobby TVs dashboard.", 56, WHITE, False)]
            if p["wrong"]:
                lines.append((f"That code didn't match. {p['tries']} {'try' if p['tries'] == 1 else 'tries'} left.",
                              50, WARN, False))
            lines.append((f"It expires in {-(-int(p['expires'] - now) // 60)} min.", 40, MUTED, False))
            return lines
        if p:
            self.pairing = None
            self.pair_note = "The code expired. Click Link in the dashboard for a new one."
        lines = [("Lobby TV", 56, MUTED, False), ("Ready to link", 130, WHITE, True), ("", 10, MUTED, False),
                 ("In the Lobby TVs dashboard, click Link next to", 52, WHITE, False),
                 (self.name, 96, ACCENT, True)]
        if now < self.locked_until:
            lines.append(("Too many wrong codes. Linking is paused for a few minutes.", 46, WARN, False))
        elif self.pair_note:
            lines.append((self.pair_note, 46, WARN, False))
        lines += [("", 10, MUTED, False), (f"{self.system().get('ip') or 'no network yet'}  ·  tvctl {VERSION}", 38, MUTED, False)]
        return lines

    def waiting_step(self):
        if self.wake_tv:
            self.wake_tv = False
            try:
                log(tv_on())
                self.power = "on"
            except Exception as e:
                log(f"couldn't turn the TV on to show the code: {e}")
        with self.pair_lock:
            screen = self._waiting_screen()
        if screen != self.drawn:
            self.drawn = screen
            try:
                show_message(screen)
                self.screen_error = ""
            except Exception as e:
                self.screen_error = f"couldn't draw on the screen: {e}"
                log(self.screen_error)

    def forget_link(self, why=None):
        """Back to waiting to be linked: drop the hub, its schedule and its pictures."""
        with self.pair_lock:
            for path in (self.link_path, self.config_path):
                try:
                    os.remove(path)
                except FileNotFoundError:
                    pass
            for fname in os.listdir(self.images):
                os.remove(os.path.join(self.images, fname))
            self.link, self.channel, self.hub_error = None, None, None
            self.config = {"display": {}, "sets": {}}
            self.picture, self.drawn, self.pair_note = None, None, ""
        if why:
            log(why)

    # --- talking to the hub

    def _post(self, path, body, url=None, timeout=15):
        req = urllib.request.Request((url or self.link["url"]).rstrip("/") + path, data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json", "User-Agent": USER_AGENT})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            _raise_not_linked(e)
            raise

    def _handshake(self, url=None, timeout=15):
        link = self.link
        url = url or link["url"]
        mine = X25519PrivateKey.generate()
        pi_e = _raw(mine.public_key())
        r = self._post("/api/player/hello", {"id": self.identity.id, "e": _b64(pi_e)}, url, timeout)
        try:
            hub_e = _unb64(r["e"], 32)
            keys = _session_keys(mine.exchange(X25519PublicKey.from_public_bytes(hub_e)), pi_e, hub_e)
            inner = json.loads(ChaCha20Poly1305(keys[0]).decrypt(_nonce(1), _unb64(r["box"]), None))
            ok = inner.get("hub") == link["hub"] and _signed_by(
                _unb64(link["pub"], 32), _unb64(inner["sig"], 64),
                b"lobbytv hub v1" + hub_e + pi_e + self.identity.id.encode())
        except (InvalidTag, ValueError, KeyError, TypeError):
            ok = False
        if not ok:
            raise LinkError(f"something at {url} answered, but it couldn't prove it's the hub "
                            "this Pi is linked to")
        sig = self.identity.sign(b"lobbytv pi v1" + pi_e + hub_e + link["hub"].encode())
        box = ChaCha20Poly1305(keys[0]).encrypt(_nonce(2), json.dumps({"sig": _b64(sig)}).encode(), None)
        self._post("/api/player/verify", {"sid": r["sid"], "box": _b64(box)}, url, timeout)
        self.channel, self.channel_born = Channel(keys, r["sid"], pi_side=True), time.monotonic()
        if not link.get("confirmed"):
            link["confirmed"] = True
            _write_json(self.link_path, link)

    def _call(self, op, retry=True):
        """Send one sealed request to the hub; return its (opened) answer."""
        try:
            return self._call_here(op, retry)
        except urllib.error.HTTPError:
            raise
        except OSError:
            if not self._find_hub():
                raise
        return self._call_here(op, retry)

    def _find_hub(self):
        """The hub stopped answering where we reached it: try the other addresses it gave."""
        now = time.monotonic()
        if now < self.next_hunt:
            return False
        self.next_hunt = now + 300  # unreachable addresses take seconds each: not on every sync
        link, here = self.link, self.link["url"]
        for url in _hub_urls(link.get("urls")):
            if url == here:
                continue
            try:
                self._handshake(url, timeout=5)  # proves it's this Pi's hub, wherever it answers
            except (OSError, ValueError, KeyError, TypeError, LinkError, NotLinked):
                continue
            log(f"the hub '{link['name']}' isn't answering at {here}, but it is at {url}: using that from now on")
            link["url"] = url
            _write_json(self.link_path, link)
            self.next_hunt = 0.0
            return True
        return False

    def _call_here(self, op, retry=True):
        if self.channel is None or time.monotonic() - self.channel_born > ROTATE_SECONDS:
            self._handshake()
        ch = self.channel
        ch.n += 1
        n = ch.n
        req = urllib.request.Request(self.link["url"].rstrip("/") + "/api/player/call",
                                     data=n.to_bytes(8, "big") + ch.seal(n, json.dumps(op).encode()),
                                     headers={"Content-Type": "application/octet-stream", "X-Session": ch.sid,
                                              "User-Agent": USER_AGENT})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                data = r.read()
        except urllib.error.HTTPError as e:
            if e.code == 401 and retry:  # the hub restarted, or this session aged out
                self.channel = None
                return self._call_here(op, retry=False)
            _raise_not_linked(e)
            raise
        try:
            return ch.open(n, data)
        except InvalidTag:
            self.channel = None
            raise LinkError("an answer from the hub failed its encryption check (changed on the way?)")

    def sync(self):
        """Report status and fetch the latest config. True if the config changed."""
        error, changed = "", False
        try:
            config = json.loads(self._call({"op": "sync", "status": self.status()}))
            if config.get("unlink"):
                self.forget_link("the hub unlinked this Pi; waiting to be linked again")
                try:
                    tv_off()
                except Exception:
                    pass
                return False
            server_time = config.pop("server_time", None)
            command = config.pop("command", None)
            urls = config.pop("hub_urls", None)
            if urls is not None and _hub_urls(urls) != self.link.get("urls"):
                self.link["urls"] = _hub_urls(urls)
                _write_json(self.link_path, self.link)
            if server_time:
                self.skew = round((datetime.fromisoformat(server_time) - datetime.now()).total_seconds())
            self._download(config)
            if config != self.config:
                _write_json(self.config_path, config)
                self.config, changed = config, True
            st = self.update_state
            if st and st.get("state") == "trying" and st.get("to") == VERSION:
                st["state"] = "done"
                st["log"].append(f"{datetime.now():%H:%M:%S}  tvctl {VERSION} checked in with the hub: done")
                self._save_update(st)
                log(f"{st['action']} to {VERSION} done")
                changed = True
            if command and command.get("id") and command["id"] != self.done_command:
                self._carry_out(command)
        except NotLinked:
            if not self.link.get("confirmed"):
                self.forget_link("the hub didn't keep the link; waiting to be linked again")
                return False
            error = ("the hub doesn't know this Pi anymore. Run  sudo tvctl unlink  on the Pi, "
                     "then link it again from the dashboard")
        except LinkError as e:
            error = str(e)
        except urllib.error.HTTPError as e:
            error = (f"something at {self.link['url']} answered {e.code} {e.reason} instead of the hub "
                     "(a proxy in between? see  sudo tvctl check)")
        except (OSError, ValueError) as e:
            error = f"can't reach the hub at {self.link['url']}: {getattr(e, 'reason', e)}"
        if error != self.hub_error:
            log(error or f"connected to the hub '{self.link['name']}' at {self.link['url']} (encrypted)")
            self.hub_error = error
        return changed

    def _carry_out(self, command):
        # Write it down first: after the restart the hub may still be sending it for a moment,
        # and a Pi that couldn't remember doing it would restart again and again.
        self.done_command = command["id"]
        try:
            with open(self.done_path, "w") as f:
                f.write(self.done_command)
                f.flush()
                os.fsync(f.fileno())
        except OSError as e:
            return self._restart_failed(f"can't save to {self.done_path} ({e.strerror or e})")
        if command.get("action") == "update":
            return self._update(command)
        if command.get("action") == "rollback":
            return self._rollback(command)
        if command.get("action") != "restart":
            return
        log("restarting the Pi, as asked from the dashboard")
        cmd = shlex.split(_settings().get("TV_REBOOT_CMD", "systemctl reboot"))
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
            if r.returncode != 0:
                raise RuntimeError(_tail(r.stdout + r.stderr, 2) or f"exit code {r.returncode}")
            self.restart_error = ""
        except Exception as e:
            self._restart_failed(e)

    # --- updates (see "updates" further down for how they work)

    def _update(self, command):
        to, sha = str(command.get("version", "")), command.get("files")
        state = {"id": command["id"], "action": "update", "from": VERSION, "to": to, "state": "working",
                 "at": _now_iso(), "log": []}
        say = self._updater(state, f"Updating to tvctl {to}")
        lib, old = _lib(), None
        try:
            if not re.fullmatch(r"\d+(\.\d+){1,2}", to) or not isinstance(sha, dict) or set(sha) != set(UPDATE_FILES):
                raise ValueError("the hub's update message didn't make sense")
            say(f"tvctl {VERSION} is installing tvctl {to} from the hub '{self.link['name']}'")
            files = {}
            for name in UPDATE_FILES:
                say(f"downloading {name} over the encrypted link")
                data = self._call({"op": "update-file", "name": name})
                if hashlib.sha256(data).hexdigest() != sha[name]:
                    raise ValueError(f"{name} didn't match its checksum")
                files[name] = data
            _check_bundle(files, to)
            stage = os.path.join(self.cache, "update")
            shutil.rmtree(stage, ignore_errors=True)
            os.makedirs(stage)
            for name, data in files.items():
                with open(os.path.join(stage, name), "wb") as f:
                    f.write(data)
            say("checking that the new version starts")
            _selftest(os.path.join(stage, "tvctl.py"), "player", to)
            say(f"keeping tvctl {VERSION} in {os.path.join(lib, 'previous')}, to roll back to")
            old = _read_files(lib)
            _install(lib, files)
            self.previous = VERSION
            state["state"] = "trying"
            say(f"installed. Restarting on tvctl {to}: if it doesn't check in with the hub within "
                f"{GUARD_SECONDS // 60} minutes, this Pi goes back to tvctl {VERSION} by itself")
            self._start_guard(lib, command["id"])
            self._restart_self()
        except Exception as e:
            if old:  # installed, but couldn't start on it: put the old version back
                try:
                    _install(lib, old, keep_previous=False)
                except OSError:
                    pass
            self._update_failed(state, e)

    def _rollback(self, command):
        lib = _lib()
        files = _read_files(os.path.join(lib, "previous"))
        to = _version_of(files.get("tvctl.py", b""))
        state = {"id": command["id"], "action": "rollback", "from": VERSION, "to": to, "state": "working",
                 "at": _now_iso(), "log": []}
        say = self._updater(state, f"Rolling back to tvctl {to}")
        try:
            if not to:
                raise ValueError("there's no earlier version saved on this Pi")
            _check_bundle(files, to)
            say(f"going back from tvctl {VERSION} to tvctl {to}")
            _install(lib, files, keep_previous=False)
            state["state"] = "trying"
            say(f"restarting on tvctl {to}")
            self._restart_self()
        except Exception as e:
            self._update_failed(state, e)

    def _updater(self, state, title):
        """say(text): log a step of an update, on the dashboard and on the TV."""
        def say(text):
            log(f"{state['action']}: {text}")
            state["log"].append(f"{datetime.now():%H:%M:%S}  {text}")
            self._save_update(state)
            self._show_update(title, state["log"], ACCENT)
            self._report()
        return say

    def _report(self):
        """Tell the hub how things stand right now, so the dashboard follows an update as it goes."""
        try:
            self._call({"op": "sync", "status": self.status()})
        except Exception:
            pass

    def _save_update(self, state):
        state["log"] = state["log"][-60:]
        self.update_state = state
        try:
            _write_json(self.update_path, state)
        except OSError as e:
            log(f"can't save {self.update_path}: {e}")

    def _show_update(self, title, lines, colour, note=""):
        self.picture = None  # draw the pictures again afterwards
        try:
            show_log(title, lines, colour, note)
        except Exception as e:
            log(f"couldn't show the update on the screen: {e}")

    def _update_failed(self, state, why):
        state["state"] = "failed"
        state["shown"] = True
        state["log"].append(f"{datetime.now():%H:%M:%S}  FAILED: {why}")
        self._save_update(state)
        log(f"{state['action']} failed: {why}")
        self._show_update_problem(state)
        self._report()

    def _show_update_problem(self, state):
        what = "Roll back" if state.get("action") == "rollback" else "Update"
        title = (f"{what} failed: still on tvctl {VERSION}" if state.get("state") == "failed" else
                 f"Update rolled back: back on tvctl {VERSION}")
        self._show_update(title, state.get("log", []), WARN,
                          f"The pictures come back in {UPDATE_SHOW_SECONDS // 60} minutes. This log is on the dashboard too.")
        self.hold_until = time.monotonic() + UPDATE_SHOW_SECONDS

    def _after_update(self):
        """Just started: if that was after an update or roll back, carry on with it."""
        st = self.update_state
        if not st:
            return
        if st.get("state") == "trying" and st.get("to") != VERSION:
            st["state"] = "failed"
            st["log"].append(f"{datetime.now():%H:%M:%S}  FAILED: after the restart this Pi is still on tvctl {VERSION}")
            self._save_update(st)
        if st.get("state") == "trying":
            log(f"running tvctl {VERSION} after the {st.get('action')}: checking in with the hub")
        elif st.get("state") in ("failed", "rolled back") and not st.get("shown"):
            st["shown"] = True
            self._save_update(st)
            self._show_update_problem(st)

    def _start_guard(self, lib, uid):
        """In GUARD_SECONDS, systemd runs the version this Pi is leaving: if the new one hasn't
        checked in with the hub by then (it won't start, or can't reach the hub), it goes back."""
        if not shutil.which("systemd-run"):
            log("no systemd-run here, so no going back by itself if the new version fails")
            return
        subprocess.run(["systemd-run", "--quiet", "--collect", f"--unit=tvctl-update-guard-{uid}",
                        f"--on-active={GUARD_SECONDS}", sys.executable, os.path.join(lib, "previous", "tvctl.py"),
                        "update-guard", lib, self.cache, uid], check=True, capture_output=True, timeout=30)

    def _restart_self(self):
        """Start again as the newly installed program, in the same process (the service carries on)."""
        sys.stdout.flush()
        os.execv(sys.executable, [sys.executable, os.path.join(_lib(), "tvctl.py"), "player"])

    def _restart_failed(self, why):
        self.restart_error = f"couldn't restart: {why}"
        self.restart_error_until = time.monotonic() + 600
        log(self.restart_error)

    def _download(self, config):
        wanted = {p["id"] for s in config.get("sets", {}).values() for p in s.get("pictures", [])
                  if ID_RE.fullmatch(p.get("id", ""))}
        for pid in sorted(wanted):
            path = os.path.join(self.images, pid + ".jpg")
            if not os.path.exists(path):
                data = self._call({"op": "picture", "id": pid})
                with open(path + ".part", "wb") as f:
                    f.write(data)
                os.replace(path + ".part", path)
        for fname in os.listdir(self.images):
            if fname.split(".")[0] not in wanted:
                os.remove(os.path.join(self.images, fname))

    def status(self):
        power, sets, mode, until, _ = self.wanted
        if self.restart_error and time.monotonic() > self.restart_error_until:
            self.restart_error = ""
        problem = self.restart_error or self.cec_error or self.screen_error
        return {"tv": self.tv, "wanted": power, "mode": mode, "sets": sets,
                "until": until.isoformat(timespec="minutes") if until else None,
                "picture": self.picture if self.picture not in (None, "blank") else None,
                "problem": problem, "skew": self.skew, "clock": _now_iso(), "version": VERSION,
                "started": self.started, "done_command": self.done_command, "system": self.system(),
                "can_update": True, "previous": self.previous, "update": _update_summary(self.update_state)}

    # --- deciding and doing

    def desired(self, now):
        """(power, set ids, mode, until, override id) for this moment."""
        d = self.config.get("display") or {}
        schedule = d.get("schedule") or []
        ov = d.get("override")
        if ov:
            until = datetime.fromisoformat(ov["until"]) if ov.get("until") else None
            if until is None or now < until:
                return ov["power"], ov.get("sets") or [], "manual", until, ov.get("id")
        active = active_blocks(schedule, now)
        sets = _unique(s for b in active for s in b["sets"])
        return ("on" if active else "off"), sets, "schedule", next_change(schedule, now), None

    def _playlist(self, set_ids, today):
        items = []
        for sid in set_ids:
            s = self.config.get("sets", {}).get(sid)
            for p in (s or {}).get("pictures", []):
                if p.get("start") and today < p["start"] or p.get("end") and today > p["end"]:
                    continue
                if os.path.exists(os.path.join(self.images, p["id"] + ".jpg")):
                    items.append((p["id"], s.get("seconds", 10)))
        return items

    def step(self):
        now, mono = datetime.now(), time.monotonic()
        power, sets, _, _, override_id = self.wanted = self.desired(now)
        if mono < self.hold_until:  # the "Linked" message is still up
            return
        if override_id != self.override_id:  # a new "on now" / "off now" always gets sent
            self.override_id, self.power, self.power_retry = override_id, None, 0.0
        if power != self.power and mono >= self.power_retry:
            try:
                log(tv_on() if power == "on" else tv_off())
                self.power, self.cec_error = power, ""
                self.tv_checked = mono - TV_CHECK_SECONDS + 15  # see what the TV says soon
            except Exception as e:
                self.cec_error = f"couldn't turn the TV {power}: {e}"
                self.power_retry = mono + 60
                log(self.cec_error)
        try:
            self._draw(power, sets, now, mono)
            self.screen_error = ""
        except Exception as e:
            self.screen_error = f"couldn't draw on the screen: {e}"
            self.next_slide = mono + 10
            log(self.screen_error)
        if mono - self.tv_checked >= TV_CHECK_SECONDS:
            self.tv_checked = mono
            try:
                self.tv = tv_status()
            except Exception:
                self.tv = "unknown"

    def _draw(self, power, sets, now, mono):
        items = self._playlist(sets, now.date().isoformat()) if power == "on" else []
        if not items:
            if self.picture != "blank":
                blank_screen()
                self.picture = "blank"
            return
        ids = [pid for pid, _ in items]
        if self.picture in ids and mono < self.next_slide:
            return
        i = (ids.index(self.picture) + 1) % len(ids) if self.picture in ids else 0
        pid, seconds = items[i]
        if pid != self.picture:
            self.picture = pid  # set first, so a broken picture gets skipped next time
            show_picture(os.path.join(self.images, pid + ".jpg"))
        self.next_slide = mono + seconds

    # --- running

    def start_background(self):
        """The link server, announcing ourselves while unlinked, and listening for the hub's beacon."""
        try:
            server = _PairServer(("", self.pair_port), PairHandler)
            server.player = self
            threading.Thread(target=server.serve_forever, daemon=True).start()
        except OSError as e:
            log(f"can't take link requests on TCP port {self.pair_port}: {e}")
        threading.Thread(target=self._announce, daemon=True).start()
        threading.Thread(target=self._follow_hub, daemon=True).start()

    def _announce(self):
        sock = _udp_sender()
        while True:
            if not self.link:
                message = json.dumps(self.pair_info(), separators=(",", ":")).encode()
                for target in self.announce_to:
                    try:
                        sock.sendto(message, target)
                    except OSError:
                        pass  # no network yet
            time.sleep(ANNOUNCE_SECONDS)

    def _follow_hub(self):
        """If the hub's address changes, its beacon tells us where it went."""
        try:
            sock = _udp_listener(self.beacon_port)
        except OSError as e:
            log(f"can't listen for the hub's beacon on UDP port {self.beacon_port}: {e}")
            return
        while True:
            try:
                data, (ip, _) = sock.recvfrom(2048)
                msg, link = json.loads(data), self.link
                # Only when the hub can't be reached; the handshake checks it's the real hub anyway.
                if not link or not self.hub_error or msg.get("lobbytv") != "hub" or msg.get("id") != link["hub"]:
                    continue
                url = f"http://{ip}:{int(msg['port'])}"
                if url != link["url"]:
                    log(f"the hub's address changed: {link['url']} -> {url}")
                    link["url"] = url
                    _write_json(self.link_path, link)
                    self.channel = None
            except (ValueError, KeyError, TypeError, AttributeError):
                continue
            except OSError:
                time.sleep(1)

    def run(self):
        log(f"tvctl {VERSION} player '{self.name}', id {self.identity.id}")
        _console_mode(graphics=True)
        try:
            cec_register()
        except Exception as e:
            log(f"CEC not ready yet (will retry): {e}")
        signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
        self._after_update()
        if not self.link:
            log("not linked yet: waiting for the hub's Link request")
        self.start_background()
        next_sync = 0.0
        try:
            while True:
                if self.link:
                    if time.monotonic() >= next_sync:
                        changed = self.sync()
                        # After a change, report back right away so the dashboard catches up.
                        next_sync = time.monotonic() + (1 if changed else SYNC_SECONDS)
                    if self.link:
                        self.step()
                else:
                    self.waiting_step()
                    next_sync = 0.0
                time.sleep(1)
        finally:
            _console_mode(graphics=False)

    def check(self):
        if not self.link:
            log(f"Not linked yet. In the dashboard, '{self.name}' is listed under Nearby Pis: "
                "click Link and type the code shown on the TV.")
            return 1
        try:
            reply = json.loads(self._call({"op": "ping"}))
        except NotLinked:
            log("Problem: the hub doesn't know this Pi anymore. Run  sudo tvctl unlink, "
                "then link it again from the dashboard.")
            return 1
        except LinkError as e:
            log(f"Problem: {e}")
            return 1
        except urllib.error.HTTPError as e:
            log(f"Problem: something at {self.link['url']} answered {e.code} {e.reason} instead of the hub. If that "
                "address goes through a proxy such as Cloudflare or nginx, it has to pass everything under /api/player/ "
                "on to the hub. Or use the hub's own address on your network:  sudo tvctl set-hub ADDRESS")
            return 1
        except (OSError, ValueError) as e:
            log(f"Problem: can't reach the hub at {self.link['url']}: {getattr(e, 'reason', e)}")
            return 1
        log(f"OK: linked to the hub '{self.link['name']}' at {self.link['url']}, and on its dashboard "
            f"as '{reply.get('label')}'. The connection is end-to-end encrypted.")
        return 0

    def set_hub(self, address):
        """`tvctl set-hub ADDRESS`: the hub moved. Check it's this Pi's hub there, then use it."""
        if not self.link:
            log("This Pi isn't linked yet, so there's no hub to move: link it from the dashboard.")
            return 1
        # A bare address is the hub's own (port 8080, or the port it had); a whole URL is used as
        # it is, for a hub behind a proxy such as https://tv.example.org (the link is end-to-end
        # encrypted, so a proxy only ever passes along sealed messages).
        whole = "://" in address
        try:
            parts = urllib.parse.urlsplit(address if whole else "http://" + address)
            host, scheme, path = parts.hostname, parts.scheme, parts.path.rstrip("/")
            port = parts.port or (None if whole else urllib.parse.urlsplit(self.link["url"]).port or 8080)
        except ValueError:
            host = scheme = None
        if not host or scheme not in ("http", "https"):
            log(f"'{address}' isn't a hub address like 192.168.1.20, http://192.168.1.20:8080 or https://tv.example.org")
            return 1
        url = f"{scheme}://{f'[{host}]' if ':' in host else host}{f':{port}' if port else ''}{path}"
        try:
            self._handshake(url)
        except LinkError:
            log(f"Something answered at {url}, but it isn't the hub this Pi is linked to "
                f"('{self.link['name']}'). If it's a new hub, run  sudo tvctl unlink  on this Pi, "
                "then link it from that hub's dashboard.")
            return 1
        except NotLinked:
            log(f"The hub at {url} doesn't know this Pi anymore. Run  sudo tvctl unlink, "
                "then link it again from the dashboard.")
            return 1
        except (OSError, ValueError, KeyError, TypeError) as e:
            log(f"Problem: no hub answered at {url}: {getattr(e, 'reason', e)}")
            return 1
        self.link["url"] = url
        _write_json(self.link_path, self.link)
        log(f"OK: this Pi now reaches the hub '{self.link['name']}' at {url}.")
        return 0

    def unlink(self):
        """`tvctl unlink`: tell the hub if it can be reached, then forget it."""
        if not self.link:
            log("This Pi isn't linked to a hub.")
            return
        try:
            self._call({"op": "unlink"})
            log(f"Told the hub '{self.link['name']}' this Pi is leaving.")
        except Exception as e:
            log(f"Couldn't tell the hub ({e}); unlinking anyway.")
        self.forget_link()
        log("Unlinked. The Pi now waits to be linked again: it shows up under Nearby Pis on the dashboard.")


class _PairServer(ThreadingHTTPServer):
    allow_reuse_address = os.name != "nt"
    daemon_threads = True
    player = None


class PairHandler(BaseHTTPRequestHandler):
    """The Pi's link server: the hub asks here to link (only while the Pi isn't linked)."""
    server_version = "tvctl-pi"

    def log_message(self, *args):
        pass

    def do_GET(self):
        self._handle()

    def do_POST(self):
        self._handle()

    def _handle(self):
        player = self.server.player
        try:
            path = urllib.parse.urlsplit(self.path).path
            if path == "/pair/info" and self.command == "GET":
                return self._json(player.pair_info())
            if self.command != "POST" or path not in ("/pair/start", "/pair/finish"):
                raise Problem(404, "not found")
            length = int(self.headers.get("Content-Length") or 0)
            if length > 16384:
                raise Problem(413, "too big")
            body = json.loads(self.rfile.read(length) or b"{}")
            if not isinstance(body, dict):
                raise Problem(400, "expected a JSON object")
            if path == "/pair/start":
                return self._json(player.pair_start())
            ip = self.client_address[0]
            return self._json(player.pair_finish(body, ip[7:] if ip.startswith("::ffff:") else ip))
        except Problem as p:
            self._json({"error": p.message, **p.extra}, p.code)
        except (ValueError, KeyError, TypeError, InvalidTag) as e:
            self._json({"error": f"bad link request: {e or e.__class__.__name__}"}, 400)
        except Exception as e:
            log(f"link server error: {e!r}")
            self._json({"error": str(e) or e.__class__.__name__}, 500)

    def _json(self, obj, code=200):
        data = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


# ---------------------------------------------------------------- hub (one Pi or computer)

class Problem(Exception):
    def __init__(self, code, message, **extra):
        super().__init__(message)
        self.code, self.message, self.extra = code, message, extra


def _clean_text(value, what, default=None):
    text = " ".join(str(value or "").split())[:120]
    if not text:
        if default is not None:
            return default
        raise Problem(400, f"Please give {what}.")
    return text


def _clean_date(value):
    value = str(value or "").strip()
    if value and not DATE_RE.fullmatch(value):
        raise Problem(400, "Dates must look like 2026-12-24.")
    return value


def _check_dates(start, end):
    if start and end and start > end:
        raise Problem(400, 'The "from" date is after the "until" date.')


class Hub:
    def __init__(self, data_dir, password, port=8080):
        self.password = password
        self.port = port
        self.name = os.environ.get("TV_HUB_NAME") or socket.gethostname().split(".")[0]
        self.pictures_dir = os.path.join(data_dir, "pictures")
        self.thumbs_dir = os.path.join(data_dir, "thumbs")
        os.makedirs(self.pictures_dir, exist_ok=True)
        os.makedirs(self.thumbs_dir, exist_ok=True)
        self.path = os.path.join(data_dir, "hub.json")
        self.data = _read_json(self.path, None) or {"sets": {}, "displays": {}}
        self.data.setdefault("pairings", {})  # Pi id -> {"pub", "display", "hostname", "linked"}
        self.data.setdefault("revoked", {})   # Pi id -> {"pub", "at"}: removed, still to be told
        cutoff = (datetime.now() - timedelta(days=90)).isoformat()
        self.data["revoked"] = {k: v for k, v in self.data["revoked"].items() if v["at"] > cutoff}
        self.identity = Identity(os.path.join(data_dir, "identity.key"))
        self.lock = threading.RLock()
        self.status = {}    # display name -> {"seen", "ip", "status"}; memory only
        self.restarts = {}  # display name -> {"id", "before", "at", "done"}; memory only
        self.sessions = {}  # session id -> encrypted session with a Pi; memory only
        self.nearby = {}    # Pi id -> a Pi announcing it wants linking; memory only
        self.linking = {}   # Pi id -> a link in progress (code on its TV); memory only
        self.ips, self.ips_at = [], 0.0
        self.pi_updates = {}  # display name -> an update or roll back to send its Pi; memory only
        self.data_dir = data_dir
        self.own = None       # this hub's own program, which the Pis get when they update
        self.lib = HERE       # where the hub's program is installed: what its updates replace
        secret_path = os.path.join(data_dir, "secret")
        if not os.path.exists(secret_path):
            with open(secret_path, "w") as f:
                f.write(secrets.token_hex(32))
        with open(secret_path) as f:
            secret = f.read().strip()
        self.session_key = hashlib.sha256((secret + "\n" + password).encode()).digest()

    def save(self):
        _write_json(self.path, self.data)

    # --- who may do what

    def password_ok(self, attempt):
        return not self.password or hmac.compare_digest(attempt.encode(), self.password.encode())

    def new_session(self):
        expires = str(int(time.time()) + SESSION_DAYS * 86400)
        return expires + "." + hmac.new(self.session_key, expires.encode(), "sha256").hexdigest()

    def session_ok(self, value):
        if not self.password:
            return True
        expires, _, sig = (value or "").partition(".")
        good = hmac.new(self.session_key, expires.encode(), "sha256").hexdigest()
        return hmac.compare_digest(sig.encode(), good.encode()) and expires.isdigit() \
            and int(expires) > time.time()

    # --- files

    def picture_path(self, pid):
        return os.path.join(self.pictures_dir, pid + ".jpg")

    def thumb_path(self, pid):
        return os.path.join(self.thumbs_dir, pid + ".jpg")

    def _remove_files(self, pid):
        for path in (self.picture_path(pid), self.thumb_path(pid)):
            try:
                os.remove(path)
            except FileNotFoundError:
                pass

    # --- where Pis can reach the hub

    def saw_browser(self, host_header, forwarded_proto=""):
        """Remember the address people open the dashboard at: the Pis can likely reach it too.
        Through a proxy that says it took HTTPS (X-Forwarded-Proto), that's https://NAME."""
        try:
            host = urllib.parse.urlsplit("//" + str(host_header or "")[:200]).hostname or ""
        except ValueError:
            return
        if not re.fullmatch(r"[a-z0-9.\-]+|[0-9a-f:.]+", host) or host in ("localhost", "::1", "0.0.0.0") \
                or host.endswith(".localhost") or host.startswith("127."):
            return
        if str(forwarded_proto).split(",")[0].strip().lower() == "https":
            url = f"https://[{host}]" if ":" in host else f"https://{host}"
        else:
            url = _url(host, self.port)
        if url != self.data.get("browser_url"):
            with self.lock:
                self.data["browser_url"] = url
                self.save()

    def addresses(self):
        """Where Pis can reach this hub, best guess first. A Pi checks the hub's key wherever it connects."""
        now = time.monotonic()
        if now - self.ips_at > 60 or not self.ips_at:
            self.ips, self.ips_at = _own_ips(), now
        browser = self.data.get("browser_url")
        return _unique(([browser] if browser else []) + [_url(ip, self.port) for ip in self.ips])[:5]

    # --- finding and linking Pis

    def saw_pi(self, msg, ip, manual=False):
        """A Pi announced itself (or answered "Add by IP address")."""
        pid, name = msg.get("id"), msg.get("name")
        if msg.get("lobbytv") != "pi" or not isinstance(pid, str) or not re.fullmatch(r"[0-9a-f]{16}", pid) \
                or not isinstance(name, str) or not NAME_RE.fullmatch(name):
            return None
        port = int(msg.get("port", PAIR_PORT))
        if not 0 < port < 65536:
            return None
        with self.lock:
            if pid not in self.nearby and len(self.nearby) >= 200:
                del self.nearby[min(self.nearby, key=lambda k: self.nearby[k]["seen"])]
            self.nearby[pid] = {"name": name, "ip": ip, "port": port, "seen": time.time(),
                                "version": str(msg.get("version", ""))[:12], "info": _clean_info(msg.get("info")),
                                "linked": bool(msg.get("linked")),
                                # a Pi added by IP doesn't announce itself, so keep it listed for a while
                                "keep": 600 if manual else NEARBY_SECONDS}
        return pid

    def _ask_pi(self, ip, port, path, body=None):
        host = f"[{ip}]" if ":" in ip else ip
        req = urllib.request.Request(f"http://{host}:{port}{path}",
                                     data=None if body is None else json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:  # a Pi Zero takes a second or two
                return json.load(r)
        except urllib.error.HTTPError as e:
            try:
                err = json.load(e)
            except ValueError:
                err = {}
            extra = {"tries": err["tries"]} if isinstance(err.get("tries"), int) else {}
            raise Problem(e.code if e.code in (403, 409, 410, 429) else 502,
                          err.get("error") or f"The Pi answered {e.code}.", **extra)
        except (OSError, ValueError) as e:
            raise Problem(502, f"Couldn't reach the Pi at {ip}: {getattr(e, 'reason', e)}")

    def add_by_ip(self, body):
        ip = str(body.get("ip", "")).strip()
        try:
            socket.inet_aton(ip)
            if ip.count(".") != 3:
                raise OSError
        except OSError:
            raise Problem(400, "Type the Pi's IP address, like 192.168.1.42.")
        info = self._ask_pi(ip, PAIR_PORT, "/pair/info")
        if info.get("linked"):
            mine = info.get("id") in self.data["pairings"]
            raise Problem(409, "That Pi is already linked to this hub." if mine else
                          "That Pi is already linked to a hub. To link it here, run  sudo tvctl unlink  on it first.")
        pid = self.saw_pi(info, ip, manual=True)
        if not pid:
            raise Problem(502, "Something answered at that address, but it isn't a Lobby TV Pi.")
        return {"id": pid}

    def link_start(self, pid):
        with self.lock:
            n = self.nearby.get(pid)
        if not n:
            raise Problem(404, "That Pi isn't nearby anymore. Check that it's on, then refresh.")
        r = self._ask_pi(n["ip"], n["port"], "/pair/start", {})
        if r.get("id") != pid:
            raise Problem(502, "A different Pi answered at that address. Refresh and try again.")
        with self.lock:
            self.linking[pid] = {"X": _unb64(r["X"], _LEN), "ip": n["ip"], "port": n["port"],
                                 "name": n["name"], "at": time.time()}
        return {"ok": True}

    def link_finish(self, pid, body):
        code = re.sub(r"\D", "", str(body.get("code", "")))
        if len(code) != 6:
            raise Problem(400, "The code has 6 digits.")
        with self.lock:
            lk = self.linking.get(pid)
        if not lk or time.time() - lk["at"] > CODE_SECONDS:
            raise Problem(410, "The code has expired. Click Link to get a new one.")
        Y, keys = link_as_hub(code, pid, lk["X"])
        sig = self.identity.sign(keys["hub sign"] + self.identity.id.encode() + self.identity.pub)
        me = {"hub": self.identity.id, "pub": _b64(self.identity.pub), "sig": _b64(sig),
              "name": self.name, "port": self.port, "urls": self.addresses()}
        box = ChaCha20Poly1305(keys["encrypt"]).encrypt(_nonce(1), json.dumps(me).encode(), None)
        try:
            r = self._ask_pi(lk["ip"], lk["port"], "/pair/finish",
                             {"Y": _b64(Y), "proof": _b64(keys["hub proof"]), "box": _b64(box)})
        except Problem as p:
            if p.code in (410, 429) or p.extra.get("tries") == 0:
                with self.lock:
                    self.linking.pop(pid, None)
            raise
        try:
            if not hmac.compare_digest(_unb64(r["proof"], 32), keys["pi proof"]):
                raise ValueError("proof")
            pi = json.loads(ChaCha20Poly1305(keys["encrypt"]).decrypt(_nonce(2), _unb64(r["box"]), None))
            pi_pub = _unb64(pi["pub"], 32)
            if pi["id"] != pid or key_id(pi_pub) != pid or not _signed_by(
                    pi_pub, _unb64(pi["sig"], 64), keys["pi sign"] + pid.encode() + pi_pub):
                raise ValueError("identity")
        except (ValueError, KeyError, TypeError, InvalidTag):
            raise Problem(502, "The Pi's answer didn't check out, so it wasn't linked. Click Link to try again.")
        hostname = pi.get("name") if isinstance(pi.get("name"), str) and NAME_RE.fullmatch(pi["name"]) else lk["name"]
        with self.lock:
            self.linking.pop(pid, None)
            self.nearby.pop(pid, None)
            name = self._display_for(pid, hostname)
            self.data["pairings"][pid] = {"pub": _b64(pi_pub), "display": name, "hostname": hostname,
                                          "linked": _now_iso()}
            self.data["revoked"].pop(pid, None)
            for sid in [s for s, v in self.sessions.items() if v["pi"] == pid]:
                del self.sessions[sid]
            self.save()
        log(f"linked the Pi {hostname} (id {pid}) as the TV '{name}'")
        return {"ok": True, "name": name}

    def _display_for(self, pid, hostname):
        """The TV a newly linked Pi drives: its old one, an unlinked one with its name, or a new one."""
        displays, pairings = self.data["displays"], self.data["pairings"]
        for name, d in displays.items():
            if d.get("pi") == pid:
                return name
        name, n = hostname, 2
        while name in displays and displays[name].get("pi") in pairings:
            name, n = f"{hostname[:58]}-{n}", n + 1
        d = displays.setdefault(name, {"label": name, "schedule": [], "override": None})
        d["pi"] = pid
        return name

    # --- the encrypted link with each Pi

    def hello(self, body):
        pid, pi_e = body.get("id"), _unb64(body.get("e"), 32)
        with self.lock:
            known = self.data["pairings"].get(pid) or self.data["revoked"].get(pid)
        if not isinstance(pid, str) or not known:
            raise Problem(403, "This Pi isn't linked to this hub.", reason="not-linked")
        mine = X25519PrivateKey.generate()
        hub_e = _raw(mine.public_key())
        keys = _session_keys(mine.exchange(X25519PublicKey.from_public_bytes(pi_e)), pi_e, hub_e)
        sig = self.identity.sign(b"lobbytv hub v1" + hub_e + pi_e + pid.encode())
        box = ChaCha20Poly1305(keys[0]).encrypt(
            _nonce(1), json.dumps({"hub": self.identity.id, "sig": _b64(sig)}).encode(), None)
        sid, now = secrets.token_hex(16), time.time()
        with self.lock:
            for s, v in list(self.sessions.items()):
                if now - v["used"] > 900:
                    del self.sessions[s]
            mine_too = sorted((v["used"], s) for s, v in self.sessions.items() if v["pi"] == pid)
            for _, s in mine_too[:-2]:  # a Pi only needs its newest session or two
                del self.sessions[s]
            self.sessions[sid] = {"pi": pid, "keys": keys, "pi_e": pi_e, "hub_e": hub_e,
                                  "verified": False, "used": now, "n": 0}
        return {"sid": sid, "e": _b64(hub_e), "box": _b64(box)}

    def verify(self, body):
        with self.lock:
            s = self.sessions.get(str(body.get("sid")))
            known = s and (self.data["pairings"].get(s["pi"]) or self.data["revoked"].get(s["pi"]))
        if not s or not known:
            raise Problem(401, "unknown session")
        try:
            inner = json.loads(ChaCha20Poly1305(s["keys"][0]).decrypt(_nonce(2), _unb64(body.get("box")), None))
            ok = _signed_by(_unb64(known["pub"], 32), _unb64(inner["sig"], 64),
                            b"lobbytv pi v1" + s["pi_e"] + s["hub_e"] + self.identity.id.encode())
        except (InvalidTag, ValueError, KeyError, TypeError):
            ok = False
        if not ok:
            raise Problem(403, "That isn't the Pi it claims to be.")
        with self.lock:
            s["channel"], s["verified"] = Channel(s["keys"], body["sid"], pi_side=False), True
        return {"ok": True}

    def call(self, sid, raw, ip):
        """One sealed request from a Pi: open it, answer it, seal the answer."""
        with self.lock:
            s = self.sessions.get(sid)
            if not s or not s["verified"] or len(raw) < 8:
                raise Problem(401, "unknown session")
            n = int.from_bytes(raw[:8], "big")
            if n <= s["n"]:
                raise Problem(401, "message number used before")
            try:
                op = json.loads(s["channel"].open(n, raw[8:]))
            except InvalidTag:
                raise Problem(400, "a message failed its encryption check")
            s["n"], s["used"] = n, time.time()
            pid = s["pi"]
            pairing = self.data["pairings"].get(pid)
            revoked = pid in self.data["revoked"]
        what = op.get("op")
        if not pairing and revoked:  # removed from the dashboard: tell it, now that it has proved who it is
            log(f"telling the Pi {pid} it has been unlinked")
            answer = {"unlink": True}
        elif not pairing:
            raise Problem(403, "This Pi isn't linked to this hub.", reason="not-linked")
        elif what == "sync":
            answer = self.sync(pid, op.get("status"), ip)
        elif what == "update-file" and op.get("name") in UPDATE_FILES:
            return s["channel"].seal(n, self._own_files()["files"][op["name"]])
        elif what == "picture" and ID_RE.fullmatch(str(op.get("id"))):
            try:
                with open(self.picture_path(op["id"]), "rb") as f:
                    return s["channel"].seal(n, f.read())
            except FileNotFoundError:
                raise Problem(404, "no such picture")
        elif what == "ping":
            with self.lock:
                answer = {"ok": True, "label": self.data["displays"].get(pairing["display"], {}).get("label")}
        elif what == "unlink":  # `tvctl unlink` on the Pi; its TV keeps its schedule for next time
            with self.lock:
                self.data["pairings"].pop(pid, None)
                d = self.data["displays"].get(pairing["display"])
                if d and d.get("pi") == pid:
                    del d["pi"]
                self.save()
            log(f"the Pi {pairing['hostname']} unlinked itself")
            answer = {"ok": True}
        else:
            raise Problem(400, "unknown request")
        return s["channel"].seal(n, json.dumps(answer).encode())

    # --- players

    def sync(self, pid, status, ip):
        urls = self.addresses()
        with self.lock:
            displays = self.data["displays"]
            pairing = self.data["pairings"][pid]
            name = pairing["display"]
            if name not in displays or displays[name].get("pi") != pid:
                name = pairing["display"] = self._display_for(pid, pairing["hostname"])
                self.save()
            status = status if isinstance(status, dict) else {}
            status["system"] = _clean_info(status.get("system"))
            self.status[name] = {"seen": time.time(), "ip": ip, "status": status}
            d = displays[name]
            ids = [s for b in d["schedule"] for s in b["sets"]] + ((d.get("override") or {}).get("sets") or [])
            sets = {}
            for sid in _unique(ids):
                s = self.data["sets"].get(sid)
                if s:
                    sets[sid] = {"name": s["name"], "seconds": s["seconds"], "pictures": [
                        {"id": p["id"], "start": p["start"], "end": p["end"]} for p in s["pictures"]]}
            reply = {"display": {"label": d["label"], "schedule": d["schedule"],
                                 "override": d.get("override")},
                     "sets": sets, "server_time": _now_iso(), "hub_urls": urls}
            restart = self._restart(name, time.time())
            if restart and restart["phase"] == "restarting" \
                    and self.status[name]["status"].get("done_command") != restart["id"]:
                reply["command"] = {"id": restart["id"], "action": "restart"}
            u = self.pi_updates.get(name)
            if u and (self.status[name]["status"].get("done_command") == u["id"] or time.time() - u["at"] > 600):
                del self.pi_updates[name]  # it has it (or never came for it)
            elif u and "command" not in reply:
                reply["command"] = {k: v for k, v in u.items() if k != "at"}
            return reply

    # --- restarting a Pi from the dashboard

    def request_restart(self, name):
        with self.lock:
            self._display(name)
            st = self.status.get(name) or {}
            seen = st.get("seen")
            if not (seen and time.time() - seen < ONLINE_SECONDS):
                raise Problem(409, "That Pi is offline, so it can't get the message. If it's stuck, "
                                   "unplug its power for a few seconds and plug it back in.")
            started = (st.get("status") or {}).get("started")
            if not started:
                raise Problem(409, "That Pi has an older version that can't restart from here. "
                                   "Update it first (see the README), or unplug its power for a few seconds.")
            self.restarts[name] = {"id": secrets.token_hex(4), "before": started, "at": time.time()}
            log(f"restart asked for {name}")
        return {"ok": True}

    def _restart(self, name, now):
        """Where a requested restart stands: restarting, done or failed (None if there's nothing to show)."""
        r = self.restarts.get(name)
        if not r:
            return None
        st = (self.status.get(name) or {}).get("status") or {}
        if not r.get("done") and st.get("started") and st["started"] != r["before"]:
            r["done"] = now
            log(f"{name} is back after its restart")
        if r.get("done"):
            phase = "done"
            keep = now - r["done"] < 180
        elif st.get("done_command") == r["id"] and str(st.get("problem", "")).startswith("couldn't restart"):
            phase = "failed"
            keep = now - r["at"] < 600
        elif now - r["at"] > RESTART_GIVE_UP:
            phase = "failed"
            keep = now - r["at"] < 600
        else:
            phase, keep = "restarting", True
        if not keep:
            del self.restarts[name]
            return None
        return {"id": r["id"], "phase": phase,
                "at": datetime.fromtimestamp(r["at"]).astimezone().isoformat(timespec="seconds")}

    # --- what the dashboard sees

    def state(self):
        with self.lock:
            now = time.time()
            displays = []
            for name, d in self.data["displays"].items():
                st = self.status.get(name, {})
                seen = st.get("seen")
                restart = self._restart(name, now)
                displays.append({
                    "name": name, "label": d["label"], "schedule": d["schedule"],
                    "override": d.get("override"), "ip": st.get("ip"),
                    "online": bool(seen and now - seen < ONLINE_SECONDS),
                    "seen": datetime.fromtimestamp(seen).astimezone().isoformat(timespec="seconds") if seen else None,
                    "status": st.get("status") or {},
                    "restart": {"phase": restart["phase"], "at": restart["at"]} if restart else None,
                    "update_sent": (self.pi_updates.get(name) or {}).get("action"),
                    "linked": d.get("pi") in self.data["pairings"],
                    "connecting": not seen and _age(self.data["pairings"].get(d.get("pi"), {}).get("linked")) < 120})
            for pid in [p for p, lk in self.linking.items() if now - lk["at"] > CODE_SECONDS]:
                del self.linking[pid]
            nearby = [{"id": pid, "name": n["name"], "ip": n["ip"], "version": n["version"], "info": n["info"],
                       "linking": pid in self.linking, "relink": pid in self.data["pairings"]}
                      for pid, n in sorted(self.nearby.items(), key=lambda kv: kv[1]["name"])
                      if not n["linked"] and (now - n["seen"] < n["keep"] or pid in self.linking)]
            sets = [{"id": sid, **s} for sid, s in self.data["sets"].items()]
            return {"displays": displays, "sets": sets, "nearby": nearby, "now": _now_iso(),
                    "version": VERSION, "hub": {"name": self.name, "id": self.identity.id},
                    "updates": self._updates_state()}

    # --- updates (see "updates" further down for how they work)

    def check_releases(self):
        """Ask GitHub which releases there are."""
        try:
            raw = _github(f"/repos/{UPDATE_REPO}/releases?per_page=20")
            releases = []
            for r in raw if isinstance(raw, list) else []:
                m = re.fullmatch(r"v?(\d+(?:\.\d+){1,2})", str(r.get("tag_name", "")))
                if r.get("draft") or r.get("prerelease") or not m:
                    continue
                releases.append({"version": m.group(1), "tag": m.group(0), "name": str(r.get("name") or "")[:100],
                                 "notes": str(r.get("body") or "")[:4000],
                                 "published": str(r.get("published_at") or "")[:10]})
            releases.sort(key=lambda r: _version_key(r["version"]), reverse=True)
            error = ""
        except (OSError, ValueError, TypeError, AttributeError) as e:
            releases, error = None, f"Couldn't check GitHub for updates: {getattr(e, 'reason', e)}"
            log(error)
        with self.lock:
            u = self.data.setdefault("updates", {})
            u["checked"], u["error"] = _now_iso(), error
            if releases is not None:
                u["releases"] = releases[:10]
            self.save()
        if error:
            raise Problem(502, error)
        return {"ok": True}

    def _release(self, version):
        """A release's files: downloaded from GitHub once, checked, and kept in DATA/updates/VERSION."""
        folder = os.path.join(self.data_dir, "updates", version)
        files = _read_files(folder)
        try:
            _check_bundle(files, version)
            return files
        except (ValueError, SyntaxError):
            pass
        rel = next((r for r in self.data.get("updates", {}).get("releases", []) if r["version"] == version), None)
        if not rel:
            raise Problem(404, f"There's no release {version} on GitHub. Click Check for updates and try again.")
        try:
            files = _release_tarball_files(_github(f"/repos/{UPDATE_REPO}/tarball/{rel['tag']}", raw=True))
            _check_bundle(files, version)
        except (OSError, ValueError, SyntaxError, tarfile.TarError) as e:
            raise Problem(502, f"Couldn't use release {version} from GitHub: {getattr(e, 'reason', e)}")
        updates = os.path.join(self.data_dir, "updates")
        if os.path.isdir(updates):
            for other in os.listdir(updates):
                shutil.rmtree(os.path.join(updates, other), ignore_errors=True)
        os.makedirs(folder, exist_ok=True)
        for name, data in files.items():
            with open(os.path.join(folder, name), "wb") as f:
                f.write(data)
        return files

    def _hub_updater(self):
        """'' if this hub can update itself from the dashboard, or why it can't."""
        if os.path.exists(HUB_UPDATER_UNIT):
            return ""
        if os.name == "nt":
            return ("This hub runs on Windows: to update it, download the release from GitHub and run "
                    "setup-hub-windows.ps1 again. The TVs can still be updated from here.")
        return "To update the hub from here, run  sudo bash setup-hub.sh  on it once (version 3.2 or newer)."

    def _hub_update_state(self):
        try:
            st = _read_json(os.path.join(self.data_dir, "hub-update.json"), None)
        except (ValueError, OSError):
            return None
        if not isinstance(st, dict):
            return None
        age = _age(st.get("at"))
        if st.get("state") in ("waiting", "working"):
            if st.get("state") == "waiting" and age > 120:
                st["stuck"] = True
            return st
        return st if age < (900 if st.get("state") == "done" else 86400) else None

    def request_hub_update(self, body):
        """Update or roll back the hub: the root helper does it (see apply_hub_update)."""
        why = self._hub_updater()
        if why:
            raise Problem(409, why)
        st = self._hub_update_state()
        if st and st.get("state") in ("waiting", "working") and not st.get("stuck"):
            raise Problem(409, "The hub is already updating.")
        if body.get("rollback"):
            to = _previous_version(self.lib)
            if not to:
                raise Problem(409, "There's no earlier version saved on the hub to go back to.")
            req = {"action": "rollback"}
        else:
            to = str(body.get("version", ""))
            if not re.fullmatch(r"\d+(\.\d+){1,2}", to):
                raise Problem(400, "Choose a version.")
            self._release(to)
            req = {"action": "update", "version": to}
        _write_json(os.path.join(self.data_dir, "hub-update.json"),
                    {"action": req["action"], "from": VERSION, "to": to, "state": "waiting", "at": _now_iso(),
                     "log": [f"{datetime.now():%H:%M:%S}  waiting for the hub's update helper"]})
        _write_json(os.path.join(self.data_dir, "update-request.json"), req)
        log(f"hub {req['action']} to tvctl {to} asked for")
        return {"ok": True}

    def _own_files(self):
        """What a Pi gets when it updates: this hub's own program, the version that's running."""
        if self.own is None:
            files = _read_files(HERE)
            try:
                _check_bundle(files, VERSION)
            except (ValueError, SyntaxError) as e:
                raise Problem(409, f"The hub's program files changed since it started ({e}). Restart the hub first.")
            self.own = {"files": files, "sha": {n: hashlib.sha256(d).hexdigest() for n, d in files.items()}}
        return self.own

    def request_pi_update(self, name, rollback=False):
        with self.lock:
            self._display(name)
            st = self.status.get(name) or {}
            status = st.get("status") or {}
            if not (st.get("seen") and time.time() - st["seen"] < ONLINE_SECONDS):
                raise Problem(409, "That Pi is offline, so it can't get the message. Check its power and network.")
            if not status.get("can_update"):
                raise Problem(409, "That Pi's version can't update from here. Update it by hand once "
                                   "(see the README); after that, it can.")
            if (status.get("update") or {}).get("state") in ("working", "trying"):
                raise Problem(409, "That Pi is already updating.")
            if rollback and not status.get("previous"):
                raise Problem(409, "That Pi has no earlier version saved to go back to.")
        command = {"id": secrets.token_hex(4), "action": "rollback" if rollback else "update"}
        if not rollback:
            command.update(version=VERSION, files=self._own_files()["sha"])
        with self.lock:
            self.pi_updates[name] = {**command, "at": time.time()}
        log(f"{command['action']} sent to {name}" + ("" if rollback else f" (tvctl {VERSION})"))
        return {"ok": True}

    def update_all_pis(self):
        """Every online TV that can update and isn't on this hub's version."""
        with self.lock:
            names = [name for name, st in self.status.items() if name in self.data["displays"]
                     and time.time() - st.get("seen", 0) < ONLINE_SECONDS
                     and (st.get("status") or {}).get("can_update")
                     and (st.get("status") or {}).get("version") != VERSION
                     and ((st.get("status") or {}).get("update") or {}).get("state") not in ("working", "trying")]
        for name in names:
            self.request_pi_update(name)
        return {"ok": True, "count": len(names)}

    def _updates_state(self):
        u = self.data.get("updates", {})
        releases = u.get("releases", [])
        return {"checked": u.get("checked"), "error": u.get("error", ""),
                "newer": [r for r in releases if _version_key(r["version"]) > _version_key(VERSION)][:5],
                "hub_updater": self._hub_updater(), "hub_previous": _previous_version(self.lib),
                "hub_update": self._hub_update_state()}

    # --- picture sets

    def _set(self, sid):
        s = self.data["sets"].get(sid)
        if not s:
            raise Problem(404, "That picture set is gone. Refresh the page.")
        return s

    def create_set(self, body):
        name = _clean_text(body.get("name"), "a name for the set")
        with self.lock:
            sid = secrets.token_hex(6)
            self.data["sets"][sid] = {"name": name, "seconds": 10, "pictures": []}
            self.save()
        return {"id": sid}

    def update_set(self, sid, body):
        with self.lock:
            s = self._set(sid)
            if "name" in body:
                s["name"] = _clean_text(body["name"], "a name for the set")
            if "seconds" in body:
                s["seconds"] = max(3, min(600, int(body["seconds"])))
            if "order" in body:
                by_id = {p["id"]: p for p in s["pictures"]}
                order = [i for i in _unique(body["order"]) if i in by_id]
                s["pictures"] = [by_id[i] for i in order] + [p for p in s["pictures"] if p["id"] not in order]
            self.save()
        return {"ok": True}

    def delete_set(self, sid):
        with self.lock:
            s = self._set(sid)
            del self.data["sets"][sid]
            for d in self.data["displays"].values():
                for b in d["schedule"]:
                    b["sets"] = [x for x in b["sets"] if x != sid]
                if d.get("override"):
                    d["override"]["sets"] = [x for x in d["override"]["sets"] if x != sid]
            self.save()
        for p in s["pictures"]:
            self._remove_files(p["id"])
        return {"ok": True}

    # --- pictures

    def add_picture(self, sid, fields):
        image, thumb = fields.get("image", b""), fields.get("thumb", b"")
        if not image.startswith(b"\xff\xd8\xff") or not thumb.startswith(b"\xff\xd8\xff"):
            raise Problem(400, "The browser didn't send a JPEG. Try another browser.")
        name = _clean_text(fields.get("name", b"").decode("utf-8", "replace"), "", default="Picture")
        start = _clean_date(fields.get("start", b"").decode("utf-8", "replace"))
        end = _clean_date(fields.get("end", b"").decode("utf-8", "replace"))
        _check_dates(start, end)
        with self.lock:
            self._set(sid)
        pid = secrets.token_hex(6)
        with open(self.picture_path(pid), "wb") as f:
            f.write(image)
        with open(self.thumb_path(pid), "wb") as f:
            f.write(thumb)
        with self.lock:
            try:
                s = self._set(sid)
            except Problem:
                self._remove_files(pid)
                raise
            s["pictures"].append({"id": pid, "name": name, "start": start, "end": end,
                                  "added": _now_iso()})
            self.save()
        return {"id": pid}

    def _find_picture(self, pid):
        for s in self.data["sets"].values():
            for p in s["pictures"]:
                if p["id"] == pid:
                    return s, p
        raise Problem(404, "That picture is gone. Refresh the page.")

    def update_picture(self, pid, body):
        with self.lock:
            s, p = self._find_picture(pid)
            start = _clean_date(body.get("start", p["start"]))
            end = _clean_date(body.get("end", p["end"]))
            _check_dates(start, end)
            if "name" in body:
                p["name"] = _clean_text(body["name"], "a name for the picture")
            p["start"], p["end"] = start, end
            target = body.get("set")
            if target and target in self.data["sets"] and self.data["sets"][target] is not s:
                s["pictures"].remove(p)
                self.data["sets"][target]["pictures"].append(p)
            self.save()
        return {"ok": True}

    def delete_picture(self, pid):
        with self.lock:
            s, p = self._find_picture(pid)
            s["pictures"].remove(p)
            self.save()
        self._remove_files(pid)
        return {"ok": True}

    # --- TVs

    def _display(self, name):
        d = self.data["displays"].get(name)
        if not d:
            raise Problem(404, "That TV is gone. Refresh the page.")
        return d

    def _clean_schedule(self, raw):
        if not isinstance(raw, list):
            raise Problem(400, "bad schedule")
        out = []
        for b in raw:
            days = sorted({int(x) for x in b.get("days", []) if str(x).isdigit() and int(x) <= 6})
            start, end = str(b.get("start", "")), str(b.get("end", ""))
            if not days:
                raise Problem(400, "Every time in the schedule needs at least one day.")
            if not (TIME_RE.fullmatch(start) and TIME_RE.fullmatch(end)):
                raise Problem(400, "Times must look like 08:30.")
            sets = [s for s in _unique(b.get("sets") or []) if s in self.data["sets"]]
            out.append({"days": days, "start": start, "end": end, "sets": sets})
        return out

    def update_display(self, name, body):
        with self.lock:
            d = self._display(name)
            if "label" in body:
                d["label"] = _clean_text(body["label"], "a name for the TV")
            if "schedule" in body:
                d["schedule"] = self._clean_schedule(body["schedule"])
                d["override"] = None  # saving the schedule puts the TV back on it
            self.save()
        return {"ok": True}

    def set_override(self, name, body):
        power = body.get("power")
        with self.lock:
            d = self._display(name)
            if power is None:
                d["override"] = None
            elif power in ("on", "off"):
                sets = [s for s in _unique(body.get("sets") or []) if s in self.data["sets"]]
                until = next_change(d["schedule"], datetime.now())
                d["override"] = {"power": power, "sets": sets if power == "on" else [],
                                 "until": until.isoformat(timespec="minutes") if until else None,
                                 "id": secrets.token_hex(4)}
            else:
                raise Problem(400, "power must be on, off or null")
            self.save()
        return {"ok": True}

    def forget_display(self, name):
        """Remove a TV. Its Pi gets unlinked: told so the next time it checks in."""
        with self.lock:
            d = self._display(name)
            pid = d.get("pi")
            pairing = self.data["pairings"].pop(pid, None) if pid else None
            if pairing:
                self.data["revoked"][pid] = {"pub": pairing["pub"], "at": _now_iso()}
                log(f"unlinked the Pi {pairing['hostname']} (id {pid})")
            del self.data["displays"][name]
            self.status.pop(name, None)
            self.restarts.pop(name, None)
            self.save()
        return {"ok": True}


LOGIN_PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Lobby TVs</title>
<style>
  body { margin: 0; min-height: 100vh; display: grid; place-items: center; background: #f4f5f7;
         font: 16px/1.45 system-ui, -apple-system, "Segoe UI", Roboto, sans-serif; color: #1d2330; }
  form { background: #fff; border: 1px solid #e2e5ea; border-radius: 14px; padding: 1.6rem;
         width: min(340px, calc(100vw - 2rem)); display: grid; gap: .8rem; }
  h1 { margin: 0; font-size: 1.3rem; }
  input, button { font: inherit; padding: .65rem .8rem; border-radius: 8px; border: 1px solid #cfd4dc; }
  button { background: #2457d6; border-color: #2457d6; color: #fff; cursor: pointer; }
  .err { color: #c23b3b; margin: 0; }
</style></head><body>
<form method="post" action="/login">
  <h1>Lobby TVs</h1>
  <label for="pw">Password</label>
  <input id="pw" type="password" name="password" autocomplete="current-password" autofocus required>
  {error}
  <button>Log in</button>
</form>
</body></html>
"""


class HubHandler(BaseHTTPRequestHandler):
    hub = None  # set by run_hub()
    server_version = f"tvctl-hub/{VERSION}"

    def log_request(self, code="-", size="-"):
        if str(code)[:1] in "45":
            super().log_request(code, size)

    def do_GET(self):
        self._handle()

    def do_POST(self):
        self._handle()

    def _handle(self):
        try:
            self._route(urllib.parse.urlsplit(self.path).path)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Problem as p:
            self._json({"error": p.message, **p.extra}, p.code)
        except (ValueError, TypeError, KeyError, AttributeError) as e:
            self._json({"error": f"Bad request: {e}"}, 400)
        except Exception as e:
            log(f"hub error on {self.command} {self.path}: {e!r}")
            self._json({"error": str(e) or e.__class__.__name__}, 500)

    def _ip(self):
        ip = self.client_address[0]
        return ip[len("::ffff:"):] if ip.startswith("::ffff:") else ip  # IPv4, seen through the IPv6 socket

    def _route(self, path):
        hub, post = self.hub, self.command == "POST"

        # Pis: no password here; every message is signed or sealed with the keys made at linking.
        if path == "/api/player/hello" and post:
            return self._json(hub.hello(self._json_body(4096)))
        if path == "/api/player/verify" and post:
            return self._json(hub.verify(self._json_body(4096)))
        if path == "/api/player/call" and post:
            sealed = hub.call(self.headers.get("X-Session", ""), self._body(1024 * 1024), self._ip())
            return self._send(200, sealed, "application/octet-stream")
        if path.startswith("/api/player/"):
            raise Problem(404, "not found")

        if path == "/favicon.ico":
            return self._send(204, b"", "image/x-icon")
        if path == "/login" and post:
            return self._login()
        if path == "/logout":
            return self._redirect("/", "tvhub=; Max-Age=0; Path=/; HttpOnly; SameSite=Strict")
        if not hub.session_ok(self._cookie()):
            if path == "/":
                return self._send(200, LOGIN_PAGE.replace("{error}", ""), "text/html; charset=utf-8")
            raise Problem(401, "Please log in again.")
        hub.saw_browser(self.headers.get("Host"), self.headers.get("X-Forwarded-Proto", ""))

        if path == "/":
            with open(os.path.join(HERE, "dashboard.html"), encoding="utf-8") as f:
                return self._send(200, f.read(), "text/html; charset=utf-8")
        m = re.fullmatch(r"/(picture|thumb)/([0-9a-f]{12})\.jpg", path)
        if m:
            kind, pid = m.groups()
            return self._file(hub.picture_path(pid) if kind == "picture" else hub.thumb_path(pid),
                              cache=True)
        if path == "/api/state":
            return self._json(hub.state())

        if not post:
            raise Problem(404, "not found")
        if self.headers.get("X-TV") != "1":  # pages on other sites can't add this header
            raise Problem(403, "missing X-TV header")
        if path == "/api/nearby/add":
            return self._json(hub.add_by_ip(self._json_body()))
        m = re.fullmatch(r"/api/nearby/([0-9a-f]{16})/(start|link)", path)
        if m:
            pid, action = m.groups()
            if action == "start":
                return self._json(hub.link_start(pid))
            return self._json(hub.link_finish(pid, self._json_body()))
        if path == "/api/sets":
            return self._json(hub.create_set(self._json_body()))
        m = re.fullmatch(r"/api/sets/([0-9a-f]{12})(/pictures|/delete)?", path)
        if m:
            sid, action = m.groups()
            if action == "/pictures":
                return self._json(hub.add_picture(sid, self._multipart()))
            if action == "/delete":
                return self._json(hub.delete_set(sid))
            return self._json(hub.update_set(sid, self._json_body()))
        m = re.fullmatch(r"/api/pictures/([0-9a-f]{12})(/delete)?", path)
        if m:
            pid, action = m.groups()
            if action:
                return self._json(hub.delete_picture(pid))
            return self._json(hub.update_picture(pid, self._json_body()))
        if path == "/api/updates/check":
            return self._json(hub.check_releases())
        if path == "/api/updates/hub":
            return self._json(hub.request_hub_update(self._json_body()))
        if path == "/api/updates/tvs":
            return self._json(hub.update_all_pis())
        m = re.fullmatch(r"/api/displays/([A-Za-z0-9._-]{1,63})(/override|/forget|/restart|/update|/rollback)?", path)
        if m:
            name, action = m.groups()
            if action in ("/update", "/rollback"):
                return self._json(hub.request_pi_update(name, rollback=action == "/rollback"))
            if action == "/override":
                return self._json(hub.set_override(name, self._json_body()))
            if action == "/forget":
                return self._json(hub.forget_display(name))
            if action == "/restart":
                return self._json(hub.request_restart(name))
            return self._json(hub.update_display(name, self._json_body()))
        raise Problem(404, "not found")

    # --- reading requests

    def _cookie(self):
        morsel = SimpleCookie(self.headers.get("Cookie", "")).get("tvhub")
        return morsel.value if morsel else ""

    def _body(self, limit):
        length = int(self.headers.get("Content-Length") or 0)
        if length > limit:
            raise Problem(413, f"That's too big (the limit is {limit // 1048576 or 1} MB).")
        data = self.rfile.read(length) if length else b""
        if len(data) != length:
            raise Problem(400, "The upload was cut off.")
        return data

    def _json_body(self, limit=1024 * 1024):
        data = self._body(limit)
        body = json.loads(data) if data else {}
        if not isinstance(body, dict):
            raise Problem(400, "expected a JSON object")
        return body

    def _multipart(self):
        ctype = self.headers.get("Content-Type", "")
        m = re.search(r'boundary=(?:"([^"]+)"|([^\s;]+))', ctype)
        if not ctype.startswith("multipart/form-data") or not m:
            raise Problem(400, "expected a form upload")
        body = self._body(MAX_UPLOAD)
        fields = {}
        for part in body.split(b"--" + (m.group(1) or m.group(2)).encode())[1:]:
            if part.startswith(b"--"):
                break
            head, sep, data = part.partition(b"\r\n\r\n")
            name = re.search(rb'\bname="([^"]*)"', head)
            if sep and name:
                fields[name.group(1).decode()] = data[:-2] if data.endswith(b"\r\n") else data
        return fields

    def _login(self):
        form = urllib.parse.parse_qs(self._body(4096).decode("utf-8", "replace"))
        if self.hub.password_ok((form.get("password") or [""])[0]):
            return self._redirect("/", f"tvhub={self.hub.new_session()}; Max-Age={SESSION_DAYS * 86400}; "
                                       "Path=/; HttpOnly; SameSite=Strict")
        time.sleep(1)  # slow down guessing
        page = LOGIN_PAGE.replace("{error}", '<p class="err">That password isn\'t right.</p>')
        return self._send(401, page, "text/html; charset=utf-8")

    # --- answering

    def _send(self, code, body, ctype="text/plain; charset=utf-8"):
        data = body.encode() if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _json(self, obj, code=200):
        self._send(code, json.dumps(obj), "application/json")

    def _redirect(self, location, cookie):
        self.send_response(303)
        self.send_header("Location", location)
        self.send_header("Set-Cookie", cookie)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _file(self, path, cache=False):
        try:
            f = open(path, "rb")
        except FileNotFoundError:
            raise Problem(404, "no such picture")
        with f:
            self.send_response(200)
            self.send_header("Content-Type", "image/jpeg")
            self.send_header("Content-Length", str(os.fstat(f.fileno()).st_size))
            # A picture's id never gets reused, so browsers may keep it forever.
            self.send_header("Cache-Control", "private, max-age=31536000, immutable" if cache else "no-store")
            self.end_headers()
            shutil.copyfileobj(f, self.wfile)


class _HubServer(ThreadingHTTPServer):
    # On Windows, address reuse would let a second hub quietly share the port with an old one.
    allow_reuse_address = os.name != "nt"


class _DualStackHubServer(_HubServer):
    """Listens on IPv6 and IPv4 at once, so "localhost" works whichever one it means."""
    address_family = socket.AF_INET6

    def server_bind(self):
        try:
            self.socket.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
        except (AttributeError, OSError):
            pass
        super().server_bind()


def _hub_server(port):
    if socket.has_ipv6:
        try:
            return _DualStackHubServer(("::", port), HubHandler)
        except OSError as e:
            if getattr(e, "winerror", None) == 10048 or e.errno in (48, 98):  # port in use
                raise RuntimeError(f"port {port} is already in use (is another hub running?)")
    return _HubServer(("", port), HubHandler)  # IPv4 only, e.g. IPv6 switched off


def _listen_for_pis(hub, port):
    try:
        sock = _udp_listener(port)
    except OSError as e:
        log(f"can't listen for Pis on UDP port {port} ({e}); add them by IP address instead")
        return
    while True:
        try:
            data, (ip, _) = sock.recvfrom(4096)
            hub.saw_pi(json.loads(data), ip)
        except (ValueError, TypeError, KeyError, AttributeError):
            continue
        except OSError:
            time.sleep(1)


def _send_beacon(hub, targets):
    sock = _udp_sender()
    message = json.dumps({"lobbytv": "hub", "v": 1, "id": hub.identity.id, "port": hub.port,
                          "name": hub.name}).encode()
    while True:
        for target in targets:
            try:
                sock.sendto(message, target)
            except OSError:
                pass
        time.sleep(BEACON_SECONDS)


def run_hub(port, data_dir=None, log_file=False):
    _need_crypto()
    if os.name != "nt":
        os.umask(0o077)  # keys, password and pictures: readable by the hub only
    data_dir = data_dir or os.environ.get("TV_HUB_DATA") or _default_hub_data()
    os.makedirs(data_dir, exist_ok=True)
    if log_file:
        _log_to(os.path.join(data_dir, "hub.log"))
    password = _password(data_dir)
    if not password:
        log("warning: no password set, so anyone on the network can use the dashboard")
    hub = HubHandler.hub = Hub(data_dir, password, port)
    server = _hub_server(port)
    if threading.current_thread() is threading.main_thread():
        signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    threading.Thread(target=_listen_for_pis, args=(hub, DISCOVERY_PORT), daemon=True).start()
    threading.Thread(target=_check_updates_loop, args=(hub,), daemon=True).start()
    threading.Thread(target=_send_beacon, args=(hub, _targets(os.environ.get("TV_BEACON_TO"), BEACON_PORT)),
                     daemon=True).start()
    log(f"tvctl {VERSION} hub '{hub.name}' (id {hub.identity.id}) on port {port}, data: {data_dir}")
    server.serve_forever()


# ---------------------------------------------------------------- updates
#
# Releases come from GitHub (UPDATE_REPO): the hub checks every few hours, or when you click
# Check for updates. The hub runs as its own user and can't write its program files, so a
# small root helper installs a release for it (tvctl-hub-update.path and .service, set up by
# setup-hub.sh): the hub downloads and checks the release, then leaves a request in its data
# folder for the helper. The Pis get the version the hub runs, over the encrypted link, with
# a checksum for each file. Before installing, the new version has to start (`selftest`).
# Everything keeps the version before in previous/ next to the program, for Roll back, and
# goes back by itself if the new version doesn't come up: the hub within a minute, a Pi
# if it hasn't checked in with the hub within GUARD_SECONDS (systemd runs `update-guard`
# from the version it left).

def _lib():
    """The folder this program is installed in: what an update replaces."""
    return os.environ.get("TV_LIB") or HERE


def _version_key(version):
    return tuple(int(x) for x in re.findall(r"\d+", str(version))[:3])


def _version_of(source):
    if isinstance(source, bytes):
        source = source.decode("utf-8", "replace")
    m = re.search(r'^VERSION = "([0-9.]+)"', source, re.M)
    return m.group(1) if m else None


def _read_files(folder):
    files = {}
    for name in UPDATE_FILES:
        try:
            with open(os.path.join(folder, name), "rb") as f:
                files[name] = f.read()
        except OSError:
            pass
    return files


def _check_bundle(files, version):
    """Raise unless files are a whole tvctl of that version that at least compiles."""
    missing = [name for name in UPDATE_FILES if name not in files]
    if missing:
        raise ValueError(f"{', '.join(missing)} missing")
    found = _version_of(files["tvctl.py"])
    if found != version:
        raise ValueError(f"its tvctl.py says version {found}, not {version}")
    compile(files["tvctl.py"], "tvctl.py", "exec")


def _previous_version(lib):
    try:
        with open(os.path.join(lib, "previous", "tvctl.py"), "rb") as f:
            return _version_of(f.read())
    except OSError:
        return None


def _write_file(path, data):
    with open(path + ".new", "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.chmod(path + ".new", 0o755 if path.endswith(".py") else 0o644)
    os.replace(path + ".new", path)


def _install(lib, files, keep_previous=True):
    """Put files in lib, first keeping what's there in lib/previous (what Roll back goes to)."""
    if keep_previous:
        previous = os.path.join(lib, "previous")
        os.makedirs(previous, exist_ok=True)
        for name, data in _read_files(lib).items():
            _write_file(os.path.join(previous, name), data)
    for name, data in files.items():
        _write_file(os.path.join(lib, name), data)


def _selftest(path, role, version):
    """Start a downloaded tvctl.py far enough to know it works, before it replaces this one."""
    r = subprocess.run([sys.executable, path, "selftest", role], capture_output=True, text=True,
                       timeout=180, cwd=os.path.dirname(path))
    if r.returncode != 0 or f"tvctl {version} ok" not in r.stdout:
        raise RuntimeError("the new version didn't start: " +
                           (_tail(r.stdout + r.stderr, 3) or f"exit code {r.returncode}"))


def selftest(role):
    """`tvctl selftest hub|player`: what an update runs with the new version before installing it."""
    _need_crypto()
    if role == "player":
        import PIL.Image  # noqa: F401  (a Pi needs Pillow for its pictures)
    print(f"tvctl {VERSION} ok")
    return 0


def _update_summary(state):
    if not state:
        return None
    summary = {k: state.get(k) for k in ("id", "action", "state", "from", "to", "at")}
    summary["log"] = state.get("log", [])[-30:]
    return summary


def _github(path, raw=False, limit=20_000_000):
    req = urllib.request.Request(UPDATE_API + path, headers={"User-Agent": f"tvctl-hub/{VERSION}",
                                                             "Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(req, timeout=120 if raw else 30) as r:
        data = r.read(limit + 1)
    if len(data) > limit:
        raise ValueError("the download is too big")
    return data if raw else json.loads(data)


def _release_tarball_files(data):
    """tvctl.py and dashboard.html from a GitHub source tarball (its top folder is like pitv-3.2/)."""
    files = {}
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
        for m in tar.getmembers():
            parts = m.name.split("/")
            if m.isfile() and len(parts) == 2 and parts[1] in UPDATE_FILES and m.size < 5_000_000:
                files[parts[1]] = tar.extractfile(m).read()
    return files


def _check_updates_loop(hub):
    if os.environ.get("TV_UPDATE_CHECK", "on").lower() in ("0", "off", "no", "false"):
        return
    time.sleep(60)
    while True:
        try:
            hub.check_releases()
        except Problem:
            pass  # logged; the dashboard shows it
        time.sleep(UPDATE_CHECK_SECONDS)


def update_guard(lib, cache, uid):
    """`tvctl update-guard LIB CACHE ID`: systemd runs this from the version a Pi just left,
    GUARD_SECONDS after an update. If the new version hasn't checked in by then, go back."""
    path = os.path.join(cache, "update.json")
    try:
        st = _read_json(path, None) or {}
    except ValueError:
        st = {}
    if st.get("id") != uid or st.get("state") != "trying":
        return 0  # it checked in
    files = _read_files(os.path.join(lib, "previous"))
    old = _version_of(files.get("tvctl.py", b""))
    stamp = datetime.now().strftime("%H:%M:%S")
    if old:
        _install(lib, files, keep_previous=False)
        st["state"] = "rolled back"
        st["log"].append(f"{stamp}  FAILED: tvctl {st.get('to')} didn't check in with the hub within "
                         f"{GUARD_SECONDS // 60} minutes, so this Pi went back to tvctl {old}")
    else:
        st["state"] = "failed"
        st["log"].append(f"{stamp}  FAILED: the new version didn't check in, and there's no earlier version to go back to")
    st["log"] = st["log"][-60:]
    _write_json(path, st)
    log(st["log"][-1])
    _restart_player_service()
    return 0


def _restart_hub_service():
    subprocess.run(["systemctl", "restart", "tvctl-hub.service"], check=False, timeout=120)


def _hub_answers(port, version, seconds=60):
    """Is the hub on this computer up, running that version? (Its Server header says.)"""
    deadline = time.time() + seconds
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/favicon.ico", timeout=5) as r:
                server = (r.headers.get("Server") or "").split(" ")[0]
                if r.status == 204 and (server == f"tvctl-hub/{version}" or
                                        server == "tvctl-hub" and _version_key(version) < (3, 2)):
                    return True
        except OSError:
            pass
        time.sleep(2)
    return False


def apply_hub_update(data_dir, port, lib=None):
    """`tvctl hub-update`: the root helper. Installs the update (or roll back) the dashboard asked
    for, restarts the hub, and goes back if the new version doesn't answer within a minute."""
    lib = lib or HERE
    request_path = os.path.join(data_dir, "update-request.json")
    try:
        req = _read_json(request_path, None)
    except ValueError:
        req = None
    try:
        os.remove(request_path)  # first, so a problem here can't start this again and again
    except FileNotFoundError:
        pass
    if not isinstance(req, dict) or req.get("action") not in ("update", "rollback"):
        return 0
    status_path, owner = os.path.join(data_dir, "hub-update.json"), os.stat(data_dir)
    st = {"action": req["action"], "from": VERSION, "to": None, "state": "working", "at": _now_iso(), "log": []}

    def say(text):
        log(f"hub {st['action']}: {text}")
        st["log"].append(f"{datetime.now():%H:%M:%S}  {text}")
        _write_json(status_path, st)
        if hasattr(os, "chown"):
            try:
                os.chown(status_path, owner.st_uid, owner.st_gid)  # the hub (its own user) reads it
            except OSError:
                pass

    try:
        old = _read_files(lib)
        if req["action"] == "update":
            to = st["to"] = str(req.get("version", ""))
            if not re.fullmatch(r"\d+(\.\d+){1,2}", to):
                raise ValueError("no version given")
            folder = os.path.join(data_dir, "updates", to)
            files = _read_files(folder)
            _check_bundle(files, to)
            say(f"installing tvctl {to} on the hub, which runs tvctl {VERSION}")
            say("checking that the new version starts")
            _selftest(os.path.join(folder, "tvctl.py"), "hub", to)
            say(f"keeping tvctl {VERSION} in {os.path.join(lib, 'previous')}, to roll back to")
            _install(lib, files)
        else:
            files = _read_files(os.path.join(lib, "previous"))
            to = st["to"] = _version_of(files.get("tvctl.py", b""))
            if not to:
                raise ValueError("there's no earlier version saved on the hub")
            _check_bundle(files, to)
            say(f"going back from tvctl {VERSION} to tvctl {to}")
            _install(lib, files, keep_previous=False)
        say("restarting the hub")
        _restart_hub_service()
        if _hub_answers(port, to):
            st["state"] = "done"
            say(f"the hub is running tvctl {to}")
        elif req["action"] == "update":
            say(f"FAILED: tvctl {to} didn't answer within a minute, so the hub goes back to tvctl {VERSION}")
            _install(lib, old, keep_previous=False)
            _restart_hub_service()
            st["state"] = "rolled back"
            say(f"back on tvctl {VERSION}" if _hub_answers(port, VERSION) else
                f"tvctl {VERSION} didn't answer either: see  journalctl -u tvctl-hub")
        else:
            st["state"] = "failed"
            say(f"FAILED: tvctl {to} didn't answer within a minute: see  journalctl -u tvctl-hub")
    except Exception as e:
        st["state"] = "failed"
        say(f"FAILED: {e}")
    return 0 if st["state"] == "done" else 1


# ---------------------------------------------------------------- command line

def main(argv):
    cmd, args = (argv[0], argv[1:]) if argv else ("help", [])
    try:
        if cmd == "hub":
            data_dir = args[args.index("--data") + 1] if "--data" in args else None
            ports = [a for a in args if a.isdigit()]
            run_hub(int(ports[0]) if ports else int(os.environ.get("TV_PORT", "8080")),
                    data_dir, "--log" in args)
        elif cmd == "player":
            Player().run()
        elif cmd == "check":
            return Player().check()
        elif cmd == "unlink":
            Player().unlink()
            _restart_player_service()
        elif cmd == "set-hub" and args:
            code = Player().set_hub(args[0])
            if code == 0:
                _restart_player_service()
            return code
        elif cmd == "selftest":
            return selftest(args[0] if args else "player")
        elif cmd == "update-guard" and len(args) == 3:
            return update_guard(*args)
        elif cmd == "hub-update":
            data_dir = args[args.index("--data") + 1] if "--data" in args else (
                os.environ.get("TV_HUB_DATA") or _default_hub_data())
            return apply_hub_update(data_dir, int(args[args.index("--port") + 1]) if "--port" in args else 8080)
        elif cmd == "on":
            log(tv_on())
        elif cmd == "off":
            log(tv_off())
        elif cmd == "status":
            log("TV is", tv_status())
        elif cmd == "show" and args:
            _console_mode(graphics=True)
            show_picture(args[0])
            log("Showing", args[0])
        elif cmd == "blank":
            _console_mode(graphics=True)
            blank_screen()
        else:
            print(__doc__.strip())
            return 0 if cmd in ("help", "-h", "--help") else 2
    except KeyboardInterrupt:
        pass
    except Exception as e:
        print(f"tvctl: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
