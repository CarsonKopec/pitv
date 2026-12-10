# Lobby TVs

Each TV in the lobby has a Raspberry Pi plugged into its HDMI port. The Pi turns the TV on
and off over the HDMI cable (HDMI-CEC) and shows pictures and videos on it. You run all of
them from one dashboard in a web browser, on a phone or a computer:

- **Picture sets:** group pictures and videos into sets like "Sunday announcements", "Youth
  night" or "Welcome". Drag in as many as you like at once. Pictures are resized for the TV
  in your browser before they upload, so even big phone photos go up quickly. Videos are
  converted on the hub into what a Pi plays smoothly.
- **Export and Import:** download a set as a ZIP (its pictures and videos in order, with
  their dates), to keep or to bring into another hub.
- **Schedules:** each TV gets its own times, and each time says which sets to show.
  For example: Sunday 8:00 AM–1:00 PM shows "Sunday announcements" and "Welcome", and
  Wednesday 6:00–8:30 PM shows "Youth night". Outside its times, a TV goes to standby.
- **Event dates:** give a picture "show from" and "show until" dates, and the event poster
  stops showing by itself after the event.
- **Turn on now / Turn off now** for the moments that aren't on the schedule. The TV goes
  back to its schedule at the next scheduled change.
- **Settings for each Pi**, starting with its **Wi-Fi**: see the networks around it, pick one
  and type its password, all from the dashboard. If the Pi can't reach the hub through the new
  network, it goes back to the one it was on by itself.
- **Linking with a code, like AirPlay:** a new Pi shows up on the dashboard by itself with
  its name, IP address and details. Click **Link**, type the code that appears on its TV,
  and from then on everything between the hub and that Pi is end-to-end encrypted.

The dashboard lives on the **hub**: a Proxmox container, a Windows PC that stays on, any
Debian/Ubuntu machine, or one of the Pis.

```
           phone / laptop  ──  http://<hub>:8080   (dashboard password)
                                  │
             ┌────────────────────┴────────────────────┐
             │ hub: dashboard + all pictures + all      │
             │ schedules (Proxmox LXC, Windows PC, Pi)  │
             └────────────────────┬────────────────────┘
       every 5 seconds each Pi checks in over its own encrypted link
             ┌───────────────┬────┴──────────┬───────────────┐
         Pi (tvpi)     Pi (lobby-left)  Pi (lobby-right)   ...
           │ HDMI            │ HDMI           │ HDMI
          TV 1              TV 2             TV 3
```

Each Pi keeps its own copy of its pictures and schedule. If the hub or the network goes
down, the TVs keep following their schedules. Changes made on the dashboard reach them when
the connection comes back.

## Setting up

**Every Pi needs:**

- Raspberry Pi OS **Lite** (Bookworm or newer; Bullseye works too). Use the newest
  Raspberry Pi Imager.
- In Imager's settings, a **different hostname** for each Pi (this is the TV's name on the
  dashboard until you rename it, for example `lobby-left` or `cafe-tv`). Also set the
  church Wi-Fi, SSH, and the right **time zone**, because schedules use the Pi's clock.
- HDMI-CEC turned on in the TV's settings (Samsung *Anynet+*, LG *SimpLink*, Sony
  *Bravia Sync*, and so on; see Troubleshooting).

Set up the hub first, using **one** of the options below, then the Pis.

### Option A: a container on a Proxmox server

The hub is small: 1 CPU core and 512 MB of memory are plenty. Disk space is for pictures,
about half a megabyte each, so 8 GB holds thousands.

1. **Get a template.** In Proxmox, click your storage (usually *local*) → **CT Templates**
   → **Templates**, and download **debian-12-standard** (or a newer Debian, or Ubuntu).
2. **Create the container** with **Create CT**:
   - Hostname: for example `lobby-hub`. Leave *Unprivileged container* ticked.
   - Template: the one you downloaded. Disk: 8 GB. CPU: 1 core. Memory: 512 MB.
   - Network: bridge `vmbr0` (or whichever bridge your Pis' network is on; set the VLAN tag
     if the Pis are on a VLAN). IPv4: DHCP, or a static address.
   - After it's created, under **Options**, set **Start at boot** to *Yes*, then start it.
