# Setting up AMPI

*Deutsch: [einrichtung.md](einrichtung.md)*

This guide takes you from a fresh install to a working setup with Klipper and Bambu Lab printers, access from
your phone and an installation that keeps your access data private. Every address, name and code below is an
example – use your own.

## 1. Choose where AMPI runs

AMPI has to reach your printers on the local network. Pick a computer that is on whenever you print.

| Where | Good for | Notes |
|---|---|---|
| Your desktop PC or laptop | trying it out | Announcements stop when the computer sleeps. |
| A small always-on PC or home server (Linux) | everyday use | Starts at boot, nothing to remember. |
| A NAS with Docker (e.g. Synology) | everyday use | See [Docker](../README.md#docker-and-synology). |
| A Raspberry Pi 3B or newer | everyday use, little power | See [Raspberry Pi](raspberry-pi.md). |

AMPI itself needs little: about 50 MB of memory with four printers; a G-code check briefly needs about twice the
file size on top. A local AI model needs a graphics card or a separate AI server; cloud AI needs only an API key.
All requirements: [System requirements](../README.md#system-requirements).

## 2. Install and first start

1. Install AMPI as described under [Install](../README.md#install). **On a Mac** the app is not notarized, so macOS
   blocks its first start: on macOS 15 (Sequoia) and later, open AMPI once, close the warning with **Done**, then
   click **Open Anyway** under **System Settings → Privacy & Security** and confirm. On macOS 13 and 14, right-click
   the app → **Open**.
2. Open `http://127.0.0.1:8770` on the same computer (or the start menu entry, or `ampi open`).
3. **Access token:** AMPI listens only on the computer itself until you change the host to `0.0.0.0`. From then
   on it never runs without an access token: it creates one on its first start, `ampi token` shows it. Under
   **Settings → Server** you can change it or add a monitoring token that can only watch.
   **Windows Firewall:** on the first start Windows asks whether AMPI may use the network (the printer search
   listens for answers). The search works either way. To open AMPI from other devices later (host `0.0.0.0`),
   choose **Allow** for private networks, or allow `ampiw.exe` afterwards under **Windows Security → Firewall &
   network protection → Allow an app through firewall**.
4. **Setup assistant:** on the first start Ampi opens and walks you through a system check, the printer search and
   the choice of AI. Whatever you skip there, the steps below do by hand; *Settings → Setup* opens the assistant
   again.

## 3. Add your printers

### Klipper / Moonraker (Snapmaker U1, Voron, Creality K1 …)

**Settings → Printers → Add printer → Klipper/Moonraker.** Enter the printer's address (for example
`192.168.1.50`) and port 80, or 7125 to talk to Moonraker directly. AMPI detects heads, bed, chamber, fans, light,
filament sensors and the camera on its own.

Snapmaker U1: switch on the built-in failure detection on the touchscreen or send

```
DEFECT_DETECTION_CONFIG MAIN_ENABLE=1 CLEAN_BED_ENABLE=1 NOODLE_ENABLE=1 RESIDUE_ENABLE=1
SET_PRINT_PREFERENCES FILAMENT_ENTANGLE_DETECT=1
```

### Bambu Lab (X1, P1, P2, A1, A1 mini, H2)

You need four things from the printer:

| What | Where to find it |
|---|---|
| IP address | printer screen: network or WLAN settings; or your router's device list |
| Serial number | printer settings under device information, in Bambu Studio's device tab, or on the sticker |
| Access code | printer screen: the "LAN Only" (or network) page – 8 characters |
| Model series | X1, P1, P2S, P3C, A1, A1 mini, H2D, H2S, H2C or H3C |

**Cloud mode or LAN mode?** In cloud mode AMPI only monitors the printer (status, temperatures, AMS, HMS
messages, camera) and Bambu Handy keeps working. To control it from AMPI – pause, temperatures, the device panel –
the printer must run in **LAN only mode with developer mode** enabled:

| Series | On the printer screen |
|---|---|
| X1, H2, P2S | Settings → "LAN Only" → enable LAN only mode → enable "Developer Mode" and confirm the notice |
| A1, A1 mini | Settings → "LAN Only Mode" → enable → "Developer Mode" → confirm the notice → "Enable" |
| P1 | Settings → WLAN → "LAN Only mode" → Yes → scroll down → "Developer Mode" → read the notice → Enable |

Then tick **Allow control (developer mode only)** for this printer in AMPI. In LAN only mode the printer is not connected to the Bambu
cloud: Bambu Studio and Home Assistant have to connect over LAN with the same access code.

If you renew the access code on the printer (the refresh symbol next to it), enter the new code in AMPI and in
every other program that connects to the printer.

### FlashForge Creator 5 / 5 Pro

1. On the printer: Settings → Network → **LAN Only** → switch LAN-only mode on and note the check code shown there.
2. **Settings → Printers → Add FlashForge printer:** IP address, serial number (printer settings under About or
   Network), check code and model.

AMPI uses the printer's own LAN interface, so no firmware mod is needed. It shows status, heads, bed, chamber,
filament and camera, and it can pause, cancel, set temperatures, switch the light and start files on the printer.
The device panel has no jog ring or extruder for this printer, because the interface cannot move it. Details and
limits: [README](../README.md#flashforge-creator-5--5-pro).

### RepRapFirmware (Duet)

**Settings → Printers → Add RepRapFirmware printer:** the address of Duet Web Control, the port (80 unless changed)
and the machine password if one is set with `M551`. AMPI finds out by itself whether the Duet is on the network
directly or runs with a Raspberry Pi (SBC mode). For a camera, enter the camera URL from the Duet Web Control
settings. Details and limits: [README](../README.md#reprapfirmware-duet).

### OctoPrint

**Settings → Printers → Add OctoPrint printer**, or the OctoPrint card in the setup assistant / printer search:
the address, the port (80 unless changed) and, only if the OctoPrint instance lives behind a path prefix, that
path. AMPI connects with OctoPrint's Application Keys: it asks OctoPrint for a pairing request, you confirm it
in OctoPrint (the *Confirm in OctoPrint* button opens the login page if there is one), and AMPI then continues
by itself. The granted key stays on this computer, is stored masked like every secret, and is never sent back
to the browser. If pairing is not available, or does not confirm within three minutes, you can paste a per-user
API key instead (in OctoPrint: Settings → API Key). A read-only STATUS key is enough to watch a printer; a
control request it may not perform shows that clearly. OctoPrint 2.0 is the tested line; 1.x shapes are read
where they differ (storage flag) but are not promised. Heaters and fan are shown read-only; pause, resume,
cancel, upload and start work over the documented HTTP API (2 s polling while printing, 5 s otherwise).
New, not yet confirmed on a real printer by the project (the progress scale, camera-settings shape and upload
status were measured once against a throwaway OctoPrint 2.0.3 with its virtual printer).

### PrusaLink (Prusa)

**Settings → Printers → Add PrusaLink printer**, or the PrusaLink card in the setup assistant / printer
search: the address, the port (80 unless changed), the user name (usually `maker`, on a Raspberry Pi PrusaLink
the name chosen there) and the password shown on the printer. AMPI connects to the modern `/api/v1/*` API with
HTTP Digest only: status, temperatures (read-only), progress and times; pause, resume and cancel by job; upload
with the raw PUT the firmware advertises (`capabilities.upload-by-put`), then start. A firmware without that
capability gets no upload. The camera, if any, is snapshot-only (no stream in v1). Polling is 2 s while printing,
5 s otherwise; on multi-tool printers (XL) only one nozzle is reported, as v1 has no per-tool telemetry.
New, not yet confirmed.

### Marlin over USB

A printer board with Marlin firmware, plugged by USB into the computer AMPI runs on, is found in the setup
assistant under **Plugged by USB**: press *Check* there (opening the port restarts many boards – do not check a
printer that is printing from its SD card) and, if the board answers as Marlin, *Add as Marlin printer* stores
the serial port and the baud rate the check found. In **Settings → Printers → Add Marlin printer** you can also
enter the port (e.g. `COM3` or `/dev/ttyUSB0`) and the baud rate (115200 or 250000) yourself. AMPI opens the port
only when you press **Connect** – never at startup, never by the AI, the print queue or an MCP client – because
boards that reset when the port opens can end a print started from their display. **Disconnect** closes it again.
Stage 1 (ADR 0007) covers status and temperatures, the SD card file list, starting, pausing, resuming and
cancelling an SD print, and an emergency stop (M112) that is shown as unconfirmed. AMPI cannot read an SD file
back, so starting one is *unchecked*: after a distinct dialog you may start it anyway. If the firmware reports
no thermal runaway protection, AMPI asks you to acknowledge that risk in the start or resume confirmation;
it cannot be accepted in the settings. Uploading files, heating, moving and switching the heaters off are not in
stage 1. Tested on two bench boards without heaters and motors (Marlin 2.1 on an STM32 board, an old Marlin 1.x on an 8-bit
board, Windows); not yet confirmed on a printer.

**Long commands, pause and cancel** (since 0.15.2): while one command of the SD file runs for a long time – heating
with `M190`/`M109`, a long `G4` – the printer stays online as long as the board sends keep-alives (`busy:` lines, or
temperature lines with `W:` while it heats), for up to 20 minutes. Marlin 2.x boards report temperatures and the SD
progress on their own after Connect, so the view stays current. Pause, Resume and Cancel wait for the running
command: AMPI says whether the command is still waiting or was sent, and shows the result once the printer confirms
it. With the emergency parser (`EMERGENCY_PARSER`) Cancel goes out at once (`M524`), but Marlin stops only when the
running command ends – during a `G4 S120` up to two minutes later. A print that already ran when you pressed Connect
shows as printing, on Marlin 2.x with its file name. When the board stops with a fatal error (heating failed,
thermal runaway, MINTEMP/MAXTEMP), AMPI names the reason and the heater in plain words and ends the print as an
error; switch the board off and on before you connect again. Questions the printer asks on its display (host
prompts) appear as one alert with their buttons; AMPI never answers them.

**Old firmware** (Marlin 1.x on 8-bit boards) sends no `busy:` keep-alives: if one command of the SD file runs longer
than 10 seconds without one – a long `G4`, or heating on firmware that sends no `W:` while it waits – AMPI takes the
silence for a lost connection and shows the printer offline while the print goes on; connect again afterwards. Such
firmware reports neither its capabilities nor thermal runaway protection, may answer `M112` with a plain `ok` and no halt
message, so AMPI cannot tell whether it stopped (in an emergency, use the power switch), and takes a capital `N` anywhere in a line for a line number. Update
it if you can. On the STM32 bench board, flashing a new firmware erased the stored settings: save them (`M503`)
before you flash. The SD card cannot be formatted over USB – Marlin has no command for it: format it as FAT32 on a
computer.

### A USB camera on the computer AMPI runs on

A printer without a camera (or with a poor one) can use a webcam plugged into the computer AMPI runs on, or the
camera module of a Raspberry Pi. **Settings → Printers → Use a USB camera** lists them; *Preview* shows a picture,
*Use* fills in the camera address (`usb:<name>`, `rpicam:0`), then save. The live view, the print check and the event
pictures then use that camera. AMPI starts it only while an image is needed and lets it go about 30 seconds later.

- **ffmpeg** captures the webcams (Windows: `winget install Gyan.FFmpeg`, macOS: `brew install ffmpeg`, Linux: the
  `ffmpeg` package); the camera module needs `rpicam-apps`. Most webcams send MJPEG themselves, which AMPI passes on
  as it is, so even a Raspberry Pi hardly notices.
- **Linux:** the user who runs AMPI needs the group `video` (the system check shows the command). Docker: pass the
  camera in with `devices:` in `docker-compose.yml`.
- **macOS:** allow the camera for the program that runs AMPI (System Settings → Privacy & Security → Camera).
  macOS gives cameras only to the user signed in at the screen; without the permission the camera sends no image.
- Only one program can use a webcam at a time: close a video call or OBS that holds it.

### A network camera (RTSP / ONVIF)

Any printer type can use an IP camera in your home network. **Settings → Printers → Find a network camera** asks
the home network for ONVIF cameras (or takes the camera's IP address, for a camera that does not answer the search).
Enter the camera's user name and password under **Sign-in for a network camera** first; *Show streams* then reads the
camera's streams, *recommended* marks the light second stream, which is enough for the print check and easy on a
Raspberry Pi. *Preview* shows a picture, *Use* fills in the camera address (`rtsp://…`), then save. A camera address
you know works as well: type it in the camera URL field.

- **ffmpeg** captures the stream (as for a USB camera), over TCP first, so it passes firewalls and loses no images.
- The user name and password stay out of the address: AMPI stores the password masked like every access code and
  removes both from every message, log line and report. A login typed into an `rtsp://` address moves into these
  fields when you save. Only a camera that wants its login inside its own address (some low-cost cameras put it in
  the path) keeps it there.
- A saved password belongs to the camera address (IP address or name) it was saved with: after changing the address,
  type the password again.
- AMPI only reads from the camera and never changes its settings. The search, the streams and the preview only ask
  cameras in the home network, and AMPI follows no address the camera names on another device.
- ffmpeg gets the address with the login when it starts: on a computer with several user accounts, the other
  accounts can see it in the process list.
- Many cameras answer ONVIF only once it is switched on in their own web page (often with its own user). In Docker
  the search cannot reach the home network: enter the IP address.

### Placing the camera well

A printer without a camera shows an **Add a camera** card with placement advice (position and angle, light,
focus, resolution and cable routing) and links that search Printables, MakerWorld and Thingiverse for a mount
for that printer — AMPI itself never contacts those sites; only the search term leaves this device when you
click. With a camera, **Check camera image** (in the large camera view and under Control) sends one snapshot to
the image model you configured and judges five things: bed fully visible, nozzle visible, sharpness, light and
glare, and background. Move the camera as the hints suggest and check again; when everything passes, the image
is kept as the printer's reference image (the previous one stays as a `.previous` file, one generation) and can
be shown again from the panel. The assistant can do the same check from chat.

## 4. The device panel

**Control → Device** works like the printer's own screen: tap a temperature to type a target on the keypad, open
the fans or the speed modes (Silent 50 %, Standard 100 %, Sport 124 %, Ludicrous 166 %), switch the light, move the
head with the ring (inner ring small steps, outer ring large steps, the house homes all axes) and extrude or retract
10 mm. For safety:

- moving, homing and extruding are locked while the printer prints, is paused or busy,
- extruding needs at least 170 °C at the nozzle; on a tool changer only the active head extrudes,
- a single move is at most 50 mm, the printer's own soft limits apply as well,
- the AI assistant cannot use any of these controls.

Three designs follow the look of the printers: **Touchscreen lime** (graphite tiles with an icon rail),
**Touchscreen cobalt** (grey tiles on black, blue selection) and **Slicer light** (like a slicer's device tab).

## 5. AI and voice

Add one or more AI providers under **Settings → AI**; the first one that answers is used. A local server such as
llama.cpp, Ollama or LM Studio keeps everything on your network; Claude, OpenAI or Gemini need an API key.
Speech output and recognition are configured under **Settings → Speech output** and **Speech recognition** – details in the
[README](../README.md#voice).

## 6. Use it from your phone with Tailscale

1. Install [Tailscale](https://tailscale.com) on the AMPI computer and on your phone, sign in with the same account.
2. In the Tailscale admin console enable MagicDNS and HTTPS certificates.
3. On the AMPI computer: `sudo tailscale serve --bg --https=443 http://127.0.0.1:8770`
4. In AMPI on the computer: **Settings → Notifications & system → Connect a phone …**. AMPI finds the address
   `tailscale serve` gives it and shows a QR code. Scan it with the phone's camera: the phone opens AMPI and is
   signed in. The QR code holds a code valid for 10 minutes, never your access token. AMPI is reachable only inside
   your tailnet.
5. Add AMPI to the home screen: iPhone and iPad *Share → Add to Home Screen*, Android browser menu → *Install app*.
   If the home-screen app asks for a sign-in, type the code shown next to the QR code (while the dialog is open).
6. In the app tap **Events → Notifications on this device → Switch on**. AMPI's messages now arrive while the app is
   closed (Web Push, iOS 16.4 or newer; no account and no app store). Pick *important events*, *print jobs only* or
   *all events*; the devices are listed under Settings → Notifications & system. Tap "Voice on" once for announcements.

Notifications need AMPI at an HTTPS address; the plain network address `http://192.168.…` works for everything else.
Behind your own reverse proxy with a certificate (for example on a Synology) the same steps work with that address.

## 7. Run it on a home server

```
python3 -m venv /opt/ampi/.venv
/opt/ampi/.venv/bin/pip install git+https://github.com/apohl23-oss/ampi
/opt/ampi/.venv/bin/ampi install --port 8770    # systemd user service + desktop entry
sudo loginctl enable-linger $USER               # start at boot, before anyone logs in
```

Update later with `pip install -U git+https://github.com/apohl23-oss/ampi` (or by copying the new version over the old one – without `.venv` and the
data folder) and `systemctl --user restart ampi`. Your data folder is never touched by an update.

## 8. Keep your data private

Everything personal lives in the **data folder**, never in the program:

| File | Contains |
|---|---|
| `config.json` | printer addresses, serial numbers, access codes, API keys, SSH targets, the access tokens of the web UI |
| `ampi.db`, `bilder/` | your events, print history and statistics (SQLite) and camera images |

The data folder is `~/.local/share/ampi` (Linux), `~/Library/Application Support/AMPI` (macOS),
`%APPDATA%\AMPI` (Windows) or whatever `AMPI_DATA` / `--data` points to. Back it up – and keep it out of any
repository.

If you share your own fork or changes:

1. Copy `.private-words.example` to `.private-words` and list what identifies your setup: computer names, your
   tailnet, Wi-Fi name, user name. The file is in `.gitignore`.
2. Run `python contrib/check_private.py` (add `--config /path/to/data/config.json` if your data folder is
   elsewhere). It looks for API keys, private keys, private network addresses, Tailscale machine names, every value
   from your configuration and every term from `.private-words` – also inside images – and prints only *where* it
   found something, never the secret. The test suite and the CI run the same check.
3. Keep personal notes such as deploy commands with real host names in files named `*.local.*` – they are ignored.
4. Never paste access codes or tokens into issues, screenshots or chats. If one has leaked, renew it on the
   printer and update AMPI and every other program that uses it.
