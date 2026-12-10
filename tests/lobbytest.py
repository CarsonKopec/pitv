"""Shared helpers for the tvctl tests.

Every suite runs a real hub and simulated Pis inside this computer: a file stands in for the
Pi's screen and fake_cec.py for cec-ctl, so no Pi, TV or other network device is needed.
Announcements and beacons go to 127.0.0.1 only, never out on the network.
"""
import json, os, shutil, sys, tempfile
from types import SimpleNamespace

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.dirname(HERE)  # the folder with tvctl.py


def workdir(name):
    """A new, empty folder for this suite's files (the first argument, if given), with tvctl importable."""
    if len(sys.argv) > 1:
        path = os.path.abspath(sys.argv[1])
        if os.path.exists(path) and os.listdir(path):
            sys.exit(f"{path} isn't empty. Give a new folder: the test writes its files there.")
        os.makedirs(path, exist_ok=True)
    else:
        path = tempfile.mkdtemp(prefix=f"tvctl-{name}-")
    if SRC not in sys.path:
        sys.path.insert(0, SRC)
    return path


def command(*parts):
    """A command line for TV_CEC_CMD or TV_REBOOT_CMD. tvctl splits these like a POSIX shell,
    which would eat Windows backslashes, so paths get forward slashes (Windows accepts them)."""
    return " ".join(f'"{p}"' for p in parts).replace("\\", "/")


FAKE_CEC = command(sys.executable, os.path.join(HERE, "fake_cec.py"))
FAKE_NMCLI = command(sys.executable, os.path.join(HERE, "fake_nmcli.py"))


def simulated_pi(tmp, fill=0):
    """Point tvctl at stand-ins for everything that touches real hardware, so the tests are safe
    to run even on a Pi plugged into a TV: a file for the screen (1920x1080, 16 bits per pixel),
    fake_cec.py for cec-ctl, a reboot command that only counts, no Wi-Fi changes, and no /etc/tvctl.env."""
    fbsys = os.path.join(tmp, "fbsys")
    os.makedirs(fbsys, exist_ok=True)
    for k, v in {"virtual_size": "1920,1080", "bits_per_pixel": "16", "stride": "3840"}.items():
        with open(os.path.join(fbsys, k), "w") as f:
            f.write(v)
    fb = os.path.join(tmp, "fb")
    with open(fb, "wb") as f:
        f.write(bytes([fill]) * 3840 * 1080)
    marker, helper = os.path.join(tmp, "reboots.txt"), os.path.join(tmp, "fake_reboot.py")
    with open(helper, "w") as f:
        f.write("import sys\nopen(sys.argv[1], 'a').write('reboot\\n')\n")
    # An update installs into TV_LIB: a copy here, never this checkout. And no asking the real GitHub.
    lib = os.path.join(tmp, "lib")
    os.makedirs(lib, exist_ok=True)
    for name in ("tvctl.py", "dashboard.html"):
        shutil.copy(os.path.join(SRC, name), os.path.join(lib, name))
    sim = SimpleNamespace(fb=fb, fbsys=fbsys, cec_state=os.path.join(tmp, "cec.json"), reboots=marker,
                          reboot_cmd=command(sys.executable, helper, marker), lib=lib)
    os.environ.update(TV_FB=fb, TV_FB_SYS=fbsys, TV_CEC_CMD=FAKE_CEC, FAKE_CEC_STATE=sim.cec_state,
                      TV_REBOOT_CMD=sim.reboot_cmd, TV_ENV_FILE=os.path.join(tmp, "no-such-env-file"),
                      TV_LIB=lib, TV_UPDATE_CHECK="off", TV_UPDATE_API="http://127.0.0.1:9",
                      TV_NMCLI="off")  # never the computer's own NetworkManager (test_wifi uses fake_nmcli.py)
    os.environ.pop("TV_PASSWORD", None)
    return sim


def make_player(tvctl, tmp, name, pair_port, beacon_port=None, announce_to="127.0.0.1:9", folder=None):
    """A simulated Pi with its own folder and ports (several can run in one test process)."""
    os.environ.update(TV_NAME=name, TV_CACHE=os.path.join(tmp, folder or name), TV_PAIR_PORT=str(pair_port),
                      TV_BEACON_PORT=str(beacon_port or pair_port + 1000), TV_ANNOUNCE_TO=announce_to)
    return tvctl.Player()


def link(tvctl, call, player, background=True):
    """Link a Pi the way a person does: the hub sees it, Link is clicked, the code on its "TV" is typed.
    call(path, body) must POST to the hub as a logged-in dashboard and return (status, body bytes)."""
    if background:
        player.start_background()
    hub = tvctl.HubHandler.hub
    hub.saw_pi(player.pair_info(), "127.0.0.1")
    player.last_start = -1e9  # a person takes longer than 2 seconds between Link clicks
    s, body = call(f"/api/nearby/{player.identity.id}/start", {})
    assert s == 200, (s, body)
    code = player.pairing["code"]
    s, body = call(f"/api/nearby/{player.identity.id}/link", {"code": code})
    assert s == 200, (s, body)
    player.hold_until = 0  # skip the 8-second "Linked" message
    return json.loads(body)["name"]
