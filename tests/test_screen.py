"""Drawing pictures on the Pi's screen (the framebuffer): letterboxing, phone-photo rotation,
16- and 32-bit pixels, padded rows, and blanking. Saves a small preview as preview.png."""
import os, sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from lobbytest import workdir, simulated_pi

TMP = workdir("screen")
sim = simulated_pi(TMP, fill=0xAA)
import tvctl
from PIL import Image

pics = os.path.join(TMP, "pictures"); os.makedirs(pics)

def make_fb(name, w, h, bpp, stride):
    d = os.path.join(TMP, name)
    os.makedirs(d)
    for k, v in {"virtual_size": f"{w},{h}", "bits_per_pixel": str(bpp), "stride": str(stride)}.items():
        with open(os.path.join(d, k), "w") as f:
            f.write(v + "\n")
    fb = os.path.join(d, "fb")
    with open(fb, "wb") as f:
        f.write(b"\xAA" * (stride * h))
    return d, fb

def decode(path, w, h, bpp, stride):
    raw = open(path, "rb").read()
    def get(x, y):
        off = y * stride + x * bpp // 8
        if bpp == 16:
            v = int.from_bytes(raw[off:off + 2], "little")
            return ((v >> 11) << 3, ((v >> 5) & 0x3F) << 2, (v & 0x1F) << 3)
        b, g, r = raw[off], raw[off + 1], raw[off + 2]
        return (r, g, b)
    return get

def close(a, b, tol=8):
    return all(abs(x - y) <= tol for x, y in zip(a, b))

fails = []
def check(label, cond):
    print(("PASS " if cond else "FAIL ") + label)
    if not cond: fails.append(label)

# 1) a 4:3 picture, left half red, right half green, on a 16:9 screen: bars left and right
img = Image.new("RGB", (800, 600), (255, 0, 0))
img.paste((40, 200, 90), (400, 0, 800, 600))
img.save(os.path.join(pics, "landscape.png"))
tvctl.show_picture(os.path.join(pics, "landscape.png"))
get = decode(sim.fb, 1920, 1080, 16, 3840)
# scaled to 1440x1080, 240 pixels in from the left
check("16bpp: black bar left", get(100, 540) == (0, 0, 0))
check("16bpp: red left half", close(get(500, 540), (255, 0, 0)))
check("16bpp: green right half", close(get(1500, 540), (40, 200, 90)))
check("16bpp: black bar right", get(1800, 540) == (0, 0, 0))
check("16bpp: framebuffer size unchanged", os.path.getsize(sim.fb) == 3840 * 1080)

# 2) a phone JPEG stored sideways with EXIF orientation 6 (rotate 90 degrees clockwise to show)
j = Image.new("RGB", (1200, 900), (0, 0, 255))
j.paste((255, 255, 0), (0, 0, 600, 900))   # left half yellow, as stored
exif = Image.Exif(); exif[0x0112] = 6
j.save(os.path.join(pics, "phone.jpg"), exif=exif, quality=95)
tvctl.show_picture(os.path.join(pics, "phone.jpg"))
get = decode(sim.fb, 1920, 1080, 16, 3840)
# shown portrait, 900x1200 -> 810x1080 in the middle; turned clockwise, the stored left (yellow) is on top
check("EXIF rotation: portrait, with bars", get(400, 540) == (0, 0, 0) and get(1500, 540) == (0, 0, 0))
check("EXIF rotation: yellow on top", close(get(960, 200), (255, 255, 0), 16))
check("EXIF rotation: blue on the bottom", close(get(960, 900), (0, 0, 255), 16))

# a small preview of what the TV shows now
preview = Image.new("RGB", (192, 108))
for y in range(108):
    for x in range(192):
        preview.putpixel((x, y), get(x * 10 + 5, y * 10 + 5))
preview.save(os.path.join(TMP, "preview.png"))

# 3) 32 bits per pixel
sys32, fb32 = make_fb("fb32", 1280, 720, 32, 5120)
tvctl.FB_DEV, tvctl.FB_SYS = fb32, sys32
tvctl.show_picture(os.path.join(pics, "landscape.png"))
get = decode(fb32, 1280, 720, 32, 5120)
check("32bpp: red", get(400, 360) == (255, 0, 0))
check("32bpp: green", get(900, 360) == (40, 200, 90))
check("32bpp: the unused byte is 0xFF", open(fb32, "rb").read()[3] == 0xFF)

# 4) 16 bits per pixel with padded rows (stride wider than width x 2)
sysp, fbp = make_fb("fbpad", 100, 50, 16, 256)
tvctl.FB_DEV, tvctl.FB_SYS = fbp, sysp
tvctl.show_picture(os.path.join(pics, "landscape.png"))
get = decode(fbp, 100, 50, 16, 256)
raw = open(fbp, "rb").read()
check("padded rows: padding untouched", raw[200:256] == b"\xAA" * 56 and raw[256 + 200:512] == b"\xAA" * 56)
check("padded rows: pixels right", close(get(30, 25), (255, 0, 0)) and close(get(70, 25), (40, 200, 90)))
tvctl.blank_screen()
raw = open(fbp, "rb").read()
check("blank: pixels zeroed, padding kept", raw[0:200] == bytes(200) and raw[200:256] == b"\xAA" * 56)

# 5) a text screen (what a Pi shows while it waits to be linked)
tvctl.FB_DEV, tvctl.FB_SYS = sim.fb, sim.fbsys
tvctl.show_message([("Ready to link", 120, tvctl.WHITE, True), ("lobby-left", 90, tvctl.ACCENT, True)])
get = decode(sim.fb, 1920, 1080, 16, 3840)
check("text screen: background colour", close(get(10, 10), (18, 22, 30)))
check("text screen: some text drawn in the middle",
      any(close(get(x, y), tvctl.WHITE[:3], 24) for x in range(500, 1420, 3) for y in range(420, 560, 3)))

print(f"\nfiles in {TMP}")
print("\nALL PASSED" if not fails else f"\n{len(fails)} FAILED: {fails}")
sys.exit(1 if fails else 0)