3. **Copy the `pi-tv` folder into it.** From your PC (PowerShell), copy it to the Proxmox
   server itself, using the server's IP address:

   ```
   scp -r pi-tv root@192.168.1.10:/root/
   ```

   Then in the Proxmox web page, open the server's **Shell** and run these, with your
   container's ID (shown next to its name, like `120`) instead of `120`:

   ```
   pct exec 120 -- mkdir -p /root/pi-tv
   for f in tvctl.py dashboard.html setup-hub.sh; do pct push 120 /root/pi-tv/$f /root/pi-tv/$f; done
   pct enter 120
   ```

4. **Install the hub**, now inside the container:

   ```
   cd /root/pi-tv
   bash setup-hub.sh
   ```

   It installs Python and its cryptography library, then asks two things:
   - **The time zone** where the TVs are, for example `America/Chicago`. Containers often
     start on UTC; the hub has to use the same time zone as the Pis, or schedules and
     **Turn on now** run at the wrong times.
   - **A dashboard password.** This is only for people opening the dashboard. The Pis
     don't use it.

   The hub then runs as its own user (`lobbytv`, not root) and starts at every boot. At the
   end the script prints the dashboard address, like `http://192.168.1.30:8080`.
5. **Give the container a fixed address**: a DHCP reservation in your router, or a static
   IP in the container's **Network** settings. The Pis find the hub again by themselves if
   its address changes, but your bookmark won't.

The container has to be on the **same network as the Pis** (the same bridge and VLAN) for
new Pis to show up by themselves. If it isn't, it still works: use **Add one by IP
address** on the dashboard. If you turned on the Proxmox firewall for the container, allow
TCP 8080 and UDP 47810 in.

### Option B: a Windows computer as the hub

Use a computer that stays on and is connected to the same network as the Pis.

1. Install Python 3 from https://www.python.org/downloads/. The default options are fine.
2. Copy the `pi-tv` folder onto that computer.
3. Open PowerShell in that folder (in File Explorer, Shift + right-click the folder, then
   *Open PowerShell window here*) and run:

   ```
   powershell -ExecutionPolicy Bypass -File .\setup-hub-windows.ps1
   ```

   Windows asks for administrator rights. The script installs Python's cryptography
   library, asks you to choose a dashboard password, sets the hub to start whenever the
   computer boots (even if nobody logs in), opens the firewall for your local network
   (TCP 8080 for the dashboard, UDP 47810 so Pis can announce themselves), and offers to
   stop the computer from sleeping. At the end it prints the dashboard address.
4. In your router, reserve that IP address for the computer (a "DHCP reservation"), so
   your bookmark keeps working.

If the script warns that the network is *Public*, open **Settings → Network & internet**,
click the Wi-Fi or Ethernet connection, and set it to **Private**. Otherwise Windows blocks
the Pis.

The hub keeps everything in `C:\ProgramData\LobbyTVs\data` (only administrators can open
it, because it holds the hub's private key), and its log is `hub.log` in that folder. It
runs as the scheduled task **Lobby TVs hub** in Task Scheduler.

### Option C: any Debian or Ubuntu machine, or one of the Pis

`setup-hub.sh` works the same on a VM, a spare PC, or a Pi (which then also runs its own
TV if you run `setup.sh` on it too):

```
cd pi-tv
sudo bash setup-hub.sh
```

Add `--port 80` to use another port for the dashboard.

### Then, on every Pi

Copy the folder to the Pi from your PC (PowerShell). Change the user and hostname for each Pi:

```
scp -r pi-tv <your-user>@lobby-left.local:
```

Then on the Pi:

```
cd pi-tv
sudo bash setup.sh
```

No password and no hub address: that's what linking is for. If the script says to reboot,
do that once with `sudo reboot`. The Pi's TV then shows **Ready to link** with the Pi's
name.

### Linking a Pi

1. Open the dashboard and log in. Within a few seconds the Pi appears under **Nearby Pis**,
   with its name, IP address, model, operating system, temperature and free space.
2. Click **Link** next to it. The Pi turns its TV on and shows a **6-digit code**.
3. Type the code into the dashboard and click **Link**.

The Pi moves to your TVs and starts following its schedule. A wrong code leaves you
3 tries; a code lasts 5 minutes. If a Pi doesn't show up by itself (some networks block the
announcement, or the hub is on another network), click **Add one by IP address** and type
the address shown on its TV.

