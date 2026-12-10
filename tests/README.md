# Tests

The tests run a real hub and simulated Pis on one computer (Windows, Mac or Linux). A file
stands in for each Pi's screen, `fake_cec.py` for `cec-ctl`, `fake_nmcli.py` for
NetworkManager, and "reboot" only counts. So no Pi or TV is needed, and running them on a Pi
that's plugged into a TV won't touch the TV or its Wi-Fi. Nothing is sent out on the network: announcements and beacons go to
`127.0.0.1` only.

You need Python 3.8 or newer with the `cryptography` package and Pillow:

```
pip install cryptography pillow
```

On Debian, Ubuntu or Raspberry Pi OS: `sudo apt install python3-cryptography python3-pil`.
The `videos` suite also needs ffmpeg (with ffprobe) on the PATH (`sudo apt install ffmpeg`,
or https://ffmpeg.org/download.html on Windows); it's skipped without it.

## Running them

From the `pi-tv` folder:

```
python tests/run_all.py
```

Each suite runs in its own process and its own new temporary folder. The runner prints one
line per suite and, for a failure, the checks that failed. Options:

- `python tests/run_all.py linking crypto` runs only those suites.
- `--verbose` shows every check as it runs.
- `--keep` keeps the test folders. The `linking` folder has pictures of what the simulated
  TV showed: the waiting screen, a link code, a wrong code, linked, and paused.

A single suite also runs on its own, for example `python tests/test_linking.py`.

The suites use ports 18740–18834 and 47812 on `127.0.0.1`, so run one copy at a time, and
not while `demo.py` is running.

| Suite | What it checks | Needs |
| --- | --- | --- |
| `crypto` | The group behind the link code (rebuilt from RFC 3526's formula and checked prime), the code exchange (same code gives the same keys, a wrong code gives none in common, bad messages are refused), the session keys, and the message channel (direction, numbering, tampering) | |
| `minimal` | Linking, encrypted check-ins, key rotation and removal with only Python and `cryptography`. Run it with a distro's own `python3` to check that distro's packaged library | |
| `hub_service` | The hub run the way the installers run it: its own process, the password in its data folder, a log file, private files only readable by the hub's user | |
| `screen` | Pictures and text on the Pi's screen: letterboxing, phone-photo rotation, 16- and 32-bit pixels, padded rows, blanking | Pillow |
| `linking` | Discovery, link codes, the encrypted link, and attacks on it: wrong codes and lockout, nothing readable on the wire, replayed, changed or forged messages, a fake hub, the hub moving to a new address, removing and re-linking, two Pis with the same name, Add by IP | Pillow |
| `features` | The dashboard end to end: picture sets, uploads, schedules, event dates, Turn on/off now, logins, and the hub keeping its data | Pillow |
| `restart` | Restart Pi: the command arrives once, no restart loops, clear refusals | Pillow |
| `updates` | Updates from GitHub Releases (a stand-in GitHub on this computer): the hub downloads and checks a release, its helper installs it and goes back if it doesn't start; a Pi installs the hub's version, shows the log on its screen and goes back if it doesn't check in; bad checksums; Roll back | Pillow |
| `wifi` | A Pi's Wi-Fi from its Settings, with `fake_nmcli.py` standing in for NetworkManager: looking for networks; joining one with a wrong password (goes back), one that can't reach the hub (goes back), the right one, a saved one, a hidden one, odd names and WPA3; WPA-Enterprise and WEP refused; forgetting; one change at a time; a switch cut short by a restart; passwords never kept by the hub, logged, or put on a command line | |
| `videos` | Videos with the real ffmpeg: uploads in pieces (out of order, too big, cancelled), conversion (size, frame rate, tall phone videos, HDR, files that aren't videos, deleting one mid-way), playing them in the dashboard in parts; a Pi downloading in pieces, carrying on after a stop, a bad checksum, playing them in turn with the pictures, a video that won't play, Turn off now, older Pis getting a still; Export and Import, and imports that are refused | Pillow, ffmpeg |

## Trying the dashboard without a Pi

```
python tests/demo.py
```

This starts a hub and three simulated Pis. Open the dashboard at
`http://127.0.0.1:18770` (password `demo`), and the simulated TVs at
`http://127.0.0.1:18769`, where the link codes appear. `lobby-left` and `cafe-tv` show up
under **Nearby Pis** by themselves. `hall-tv` doesn't: add it with **Add one by IP address**
and `127.0.0.1`. Press Ctrl+C to stop.

## What the tests don't cover

The real hardware: HDMI-CEC with an actual TV, the Pi's real framebuffer, and the install
scripts (`setup.sh`, `setup-hub.sh`, `setup-hub-windows.ps1`) on a real Pi, Proxmox
container or Windows PC.
