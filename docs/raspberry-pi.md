# AMPI on a Raspberry Pi

*Deutsch: [raspberry-pi.de.md](raspberry-pi.de.md)*

A Raspberry Pi 3B or newer is enough to run AMPI around the clock. The Pi only collects the printer data and serves
the web UI; you open AMPI on your phone, tablet or PC. Speech and AI do not run on the Pi: they run in the browser
or on the server or AI provider you choose.

> AMPI 0.3.0 runs on a tester's Raspberry Pi 3B (Raspberry Pi OS Lite 64-bit, installed with pipx as below, without
> Docker). The figures below still come from measurements on a PC and a Linux server. If you run AMPI on a Pi,
> please tell us how it goes in the
> [Discussions](https://github.com/apohl23-oss/ampi/discussions).

## What you need

| What | Notes |
|---|---|
| Raspberry Pi 3B, 3B+, 4 or 5 | with its power supply |
| microSD card, 16 GB or more | or a USB SSD |
| Raspberry Pi OS Lite **64-bit** (Bookworm or newer) | Bookworm ships Python 3.11, which AMPI needs. 32-bit works with the Python install below, but not with Docker. |
| Network | The Pi must reach your printers. A cable is more reliable than Wi-Fi (the Pi 3B only has 2.4 GHz Wi-Fi). |

## What to expect on a Pi 3B

| Task | On a Pi 3B |
|---|---|
| Monitoring, announcements, history | no problem: AMPI needs about 50 MB of memory with four printers |
| G-code check | slower than on a PC: a 50 MB file takes about 5 s on a current laptop, so expect up to a minute on a Pi 3B. While checking, AMPI briefly needs about twice the file size in extra memory. |
| Camera of Klipper printers, Bambu A1 and P1 | no problem: these printers deliver finished JPEG images |
| Camera of Bambu X1, H2 and P2 | works, but costs CPU time: while the overview is open, AMPI starts `ffmpeg` every 5 seconds per printer to decode one image from the video stream. With several of these printers, or several open browsers, a Pi 4 or 5 is the better choice. |

## 1. Prepare the Pi

1. Write **Raspberry Pi OS Lite (64-bit)** to the card with the [Raspberry Pi Imager](https://www.raspberrypi.com/software/).
   In the Imager's settings, set a host name (e.g. `raspberrypi`), a user name and password, your Wi-Fi if you
   need it, and **enable SSH**.
2. Start the Pi and log in from your PC:

   ```
   ssh <user>@raspberrypi.local
   ```

3. Bring the system up to date:

   ```
   sudo apt update && sudo apt full-upgrade -y
   ```

Tip: give the Pi a fixed address in your router (DHCP reservation), so you always find AMPI at the same address.

## 2. Install AMPI

```
sudo apt install -y pipx git ffmpeg
pipx ensurepath
```

Log out (`exit`) and log in again, so the shell finds programs installed by `pipx`. Then:

```
pipx install git+https://github.com/apohl23-oss/ampi
ampi --version
```

On a Pi 3B the install takes a few minutes. `ffmpeg` is only needed for the camera of Bambu X1, H2 and P2 printers.

## 3. Start AMPI automatically

```
ampi install --host 0.0.0.0 --no-shortcuts
sudo loginctl enable-linger $USER
```

- `--host 0.0.0.0` makes AMPI reachable from the other devices on your network.
- `--no-shortcuts` leaves out the menu and desktop entries that a Pi without a desktop does not need.
- `enable-linger` starts AMPI when the Pi boots, without anyone logging in.

Check that it runs: `systemctl --user status ampi` should show `active (running)`.

## 4. Open AMPI and sign in

1. On your PC or phone, open `http://raspberrypi.local:8770` – or the Pi's IP address, e.g.
   `http://192.168.1.50:8770` (`hostname -I` on the Pi shows it).
2. AMPI listens on the network, so it created an access token on its first start. Show it on the Pi with
   `ampi token` and sign in with it. Under **Settings → Server** you can change it.
3. Add your printers as described in the [setup guide](setup.md#3-add-your-printers).

To reach AMPI from your phone when you are away, install Tailscale on the Pi as described in the
[setup guide](setup.md#6-use-it-from-your-phone-with-tailscale). AMPI then only needs to listen on the Pi itself:
`ampi install --host 127.0.0.1 --no-shortcuts`.

## 5. Update

AMPI asks GitHub several times a day for new versions and shows them in a bar at the top. **Update now** installs the
new version into its pipx environment by itself and restarts; on a Pi 3B that takes a few minutes. It never updates
while a printer prints or preheats.

By hand, or once for a version without the update bar:

```
pipx reinstall ampi
systemctl --user restart ampi
```

An update never touches your data folder `~/.local/share/ampi`, and before each update AMPI saves a backup in its
subfolder `backups/`. `ampi backup --out ~/` writes one to take elsewhere; `ampi restore FILE` (after
`systemctl --user stop ampi`) or Settings → Backup in the web UI brings it back.

## Kiosk without a desktop

For a small touch screen permanently beside the printer – the common 5-inch, 800x480 one – AMPI can run
as a kiosk: cage (a minimal Wayland compositor) shows Chromium full-screen, with no desktop and no X
server. AMPI's own on-screen keyboard (Settings -> Appearance, or `?kiosk=1` below) replaces any
third-party keyboard extension.

seatd is required: with logind alone the kiosk session never becomes active and cage gives up after
10 seconds. Install and enable it:

```
sudo apt install cage seatd chromium
sudo systemctl enable --now seatd
```

Start cage from your own session or autostart, as you prefer (seatd's `seat` group and the Pi OS
variant decide the rest, so no ready-made service unit is printed here – a wrong one is worse than
none). The Chromium command, with AMPI's address as the example form:

```
cage -- chromium --kiosk --ozone-platform=wayland --touch-events=enabled \
  --autoplay-policy=no-user-gesture-required --disable-features=Translate,TranslateUi \
  --lang=en-GB http://192.168.1.50:8770/?kiosk=1
```

Match `--lang` to the AMPI UI language. Opening AMPI with `?kiosk=1` turns AMPI's on-screen keyboard on
for this browser; `?kiosk=0` (or Settings -> Appearance) turns it off again. Cage has no
wlr-layer-shell, so classic Wayland on-screen keyboards such as wvkbd cannot run there – AMPI's
keyboard is the way.

Signing in without a keyboard: on the login screen choose "Sign in from another device", then approve
the short code from a signed-in phone or a device with full access (see
[ADR 0008](adr/0008-signing-in-a-screen.md)). Never type the access token on the kiosk.

SD cards fail, usually without warning. Keep a backup off the card – `ampi backup` on a timer, for
example once a day by crontab (choose a destination that is not on the same card, or the backup is
pointless):

```
0 3 * * * /home/pi/.local/bin/ampi backup --out /mnt/backup-drive/ampi
```

Or use an SSD instead of the card in the first place.

## Alternative: Docker

Only on a **64-bit** system – the image exists for `amd64` and `arm64`. Docker needs extra memory itself, so on a
Pi 3B the Python install above is the lighter choice. Install Docker as described for
[Debian](https://docs.docker.com/engine/install/debian/), then:

```
docker run -d --name ampi --restart unless-stopped -p 8770:8770 \
  -e TZ=Europe/Berlin -v ~/ampi-data:/data ghcr.io/apohl23-oss/ampi:latest
```

The image includes `ffmpeg`. In the container AMPI listens on the network, so it creates an access token on its
first start: `docker exec ampi ampi token` shows it. Update with `docker pull ghcr.io/apohl23-oss/ampi:latest`, then remove the container and start it
again with the same command; your data stays in `~/ampi-data`.

## Troubleshooting

| Problem | Solution |
|---|---|
| Access token forgotten | `ampi token` on the Pi (Docker: `docker exec ampi ampi token`). |
| `ampi: command not found` | Run `pipx ensurepath`, then log out and in again. |
| Other devices cannot reach AMPI | Install with `--host 0.0.0.0` (step 3). `ss -ltn \| grep 8770` must show `0.0.0.0:8770`. |
| No camera image from an X1, H2 or P2 | Install `ffmpeg`, then `systemctl --user restart ampi`. "LAN liveview" must be on at the printer. |
| AMPI does not start after a reboot | `sudo loginctl enable-linger $USER` (step 3). |
| Anything else | Look at the log: `journalctl --user -u ampi -e` or `~/.local/share/ampi/ampi.log`. |