### Updating

From version 3.2, you update from the dashboard. New versions come from this project's
[GitHub Releases](https://github.com/CarsonKopec/pitv/releases): the hub checks every 6
hours, or when you click **Check for updates** in the **Updates** box at the top of the TVs
tab.

1. Click **Update hub to …**. The hub downloads the release, checks that it starts, keeps
   the version it has, installs the new one and restarts. The dashboard goes away for about
   a minute and comes back on the new version. If the new version doesn't answer within a
   minute, the hub goes back to the one before by itself.
2. Click **Update TVs to …** (or **Update to …** on one TV's card). Each Pi gets the hub's
   version over the encrypted link, so the Pis don't need internet access. Its TV shows the
   update's log on screen as it goes, and so does its card. If something fails, the log stays
   on that TV for 10 minutes and on its card, and the Pi keeps its old version. If the new
   version doesn't check in with the hub within 3 minutes after restarting, the Pi goes back
   to the one before by itself, and its TV shows what happened.
3. **Roll back** (for the hub in the Updates box, for a Pi on its card) goes back to the
   version that was there before the last update.

What's needed for that:

- **The hub** needs internet access to reach GitHub, and `setup-hub.sh` from version 3.2 or
  newer run once: that sets up the small helper that installs updates as root (the hub runs as
  its own user and can't change its own program). A Windows hub can't update itself yet:
  download the release and run `setup-hub-windows.ps1` again; it still updates the TVs.
- **Each Pi** needs version 3.2 or newer installed once by hand. Until then its card says it
  can't update from here.
- **Version 3.3 adds videos**, which need ffmpeg on the hub and mpv on each Pi. Updating from
  the dashboard only replaces tvctl itself: run `apt install ffmpeg` on the hub once (a Pi
  installs mpv by itself). See [Videos](#videos).

Updating by hand works as before: download the files and run the same setup command again
(`setup-hub.sh` or `setup-hub-windows.ps1` on the hub, `setup.sh` on each Pi). Links and
passwords are kept. Update the hub first, then the Pis.

To publish a new version: change `VERSION` in `tvctl.py`, then make a GitHub release whose
tag is that version with a `v` in front (`v3.3`). Releases marked as pre-releases or drafts
aren't offered. Set `TV_UPDATE_CHECK=off` on the hub to stop it checking GitHub by itself.

**Updating from version 2.x** (password pairing): update the hub first. A Pi that was the
hub: run `sudo bash setup-hub.sh` on it once, so the hub moves to its own user. Then run
`sudo bash setup.sh` on every Pi. Each Pi forgets the old password and shows *Ready to
link*: link it once as above. A Pi with the same hostname gets its old TV back, with its
name and schedule; until then that TV's card says *No Pi linked to this TV*.

**Moving the hub into a Proxmox container:** set up the container (Option A), then stop the
new hub with `systemctl stop tvctl-hub`, copy everything from the old hub's data folder
(`C:\ProgramData\LobbyTVs\data` or `/var/lib/tvctl-hub`) into `/var/lib/tvctl-hub` in the
container, and run `bash setup-hub.sh` again (press Enter to keep the password). Stop the
old hub. If the old hub was already on version 3, its `identity.key` came along, and the
linked Pis follow the hub to its new address by themselves, as long as it's on the same
network. If it isn't (a different subnet or VLAN), run `sudo tvctl set-hub NEW-ADDRESS` on
each Pi, for example `sudo tvctl set-hub 192.168.0.56`.

## Using the dashboard

1. **Pictures & videos tab:** click **+ New picture set** and name it. Drag pictures and
   videos onto the set, or click **Choose files**. On a phone you can pick several from your
   camera roll. For an event, open *Only show the next ones between certain dates* before you
   add them.
2. Click a picture or video to rename it, change its dates, move it earlier or later, move it
   to another set, or delete it. On a computer you can also drag them to reorder them. Each
   set has a setting for how long each picture stays on screen; a video plays to its end.
   See [Videos](#videos) for what happens to a video after it uploads.
3. **Export** on a set downloads it as a ZIP. **Import a set** (at the top of the tab) adds
   a set from such a ZIP, on this hub or another one, as a new set next to the ones you have.
4. **TVs tab:** click **Edit name and schedule** on a TV. Give it a friendly name, then
   **+ Add a time** for each stretch it should be on: pick the days, the times and the
   picture sets. Save.
5. Each TV card shows what the TV is doing right now, which picture or video is up, whether
   the TV answered, the Pi's model, temperature and free space, a video it's downloading, and
   any problem the Pi reports.
6. **Restart Pi** (bottom right of a TV card) restarts that Pi, for when it's acting up
   but still online. A Pi that is already **Offline** can't get the message, so the button
   is grayed out. Unplug that Pi's power for a few seconds and plug it back in instead.
7. **Settings** on a TV card shows what its Pi is (model, system, MAC address) and lets you
   change its Wi-Fi. See [Changing a Pi's Wi-Fi](#changing-a-pis-wi-fi).
8. **Remove this TV** (in **Edit name and schedule**) deletes the TV and its schedule and
   unlinks its Pi: the next time the Pi checks in, it forgets the hub, turns its TV off and
   shows *Ready to link* again.

## How linking and encryption work

- **Each Pi and the hub have their own private key**, made the first time they start. It
  never leaves the device (on a Pi: `/var/lib/tvctl/identity.key`; on the hub:
  `identity.key` in the data folder).
- **The code never crosses the network.** When you type it, the hub and the Pi prove to
  each other that they know the same code using SPAKE2, a "password-authenticated key
  exchange", the same idea as the code pairing in AirPlay and HomeKit. Someone listening on
  the Wi-Fi learns nothing from it, and someone pretending to be the Pi or the hub gets one
  guess per code. 3 wrong tries use up a code; after 10 wrong codes in a row, linking pauses
  for 10 minutes.
- **What the code protects is the exchange of the two public keys.** From then on the Pi
  only accepts that hub, and the hub only accepts that Pi. A fake hub on the network gets
  nothing, even if it copies the real hub's settings.
- **Every connection starts with a fresh key exchange**, signed by both devices' keys (the
  same approach as Signal's X3DH handshake). New keys are made at least every 30 minutes,
  and old ones are thrown away, so a key stolen later can't unlock earlier traffic
  (*forward secrecy*). Signal also changes keys with every message (its "double ratchet");
  that isn't needed here.
- **Everything between the hub and a Pi is encrypted and signed** with ChaCha20-Poly1305:
  schedules, pictures, picture names, the Pi's status, and Restart Pi. Each message is
  numbered, so one recorded and sent again is refused, and a changed message is refused.

What it doesn't cover: the **dashboard** in your browser is protected by its password but
is plain HTTP, and the hub stores the pictures as normal files (it has to show them on the
dashboard). Keep the dashboard on your own network (see *Good to know*).

**Updates** run code as root on the hub and on every Pi, so whoever can publish a release on
the GitHub repository, or knows the dashboard password and can reach it, can change what
runs on them. The hub only installs releases from that one repository, downloaded over
HTTPS, and each Pi only takes its update from its own hub, over the encrypted link and with
a checksum for each file. Keep two-factor sign-in on the GitHub account.

**Network ports**, if you have a firewall between the hub and the Pis:

| Port | On | What for |
| --- | --- | --- |
| TCP 8080 | hub | the dashboard, and the Pis' encrypted check-ins |
| UDP 47810 | hub | Pis waiting to be linked announce themselves (broadcast) |
| TCP 47812 | Pi | the hub's Link request and the code check |
| UDP 47811 | Pi | the hub's beacon, so linked Pis find it if its address changes |

### Videos

After a video uploads, the hub converts it once, with ffmpeg, into what a Pi Zero 2 W plays
smoothly with its hardware video decoder: H.264 in an MP4, at most 1920x1080 (never bigger
than it was) and 30 frames a second. Its tile says *Converting for the TVs* until that's
done, which takes about as long as the video, or less. iPhone videos (HDR) get their colours
mapped for a normal TV. Location and other details in the file are dropped.

Then each TV that shows the set downloads the video, a piece at a time, while it keeps
showing its pictures. Its card says how far along it is, and the video joins the slideshow
when it's all there and has passed its checksum. A video plays to its end, then the next
picture or video shows. Videos play **without sound** unless you tick *Play its sound on
the TVs* on the video: then the sound comes out of the TV, at the TV's own volume.

What's needed:

- **On the hub:** ffmpeg. `setup-hub.sh` installs it; if the hub was updated from the
  dashboard from an older version, run `apt install ffmpeg` in its container (as root) once.
  The dashboard says when it's missing. On a Windows hub, download ffmpeg from
  https://ffmpeg.org/download.html and put `ffmpeg.exe` and `ffprobe.exe` (and any `.dll`
  files next to them) in `C:\ProgramData\LobbyTVs\data\ffmpeg`.
- **On each Pi:** the mpv video player. `setup.sh` installs it, and a Pi installs it by itself
  the first time it has a video to play (its card says so; it takes a few minutes and needs
  internet access). If that doesn't work, run `sudo apt install mpv` on it.
- **Room:** a converted video is about 1 MB per second at most, so a 2-minute video is up to
  about 120 MB. Uploads go up to 4 GB each (`TV_MAX_VIDEO_MB` on the hub to change that).
  Check the free space on each TV's card. A video that's taken out of a TV's sets stays on
  that Pi for a day (in case it comes back, as after *Turn off now* then *Turn on now*), or
  until it needs the room.

Videos upload in 16 MB pieces, so a hub behind Cloudflare (which takes at most 100 MB in one
request) is fine, and an upload carries on after a short drop in the connection.

A hub or Pi on a version before 3.3 shows a still from each video instead of the video.

### Changing a Pi's Wi-Fi

Click **Settings** on the TV's card, then **Look for networks**. Within a few seconds you see
the networks that Pi can see from where it is, strongest first, with the one it's on marked
*Connected*. Click one, type its password (a saved one needs none) and click **Join**. For a
network that hides its name, use **Other network…** and type the name exactly.

The Pi then:

1. switches to the new network (the TV keeps showing its pictures; its card may say
   *Switching Wi-Fi* and go offline for up to a minute),
2. checks that it can reach the hub through it, for up to 90 seconds,
3. keeps it if it can: from then on it's the first network the Pi joins, also after a restart.
   If the password was wrong or the hub can't be reached through it (a guest network that's
   kept apart from the rest, for example), the Pi goes back to the network it was on by
   itself, and Settings says what happened.

**Saved on this Pi** lists the networks it joins by itself when it can't find the one it's on.
**Forget** removes one.

Good to know:

- The password goes to the Pi over its encrypted link. The hub keeps it in memory only until
  the Pi has it, and doesn't write it down or log it. On the Pi it's saved the way Raspberry
  Pi OS saves any Wi-Fi password: in a NetworkManager file only root can read.
- This needs Raspberry Pi OS Bookworm or newer (which uses NetworkManager) and tvctl 3.3 or
  newer on the Pi. Networks that need a username as well as a password (WPA-Enterprise, as
  in some offices and schools) and the old WEP security can't be set up from the dashboard.
- A Pi Zero 2 W only sees 2.4 GHz networks, so a 5 GHz-only network won't be in its list.
- To stop Wi-Fi changes from the dashboard on a Pi, put `TV_NMCLI=off` in its
  `/etc/tvctl.env` and run `sudo systemctl restart tvctl`.

## Good to know

- **Ended pictures** stay in their set (grayed out, marked *Ended*) until you delete them,
  so you can reuse a poster next year by changing its dates.
- **New pictures and videos show up by themselves:** a TV checks in with the hub every 5
  seconds, so something new joins the slideshow at its place in the set within a few seconds
  (a video once it has downloaded). The TV doesn't need to be turned off and on, and neither
  does the Pi. Deleting one takes it off the TVs just as quickly.
- **Backups:** everything the hub knows is in one folder: `/var/lib/tvctl-hub` on Linux and
  in a Proxmox container (Proxmox's own backup of the container covers it), or
  `C:\ProgramData\LobbyTVs\data` on Windows. Copy it somewhere safe now and then, and keep
  the copy private: it contains the hub's private key. Restoring it keeps every Pi linked;
  without it, every Pi has to be linked again.
- **Security:** only someone with the password can use the dashboard. If the church has an
  open guest Wi-Fi, put the hub and the Pis on the staff network if you can. Don't expose
  port 8080 to the internet. If you want to reach the dashboard from home, a VPN like
  Tailscale or WireGuard is the safe way.
- **Logs:** `journalctl -u tvctl -f` on any Pi; `journalctl -u tvctl-hub -f` on a Linux hub;
  `hub.log` in the data folder on a Windows hub.
- **On a Pi, over SSH:** `sudo tvctl check` (is it linked, and can it reach the hub),
  `sudo tvctl on`, `sudo tvctl off`, `sudo tvctl status`, `sudo tvctl set-hub ADDRESS`
  (the hub moved: use it at this address), and `sudo tvctl unlink` (forgets the hub, so it
  can be linked again, for example to a new hub).

## Troubleshooting

**A Pi lost its Wi-Fi** (its card says *Offline*, and Settings can't reach it). If you just
changed its network from Settings, give it two minutes: it goes back by itself if the new one
didn't work. If the router's Wi-Fi name or password changed, the Pi can't get on by itself:
plug a keyboard into it (the TV shows a login prompt after you press a key, or use
Ctrl+Alt+F2), log in and run `sudo nmtui` (choose *Activate a connection*), or
`sudo nmcli device wifi connect "NETWORK NAME" password "PASSWORD"`. Before changing the
router's password, it's easier to put each Pi on another network the hub can be reached
through (from Settings), then move it back once the router has its new password.

**A video says *Couldn't convert this video*.** Click it to see why. A file without video in
it, or one ffmpeg can't read, can't be converted: export it again from the program that made
it (as MP4 if it offers that) and upload that. If it says ffmpeg is missing, see
[Videos](#videos).

**A TV plays pictures but not videos.** Look at its card. *Can't play videos: the video
player (mpv) isn't installed* means the Pi couldn't install mpv by itself: run
`sudo apt install mpv` on it. *Couldn't play the video …* shows what mpv said; that video is
skipped for 10 minutes while the rest carry on. To see more, run
`journalctl -u tvctl -n 50` on the Pi. A video with sound that plays silently: check that the
TV isn't muted, then try `TV_AUDIO_DEVICE=alsa/hdmi:CARD=vc4hdmi,DEV=0` in `/etc/tvctl.env`
on the Pi and `sudo systemctl restart tvctl` (`mpv --audio-device=help` lists the choices).

**A Pi doesn't show up under Nearby Pis.** Check that its TV says *Ready to link* (if it
shows pictures, it's already linked to a hub: run `sudo tvctl unlink` on it first). Then
click **Add one by IP address** and type the address shown on its TV. If that fails too,
the hub can't reach the Pi on TCP 47812: check that they're on the same network, and the
Proxmox or Windows firewall.

**"That code didn't match."** Type the code that's on that Pi's TV right now. Each click on
**Link** makes a new code. After 3 wrong tries, click **Link** again for a new one.

**"Too many wrong codes" / linking is paused.** Wait 10 minutes, or restart the Pi.

**The Pi says the hub "doesn't know this Pi".** The TV was removed while the Pi was off for
a long time, or the hub's data was restored from an old backup. On the Pi, run
`sudo tvctl unlink`, then link it again.

**The Pi says something "couldn't prove it's the hub".** Something answered at the hub's
address without the hub's key: usually a hub that was reinstalled without its old data
folder. If that's what happened, run `sudo tvctl unlink` on each Pi and link them to the
new hub. If not, someone may be impersonating the hub; the Pi refuses it either way.

**A TV doesn't turn on or off.** On that Pi, run `cec-ctl -d /dev/cec0` and look at
*Physical Address*:

- Something like `1.0.0.0` means CEC is working.
- `f.f.f.f` means the Pi can't see the TV. Check the cable and adapter (some cheap
  mini-HDMI adapters leave out the CEC wire), and turn on the TV's quick-start or instant-on
  option.

If the address looks fine, turn on the TV's separate "turn TV on with device" setting
(LG *Auto Power Sync*, Sony *TV Auto Power On*). CEC names by brand: Samsung *Anynet+*,
LG *SimpLink*, Sony *Bravia Sync*, Philips *EasyLink*, Panasonic *VIERA Link*,
Sharp *Aquos Link*, Toshiba *CE-Link*, TCL *T-Link*, Hisense and Vizio *CEC*.

**The Pi says it "can't reach the hub at" an address that isn't the hub's.** The hub moved
to another address, or the address the Pi linked from doesn't reach the hub from the Pi's
side (a hub with two networks, or a router in between). From version 3.1, the hub tells
each Pi all its addresses, including the one you open the dashboard at, and the Pi tries
the others when one stops answering. On the same network, the hub's beacon also brings Pis
to a new address. Otherwise, tell the Pi where the hub is, using the address you open the
dashboard at:

```bash
sudo tvctl set-hub 192.168.0.56
```

It checks the hub's key first, so it only switches to the hub this Pi is linked to. If it
says something else answered there, the hub was reinstalled without its old data folder:
run `sudo tvctl unlink` and link the Pi again.

**The hub is behind a proxy such as Cloudflare or nginx** (for example, the dashboard is at
`https://tv.example.org`). The Pis can use that address too, with
`sudo tvctl set-hub https://tv.example.org`: the link is end-to-end encrypted, so the proxy
only passes sealed messages along. The proxy has to pass everything under `/api/player/` on
to the hub. If `sudo tvctl check` says something "answered 403 Forbidden instead of the hub",
the proxy refused the Pi. Versions before 3.2 sent Python's default User-Agent, which
Cloudflare's *Browser Integrity Check* refuses (its error 1010): update the Pi. Where the Pi
can reach the hub's own address on your network, that's simpler and keeps working when the
internet is down.

**A TV shows "Offline" on the dashboard.** The Pi has no power, no network, or can't reach
the hub. On that Pi, run `sudo tvctl check`. On a Windows hub, check that the computer is
awake and its network is set to Private.

**"This Pi's time zone seems to differ from the hub's"** or **"This Pi's clock is … minutes
off."** Set the Pi and the hub to the same time zone: on the Pi with `sudo raspi-config` →
Localisation Options, on a Linux hub with `sudo timedatectl set-timezone America/Chicago`
(your zone), then `sudo systemctl restart tvctl-hub`. A clock that is minutes off means the
Pi can't get the time from the internet.

**"It hasn't come back since the restart."** The Pi didn't check in within 5 minutes of
**Restart Pi**. Unplug its power for a few seconds and plug it back in.

**The dashboard won't open.** Make sure the hub is running: `systemctl status tvctl-hub` on
Linux, or in Task Scheduler on Windows (right-click **Lobby TVs hub** → **Run**). Its log
says why it stopped.

**The TV says "no signal" after the Pi sits on its text console for a while.** Linux blanks
an idle console after about 10 minutes, and on a Pi that switches the HDMI signal off. tvctl
turns this off whenever it runs, and `setup.sh` turns it off for good from the next boot
(`consoleblank=0`). So if you see the console at all, tvctl isn't running: check
`systemctl status tvctl` and `journalctl -u tvctl -n 30`. If you haven't rebooted since
setup, do that once. To check the setting, `cat /sys/module/kernel/parameters/consoleblank`
should print `0`.

**There's no picture, or you see login text.** The Pi has to boot to the console, not the
desktop. Check that `ls /dev/fb0` finds the framebuffer.

**The resolution is wrong.** In `/boot/firmware/cmdline.txt`, change
`video=HDMI-A-1:1920x1080@60D` (for example to `1280x720@60D`) and reboot.

**A TV jumps to the Pi every time the Pi reboots.** Add `hdmi_ignore_cec_init=1` to
`/boot/firmware/config.txt`.

## Tests

`python tests/run_all.py` runs the tests on any computer, with a real hub and simulated Pis
(no Pi or TV needed), and `python tests/demo.py` lets you try the dashboard and linking
without any hardware. See [tests/README.md](tests/README.md).

## Uninstalling the hub

On Linux or in the container:

```
systemctl disable --now tvctl-hub tvctl-hub-update.path
rm /etc/systemd/system/tvctl-hub.service /etc/systemd/system/tvctl-hub-update.*
userdel lobbytv
```

Then delete `/var/lib/tvctl-hub` if you don't need the pictures anymore (Export the sets
you want to keep first).

On Windows, in PowerShell as administrator:

```
Unregister-ScheduledTask -TaskName 'Lobby TVs hub' -Confirm:$false
Remove-NetFirewallRule -DisplayName 'Lobby TVs hub', 'Lobby TVs hub (finding Pis)'
```

Then delete `C:\ProgramData\LobbyTVs` if you don't need the pictures anymore.
