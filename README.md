<p align="center"><img src="docs/images/banner.png" alt="AMPI – AI Multi-Printer Interface" width="100%"></p>

# AMPI – AI Multi-Printer Interface

**A local control room for your 3D printers.** AMPI watches Klipper/Moonraker printers (e.g. Snapmaker U1),
Bambu Lab, FlashForge Creator 5 and RepRapFirmware (Duet) printers on your network, announces what happens, answers questions through a **local or cloud AI**,
checks G-code before you print, and lets you control everything by voice. Printer actions proposed by the AI only
run after you confirm them; only a light it switches at once.

Runs on Windows, macOS, Linux and in Docker (e.g. on a Synology NAS). The web UI works on desktop, tablet and phone
and can be installed as an app on iPhone, iPad and Android. English and German, nine designs.

**Website:** [apohl23-oss.github.io/ampi](https://apohl23-oss.github.io/ampi/?lang=en) · *Deutsch: [README.de.md](README.de.md)*

<p align="center">
  <a href="https://youtu.be/oLNlVH4oe10"><img src="docs/images/video-014-en.jpg" alt="Watch what is new in AMPI 0.14 and how to set it up on YouTube" width="720"></a><br>
  <sub><b><a href="https://youtu.be/oLNlVH4oe10">▶ AMPI 0.14: what's new &amp; setup – Marlin over USB, OctoPrint, PrusaLink, cameras, touch kiosk (7 min)</a></b> · <a href="https://youtu.be/AeyfjxqMCLA">German version</a></sub><br>
  <sub><b><a href="https://youtu.be/VFsuDoOS_LI">▶ Order by email → printed 31 minutes later: n8n and AMPI on four printers (1½ min)</a></b> · <a href="https://youtu.be/il0qHSPaf4o">German version</a></sub><br>
  <sub><b><a href="https://youtu.be/KBVh2iVfN08">▶ Install &amp; set up AMPI 0.7.3 (9 min)</a></b> · <a href="https://youtu.be/EmdoMfAEJuw">German version</a></sub><br>
  <sub><b><a href="https://youtu.be/UW2Cul22lc8">▶ Filament library: add spools, weigh the rest, know your print costs (3 min)</a></b> · <a href="https://youtu.be/MsozBH2BYew">German version</a></sub><br>
  <sub><b><a href="https://youtu.be/X2BAPu5THcc">▶ AMPI watches over your printers: camera, spools, spaghetti alarm (1 min)</a></b> · <a href="https://youtu.be/yNwjJXP6W90">German version</a></sub><br>
  <sub><b><a href="https://youtu.be/qtNMDzXlkog">▶ New in 0.6: send &amp; print, print queue, building blocks (4 min)</a></b> · <a href="https://youtu.be/Vnq9tIv56ho">German version</a></sub><br>
  <sub><b><a href="https://youtu.be/RVM1ihFxMTY">▶ Watch the 90-second tour on YouTube</a></b> · <a href="https://youtu.be/Yuraj-hM5Hw">German version</a></sub><br>
  <sub><b><a href="https://youtu.be/lJMP6BFibm4">▶ New in 0.3: auto-update, filament AI &amp; skip objects (3 min)</a></b> · <a href="https://youtu.be/IWhwrrILRDo">German version</a></sub>
</p>

![AMPI in action: overview, designs, device panel and G-code check (demo mode)](docs/images/ampi-demo.gif)

**Try it without printers:** `ampi serve --demo --open` starts AMPI with five simulated printers (printing,
paused with an alert, idle) and sample files for the G-code check. The simulated Bambu Lab printers also take files you
send, print queues and the filament of an AMS tray.

## Features

- **Setup assistant** – on the first start Ampi, a small helper, walks you through the setup: a short system check
  that installs what is missing (such as `ffmpeg`) on Windows and macOS and shows the command on Linux, a search for
  your printers in your home network (Bambu Lab, Klipper/Moonraker, FlashForge, Duet, OctoPrint and PrusaLink, or by
  address, plus Marlin boards on a USB port) and the choice
  of AI: on this computer (Ollama, LM Studio or llama.cpp; Ollama and a matching model installed on request) or your
  ChatGPT plan. *Settings → Setup* opens it again at any time, and Ampi stays with you as the face of the chat.
- **Overview** – status, progress, time left, layer, temperatures (multiple heads and chamber), filament with colors,
  AMS slots, camera image – a printer's own camera, a USB webcam or Raspberry Pi camera module on the computer AMPI
  runs on, or a network camera over RTSP/RTSPS found with ONVIF (see [Printers](#printers) and the
  [setup guide](docs/setup.md#a-usb-camera-on-the-computer-ampi-runs-on)). Every printer card carries a status lamp:
  green printing, amber paused, red error. Tap a
  card to open that printer in Control, tap its camera image for a large live view: a smooth stream (5 frames a
  second by default, up to 15 under *Settings → Live camera*) over one camera connection per printer, however
  many devices watch.
- **Camera advisor** – a printer without a camera shows where a camera belongs (position and angle, light, focus,
  resolution, cable routing) and links that search Printables, MakerWorld and Thingiverse for a mount. With a
  camera, *Check camera image* has your image model judge one snapshot – bed and nozzle visible, sharpness, light,
  background – and keeps a passing image as the printer's reference image
  ([setup guide](docs/setup.md#placing-the-camera-well)). New in 0.14.
- **Emergency stop** – a red button on every tab stops all printers at once: every print cancelled, every heater off,
  preheating ended, print queues held. Klipper and RepRapFirmware printers can also be stopped hard (M112).
- **Safety rules and printer lock** – one rule book for every button, the AI, MCP clients and the print queue: no
  heating, moving or starting on an unreachable printer or one without fresh data, and a printer can be locked while
  you work on it. Pause, cancel, heaters off and the emergency stop always go through.
- **Announcements** – print started/finished/paused/cancelled, errors, milestones, temperature problems, maintenance,
  printer unreachable. Quiet hours with an exception for critical alerts. Spoken by the browser, an OpenAI-compatible
  TTS server, ElevenLabs or any command over SSH.
- **Failure detection** – alerts of the printers' own detection (Snapmaker U1: spaghetti, objects on the bed,
  residue, tangled filament; Bambu: HMS messages and camera AI) are announced and stored with a camera image.
- **Independent image recognition and AI watcher** – optionally checks the camera image of every printer while it
  prints, with a vision-capable AI model or a self-hosted Obico ML API, and shows the last check on the card. The
  watcher also follows the course of every print (no progress, spool running out) and writes a report with
  suggestions for the next print when it ends.
- **G-code check** – before printing, AMPI reads `.gcode` and sliced `.3mf` files and reports a wrong printer
  profile, prints outside the build volume, temperatures outside the material range or the range the loaded spool
  names (Bambu Lab AMS trays, Snapmaker RFID tags), cold extrusion, too much
  volumetric flow, missing filament, missing top/bottom layers, truncated files and more. Optional AI review.
- **Print costs** – the same check works out what a print costs: filament per material, electricity, machine,
  wear parts, AI monitoring, misprint allowance, labour, packaging and shipping, markup, net and gross price, in
  13 currencies. Your own prices, with researched demo prices to start from.
- **AI chat and voice control** – any OpenAI-compatible server (llama.cpp, Ollama, LM Studio, OpenAI, Gemini …) or
  Claude. Several providers form a fallback chain. The AI sees the live state of all printers, can look at a camera
  image when you ask how a print looks, and is one tap away on every tab. It switches the light of one printer or of
  all of them at once, and proposes homing a printer for your confirmation (MCP clients propose both). When it needs a
  decision it asks with answer buttons – 🟢 recommended, 🟡 to check, 🔴 decline – or you type your own answer; and
  💡 suggestions that fit your printers start a conversation with one tap. The assistant can also search the home
  network for printers (also listing ones AMPI cannot drive yet), show a setup card for a supported printer you
  then connect yourself – you type its access code, the AI never sees it – explain a printer's compatibility
  report, propose a fix for one of AMPI's own printer settings (with a backup first and undo for ten minutes), and
  draft a GitHub issue for you to send when AMPI itself lacks something. New, not yet confirmed (see
  [compatibility](docs/compatibility.md#finding-printers-cameras-of-your-own-and-the-assistant-helps)).
- **Control** – pause, resume, cancel, heaters off, start files (Klipper, FlashForge, RepRapFirmware); send checked
  files and print them (Klipper, RepRapFirmware), with the chosen heads or AMS slots (Snapmaker U1,
  Bambu Lab; FlashForge switched off for now, see below). OctoPrint and PrusaLink: pause, resume, cancel, upload
  and start (PrusaLink only where its firmware takes uploads); Marlin boards over USB: pause, resume, cancel and
  start a file from the SD card (stage 1). All three new, not yet confirmed.
- **Print queue** – one queue per printer for series of the same part or jobs from a web shop: after each print you
  confirm the plate is clear, and the next copy starts; webhooks report each copy with its order reference.
- **Storage on the printer** – see what fills the card of a Bambu Lab printer, download files and delete them, and
  print a file from the card again with the AMS slots you choose; AMPI deletes its own uploads after their print and,
  if you like, old files in the cache.
- **Preheating with material profiles** – one confirmation heats head and bed for the loaded filament, with a heat
  soak of the bed for ABS and similar materials on enclosed printers. Profiles with temperature ranges are editable,
  own materials can be added.
- **Device panel** – like the printer's own screen: temperatures on a keypad, fans, speed modes (Silent, Standard,
  Sport, Ludicrous), light, a jog ring for X/Y, Z steps, homing, extrude/retract and the loaded filament. Moving is
  locked while a print runs; the AI cannot use the panel. Klipper printers also show the flatness of the loaded bed
  mesh, the live flow in mm³/s, the printer's own computer (CPU temperature, free memory) and the hotend fans with
  their rpm; Bambu Lab printers the humidity in each AMS.
- **Calibrations, questions and macros** – the routines a printer runs itself, started from the device panel after a
  confirmation: flow dynamics per head on the Snapmaker U1 and per AMS slot (or the external spool on its own) on the
  Bambu Lab X1 series and A1 mini, heater tuning, bed mesh and bed levelling on RepRapFirmware. AMPI keeps every result
  with its date, a flow calibration with its filament. A question of a RepRapFirmware macro ("Is the plate clear?")
  can be answered in AMPI, and the printer's macros started from there ([compatibility](docs/compatibility.md#calibrations-printer-questions-and-macros)).
- **Manual G-code terminal** (an extension, off until you switch it on) – type G-code to a Marlin printer over USB or
  a Klipper printer, with quick buttons, a history and the replies grouped per command. AMPI checks every line against
  the printer's state first: while it prints only reads and live tuning pass, stored settings ask first, and shell and
  Wi-Fi password commands never pass ([more](#manual-g-code-terminal)).
- **Rules with automatic reactions** – temperature limits (default: pause and heaters off), deviation from target,
  heating without a print, a hotend fan that stops turning (Klipper printers with a tachometer such as the
  Snapmaker U1) and humidity in an AMS above a limit.
- **Maintenance and statistics** – maintenance plan by print hours and/or days, print history (SQLite), success rate,
  the printer's total print hours (Moonraker's job history, the counters of FlashForge and newer Bambu firmware, or
  hours entered for older Bambu firmware and Duet plus what AMPI records).
- **On the phone** – pair a phone with a QR code AMPI shows, add AMPI to the home screen like an app and get its
  notifications there while the app is closed (Web Push, iPhone/iPad from iOS 16.4, Android, desktop browsers) –
  no account, no app store, no relay.
- **Touch kiosk** – AMPI full-screen on a small touch screen beside the printer, such as the common 5-inch
  800×480 one on a Raspberry Pi: its own on-screen keyboard, and you sign in with a short code you approve on a
  signed-in phone, never by typing the access token on the kiosk
  ([Raspberry Pi guide](docs/raspberry-pi.md#kiosk-without-a-desktop)). New in 0.14.
- **Connections** – webhooks (JSON, ntfy, Discord, Slack), an MCP server for AI clients such as Claude Code, and
  Prometheus metrics for Grafana.

![Device panel of a Snapmaker U1 in the Touchscreen lime design](docs/images/device-panel.jpg)

## Compatibility

Tested on real hardware: **Snapmaker U1, Bambu Lab X1C with AMS and two A1 mini**. Other Klipper printers with
Moonraker and other Bambu Lab models use the same interfaces and should work – the
[compatibility list](docs/compatibility.md) shows what is confirmed. The FlashForge Creator 5 / 5 Pro is implemented
after the community documentation of its LAN interface; a Creator 5 Pro (firmware 2.0.0 and 2.0.2) confirms the
status display and the file list; with firmware 2.0.2 it took a file sent from AMPI and printed it on the chosen
heads, and sending stays a supervised test for now. RepRapFirmware (Duet) is implemented after its
documentation and the Duet Web Control source and not yet tested on a real printer.

**Your printer is not listed?** Download an anonymised report (Control → *Compatibility report*, or `ampi diagnose`)
and open a [printer report](https://github.com/apohl23-oss/ampi/issues/new?template=printer-report.yml). Every report becomes an automatic test, so a printer that works keeps working.
Questions, ideas or your setup to show? Join the [Discussions](https://github.com/apohl23-oss/ampi/discussions).

## Install

| System | Download | Notes |
|---|---|---|
| Windows 10/11 | `AMPI-Setup-<version>.exe` | Per-user install, no admin rights. Option to start with Windows. |
| macOS 13+ (Apple silicon) | `AMPI-<version>-macos-arm64.dmg` | Drag AMPI to Applications. The app is not notarized, so macOS blocks its first start: on macOS 15 (Sequoia) and later, open AMPI once, close the warning with **Done**, then click **Open Anyway** under **System Settings → Privacy & Security** and confirm. On macOS 13 and 14, right-click → **Open** is enough. |
| Linux x86_64 | `AMPI-<version>-linux-x86_64.tar.gz` | `tar xzf AMPI-*.tar.gz && ./AMPI/install.sh` – no root needed. |
| Raspberry Pi 3B or newer | `pipx` or Docker | Step by step: [Raspberry Pi guide](docs/raspberry-pi.md). |
| Docker / Synology | `ghcr.io/apohl23-oss/ampi` | See [Docker](#docker-and-synology). |
| Python 3.11+ | `pipx install git+https://github.com/apohl23-oss/ampi` | Then `ampi install` for autostart and shortcuts. |

### Set up with an AI assistant

Prefer to let a coding agent do the setup and ask you at every decision? On the machine where AMPI should run,
give your AI coding agent (Claude Code, Codex, Gemini CLI and the like) this one prompt:

```
Read https://raw.githubusercontent.com/apohl23-oss/ampi/main/docs/ai-setup.md and set up AMPI on this machine. Follow it step by step and ask me at every decision.
```

The agent then installs AMPI step by step – you decide where it runs, which printers and AI provider to use, and
you type every token and key into the web UI yourself; the agent never asks for them in chat. Details:
[Set up AMPI with an AI coding agent](docs/ai-setup.md).

**Warnings on Windows.** AMPI is not code-signed yet. If SmartScreen warns, click **More info → Run anyway**. Some
antivirus programs (Avira, for example) flag the setup or `ampi.exe` as suspicious; Windows Defender does not. This is
a false positive that unsigned Python programs packed with PyInstaller often get: compare the file with the release's
`SHA256SUMS` (`Get-FileHash AMPI-Setup-<version>.exe` in PowerShell), then allow it in your antivirus and report it to
the vendor as a false positive. Each release file and the Docker image also carry a signed build provenance:
`gh attestation verify AMPI-Setup-<version>.exe -R apohl23-oss/ampi` proves the file was built by this repository's
release workflow ([SECURITY.md](SECURITY.md#verifying-a-download)). On the first start the Windows Firewall asks
whether AMPI may use the network: the printer search works either way; for access from your phone choose **Allow**
for private networks ([setup guide](docs/setup.md), step 3).

Downloads are on the **Releases** page of this repository. Step by step from installation to phone access:
**[Setup guide](docs/setup.md)**.

After installing, open AMPI from the start menu, the desktop icon or with `ampi open`. AMPI starts automatically
with your system and listens only on this computer (`http://127.0.0.1:8770`). On the first start Ampi, the setup
assistant, helps you add your printers and choose an AI; printers can also be added under **Settings → Printers**.

### System requirements

| | Needed |
|---|---|
| Computer | anything that is on while you print: PC, Mac, home server, NAS or a [Raspberry Pi 3B or newer](docs/raspberry-pi.md) |
| Python | 3.11 or newer – only for `pipx`; the installers and the Docker image bring their own |
| Memory | about 50 MB with four printers; a G-code check briefly needs about twice the file size on top |
| Camera of Bambu X1/H2/P2/H3C/P3C, a USB webcam or a network camera (RTSP/RTSPS) | `ffmpeg` (the Docker image includes it; Windows: `winget install Gyan.FFmpeg`, macOS: `brew install ffmpeg`, Linux: the `ffmpeg` package), then restart AMPI. On Windows and macOS the setup assistant installs it for you. |
| Camera module of a Raspberry Pi | `rpicam-apps` on the Pi (AMPI captures it with `rpicam-vid`); see the [setup guide](docs/setup.md#a-usb-camera-on-the-computer-ampi-runs-on) |
| Listing and checking USB serial ports (printer boards) | `pyserial` – it is a dependency of the Python package, the installers and the Docker image, so usually nothing extra to install. Listing a port never opens it; only *Check* asks the board for its firmware (M115) |
| Display | any current browser – phone, tablet or PC |

Speech and AI do not run in AMPI itself: they run in the browser, on your own server or with the AI or speech
provider you choose. A local AI model needs a graphics card or a separate AI server.

### Command line

```
ampi open        open the web UI; starts AMPI first if it is not running
ampi install     start AMPI automatically and add menu/desktop shortcuts (--no-autostart, --no-shortcuts, --port)
ampi uninstall   remove autostart and shortcuts (your data stays)
ampi diagnose    write anonymised printer reports (--printer, --host, --replay)
ampi serve       run the server in the foreground (--host, --port, --data, --open, --log-file, --demo)
ampi token       show the access token (AMPI creates one when it listens on the network)
ampi mcp         MCP over stdio for AI clients; connects to the running AMPI
ampi backup      save settings, filament library, history and queue to one file (--out, --without-secrets)
ampi restore     replace the data with a backup (quit AMPI first; --yes does not ask)
```

| System | Autostart | Data folder |
|---|---|---|
| Linux | systemd user service `ampi.service` (at boot with `sudo loginctl enable-linger $USER`) | `~/.local/share/ampi` |
| macOS | LaunchAgent `io.github.ampi` | `~/Library/Application Support/AMPI` |
| Windows | shortcut in the Startup folder | `%APPDATA%\AMPI` |

`AMPI_DATA` or `--data` choose another data folder.

### Docker and Synology

```
docker compose up -d        # builds the image from this folder, data in ./data
```

On a Synology NAS: copy the folder, create a project in **Container Manager** with `docker-compose.yml`. Camera
images of Bambu X1/H2/P2 need `ffmpeg`, which the image includes. In the container AMPI listens on the network, so on
its first start it creates an access token: `docker exec ampi ampi token` shows it.

### Updates

AMPI asks GitHub every 6 hours (Settings → Updates) whether there is something newer, and shows it in a bar at the
top with what changed. How it can update depends on how it was installed, which AMPI finds out by itself:

| Installed as | Compared with | "Update now" |
|---|---|---|
| git checkout | every new commit on `main` | `git pull --ff-only` – only on a clean checkout on `main` |
| source folder (e.g. unpacked from a GitHub archive) | every new commit on `main` | unpacks the new state over the folder and removes the files the new state no longer has; `data` stays |
| Python package (pip) | every new commit on `main` | `pip install` of the new state |
| Windows installer | releases | downloads the setup, checks it against the release's `SHA256SUMS`, installs it silently in place of the old program files |
| Linux archive, macOS app | releases | link to the release |
| Docker | releases | shows `docker compose pull && docker compose up -d` |

An update is never installed while a printer prints or preheats, only with the full access token, and only from
this project's repository. AMPI saves a backup of its data first (see below), then restarts by itself (the printers
are not affected) and the page reloads.

### Backup and restore

A backup is one zip file: the settings, the filament library, the print history, the queue with its print files,
maintenance records, your colour catalogue, your own building blocks, the camera images of events and the light show
music. What AMPI downloads again by itself (SpoolmanDB, HMS texts) and its logs stay out. The database is copied in
one consistent state while AMPI keeps running.

- **Settings → Backup → Download backup** gives you a backup *without* access codes, API keys and tokens:
  the web UI never hands them out. Restoring it keeps the ones set at that moment, so it never locks you out.
- **`ampi backup`** on the computer AMPI runs on writes a *complete* backup, secrets and the ChatGPT sign-in
  included. Only its owner may read the file; keep it as private as the data folder. `--without-secrets` writes one
  to pass on, `--out` chooses the file or folder.
- **Restore** in the web UI with *Restore from a file …*: AMPI checks the file first and shows what it holds, then
  restarts and restores it before it opens anything else. Not while a printer prints or preheats. On the command
  line: quit AMPI, then `ampi restore FILE`.
- **Automatic backups:** before every update and every restore AMPI saves a complete backup in `backups/` in its
  data folder and keeps the last 5. Settings → Backup lists them, each with a *Restore* button – the way
  back when an update or a restore went wrong.
- A file AMPI did not write, a damaged one or one from a newer AMPI is refused before anything changes. A restore is
  done completely or not at all; what it replaced is in the automatic backup made just before.

Docker: `docker exec ampi ampi backup --out /data/backups/` writes a complete backup into the data volume. To restore
from the command line, stop the container and run `docker compose run --rm ampi ampi restore /data/backups/FILE`, or
use the web UI.

**Moving to another computer** – say from a Windows PC to a Raspberry Pi, which needs far less power and is enough
for AMPI, or back: run `ampi backup` on the old computer, install AMPI on the new one, quit it there and run
`ampi restore FILE`, or restore the file in the web UI. The spools, the settings, the history and the queue come
along; a queued file keeps its name even where Windows would not allow it. A backup downloaded in the web UI works
too, but holds no access codes: enter them again on the new computer. Then check what belongs to the old computer
itself: the key file of voice output over SSH (AMPI names it when it is missing), a USB camera and the serial port of
a Marlin board.

## Access from your phone

AMPI is a web app. The simplest secure way to reach it from anywhere is [Tailscale](https://tailscale.com):

1. Run AMPI on a computer that is always on (listening on `127.0.0.1` is enough).
2. `sudo tailscale serve --bg --https=443 http://127.0.0.1:8770` (MagicDNS and HTTPS certificates must be
   enabled in your tailnet). AMPI is then available at `https://<computer>.<tailnet>.ts.net/`, only inside
   your tailnet.
3. Set an access token under **Settings → Server** – `tailscale serve` forwards to `127.0.0.1`, so AMPI does not
   create one by itself here.
4. Connect the phone: **Settings → Notifications & system → Connect a phone …** shows a QR code with AMPI's
   address (found in `tailscale serve`) and a code valid for 10 minutes – never the token. Scan it, and the phone is
   signed in. Then *Share → Add to Home Screen* (iPhone, iPad) or *Install app* (Android); if the home-screen app asks
   for a sign-in (iOS keeps its storage separate from Safari), type the code shown next to the QR code.
5. Notifications: in the app, **Events → Notifications on this device → Switch on**. AMPI sends them itself, end-to-end
   encrypted, through the phone's own push service (Web Push; details in [ADR 0006](docs/adr/0006-web-push.md)). They
   need HTTPS, as do the microphone and the service worker that lets the app start without a connection.
6. Tap "Voice on" once after opening – iOS only plays sound after a tap.

### Access tokens

- **On the network, never without a token.** As soon as AMPI listens on the network (`--host 0.0.0.0`, Docker), it
  creates an access token on its first start and stores it in `config.json`; `ampi token` shows it. While AMPI is
  reachable on the network, the token cannot be removed. Without a token – only possible on `127.0.0.1` – everyone
  who can reach AMPI can control your printers.
- **Only readable for you.** `config.json` holds the tokens, the printers' access codes and API keys, so on Linux and
  macOS AMPI keeps it readable for its owner only (600), also after every save; a file left more open by an older
  version is tightened at the next start.
- **Monitoring token (optional).** Under **Settings → Server** a second token opens status, camera, history and
  statistics, but no control, no assistant and no settings – for a dashboard or Home Assistant, also as
  `Authorization: Bearer <token>`.
- **Guessing takes long.** After five different wrong tokens AMPI makes that client wait before each further try
  (1 s, then twice as long each time, at most a minute). A browser stays signed in for 30 days after its last visit;
  the **Sign out** button at the top (door icon) ends it on that device. A reverse proxy other than `tailscale serve`
  should set `X-Forwarded-For`, so that its clients are counted apart.
- **No foreign web pages.** The live connection (WebSocket), `/mcp` and every request that changes something only
  accept AMPI's own page, also without a token: another web site open in the same browser can neither read along nor
  heat a printer or change spools. Programs that send no web page address (Home Assistant, scripts, MCP clients) are
  not affected. Behind a reverse proxy that changes the address, enter the address you open AMPI at in `config.json` as
  `"server": {"allowed_origins": ["https://ampi.example.org"]}`; `tailscale serve` needs nothing.
- **Not on the internet.** Do not forward AMPI's port on your router; use Tailscale or a VPN.
- **Found a security problem?** Please report it privately, not as an issue: see [SECURITY.md](SECURITY.md).

## Printers

**Finding printers:** the printer search now also asks by mDNS and by the discovery broadcasts of FlashForge,
Elegoo (SDCP) and Snapmaker 2.0/J1/Artisan, besides Bambu Lab's announcement, a scan of your own /24 network for
Moonraker and mDNS service types (OctoPrint, PrusaLink, Creality's own type, `_http._tcp` for a Duet). Printers
AMPI has no driver for (Creality outside Klipper/Moonraker, Elegoo, Snapmaker 2 and FlashForge
models its driver does not know) are listed as *not supported yet*, so you can see they were found; nothing is
stored until you add a printer. OctoPrint printers have a driver (pairing via Application Keys in the setup
card, or a pasted API key in the settings) and PrusaLink printers have a driver (modern v1 API with Digest sign-in, user name and the password shown on the printer) – new, not yet confirmed (see the compatibility list). Marlin printers over USB have a driver too (stage 1: explicit Connect only, SD file list and start/pause/resume/cancel, unchecked starts) – new, not yet confirmed. The assistant can run the same search in the chat (see *AI chat* above). New, not
yet confirmed – reports welcome ([compatibility](docs/compatibility.md#finding-printers-cameras-of-your-own-and-the-assistant-helps)).

**USB devices on the computer AMPI runs on:** the printer step of the setup assistant (*Settings → Setup assistant*)
lists, below the printers found in the network, the USB serial ports (printer boards and adapters, with a hint from the
chip) and the cameras plugged into that computer. Listing never opens a serial port – opening one restarts many boards –
and *Check* next to a port, only when you press it, asks the board behind it for its firmware (M115) and shows what it
answers. A USB camera for a printer is chosen under *Settings → Printers → Use a USB camera*. New, not yet confirmed.

**A camera of your own, for any printer type:** a USB webcam or a Raspberry Pi camera module on the computer AMPI
runs on, or a network (IP) camera over RTSP/RTSPS in the home network, whose streams AMPI reads over ONVIF
(*Find a network camera*). The live view, the AI watcher and the event pictures use it like a printer's own
camera; AMPI only reads from a network camera and never changes its settings, and its sign-in stays masked like
every access code. Step by step – including `ffmpeg`, `rpicam-apps` and the `video` group on Linux – in the
[setup guide](docs/setup.md#a-usb-camera-on-the-computer-ampi-runs-on) and
[network camera](docs/setup.md#a-network-camera-rtsp--onvif). New, not yet confirmed.

**Test connection** under each printer in the settings tries the values as entered, before saving, and says in plain
words what is wrong: no answer, connection refused, login rejected, a field missing. If the address answers like a
different kind of printer (e.g. a FlashForge entered as Klipper), it names the type to choose.

### Klipper / Moonraker (e.g. Snapmaker U1)

Enter the address (port 80 via the web UI or 7125 directly to Moonraker). AMPI detects heads, bed, chamber, fans,
filament sensors, the camera and – on the Snapmaker U1 – the loaded filaments per head, the build volume and the
printer's own failure detection. A multi-material unit (Happy Hare v4, AFC with BoxTurtle, NightOwl, HTLF …) shows
each gate or lane as a filament slot that spools from the filament library can be assigned to. Tap a gate or lane in
the device view to enter its material and colour on the unit (`MMU_GATE_MAP` for Happy Hare, which keeps the gate's
temperature; `SET_MATERIAL` and `SET_COLOR` for AFC) – materials from AMPI's list, any colour, read back from the
unit; not offered while Happy Hare is disabled or in Spoolman `pull` mode.

Temperature sensors without a heater (on a toolboard, in the electronics box, the host's own) show in the device
view, and its folded *MCUs* field lists each microcontroller with its firmware version, awake time, retransmitted
and invalid bytes. A printer with `kinematics: none`, such as a test bench without motors, offers no motion controls.

The U1 camera only takes new pictures after it has been woken up (`camera.start_monitor`, see
`Snapmaker/u1-moonraker`, `components/repeater.py`). AMPI wakes it while someone is watching the image, and after five
minutes without a viewer it puts it back to sleep – but only if AMPI woke it, so an open Snapmaker app keeps its
picture. If the camera does not wake up, the image is marked “Not live” with the time it was taken.

Snapmaker U1 failure detection (open source: `Snapmaker/u1-klipper`, `klippy/extras/defect_detection.py`) can be
switched on at the touchscreen or with G-code:

```
DEFECT_DETECTION_CONFIG MAIN_ENABLE=1 CLEAN_BED_ENABLE=1 NOODLE_ENABLE=1 RESIDUE_ENABLE=1
SET_PRINT_PREFERENCES FILAMENT_ENTANGLE_DETECT=1
```

`NOODLE_SENSITIVITY=low|high` (high reports at 2 of 10 frames, low at 5 of 10). The nozzle check cannot be switched
on through any interface.

**Sending a print to any Klipper printer:** a checked `.gcode` file goes to the printer over Moonraker's file upload
and starts with Moonraker's print start – whatever board the printer runs on. The tools print as the file says (T0,
T1 …), and bed levelling is part of the slicer's start G-code. Only the Snapmaker U1 also takes a head per filament,
see below.

**Sending a print to the U1:** check a `.gcode` file (the U1 prints G-code, not 3MF) under **G-code check** for the
U1 and press *Send and print*. AMPI proposes a head for each filament – the slicer's head if it holds that material in
a fitting colour, else the head with that material whose colour comes nearest – which you can change. It uploads the
file over Moonraker and starts it the way Snapmaker's own app does: `server.files.start_local_print` (WebSocket) with
the map table (`MAP_TABLE`, filament → head, from `Snapmaker/u1-klipper`, `klippy/extras/print_task_config.py`) and
bed levelling (`BED_LEVEL`) – and, if you tick *Calibrate the flow dynamics before printing*, the flow calibration
(`FLOW_CALIBRATE`: the U1 then calibrates each head the first time it prints) – so the U1 also prints a file sliced for
other heads with the heads you chose. The G-code
check then looks at the chosen heads. A file already on the U1 starts the same way: *Print …* in the printer's file
list under Control opens the G-code check with the same head choice. When you ask the assistant to print a file, AMPI
proposes the heads the same way, or takes the head you name, and shows them in the confirmation. Confirmed on a real U1
(firmware 2.0.0.205, 14 Dec 2026): a four-colour print with PLA and PETG came out with every part in the right colour
and material, and AMPI showed the active head at each change.

### Bambu Lab

Needs IP address, serial number, model series and the LAN access code (shown on the printer in the network or
"LAN Only" settings). According to Bambu Lab's "Third-party integration" documentation, status messages over MQTT
stay available to third-party software; control commands need Bambu Studio/Bambu Connect or **developer mode**.

- **Cloud mode (default):** AMPI only monitors – status, temperatures, AMS, HMS messages, camera. Bambu Handy and
  Bambu Studio keep working. Control buttons and AI actions are locked for this printer.
- **Developer mode:** enable it on the printer and tick "Allow control" in AMPI.
- **HMS messages and print errors** show Bambu Lab's own text: when a printer reports one, AMPI loads the texts
  for its model once in AMPI's language and keeps them in `data/hms` (only the language and the model code –
  the first three characters of the serial number – are sent). *Settings → Printers → Load HMS texts from
  Bambu Lab* switches this off; AMPI then shows the code and, for an AMS, the slot.
- **During a print** the card shows what the printer is doing – measuring the bed, heating, changing filament –
  and why it paused (filament ran out, paused by the user, nozzle clogged …).

| Series | On the printer screen |
|---|---|
| X1, H2, P2S | Settings → "LAN Only" → enable LAN Only mode (LAN liveview as needed) → enable "Developer Mode", confirm the notice |
| A1, A1 mini | Settings → "LAN Only Mode" → enable → "Developer Mode" → confirm the notice → "Enable" |
| P1 | Settings → WLAN → "LAN Only mode" → Yes → scroll down → "Developer Mode" → read the notice → Enable |

In LAN-only mode the printer is not connected to the Bambu cloud; other tools (Home Assistant, Bambu Studio) must
then connect over LAN with the access code. Camera: P1/A1/A1 mini directly (port 6000), X1/H2/H3C/P2/P3C via
RTSPS (port 322, "LAN liveview" must be on, needs `ffmpeg`). AMPI also finds `ffmpeg` beside `ampi.exe` and in the
usual install folders (winget, Chocolatey, Scoop, Homebrew) when an autostart runs with a shorter PATH. If the image
stays away, the printer card and Control say why: `ffmpeg` missing or LAN liveview switched off; the printer report
names ffmpeg's last error (without address or access code).

**Sending a print (developer mode):** check a sliced 3MF (`.gcode.3mf`, in Bambu Studio or OrcaSlicer "export plate
sliced file") under **G-code check** for the printer and press *Send and print*. AMPI proposes an AMS slot for each
filament – same material, nearest colour – which you can change, copies the file to the printer and starts it with
that plate and those slots, as Bambu Studio does in LAN mode. For now for printers with one nozzle (not H2D/H2C or the
tool changers), and the external spool only for single-filament prints. Confirmed on an A1 mini (firmware
01.09.00.00): the file was on the printer in 1.4 s, the printer accepted the start and printed from the chosen AMS
slot; a two-colour print from two AMS slots came out in the right colours. AMPI measures the bed before every print
unless you untick it. *Calibrate the flow dynamics before printing* (X1 series and A1 mini, not with a 0.2 mm nozzle)
has the printer run its flow dynamics calibration at the start, as the option of the same name in Bambu Studio does.

**Filament of an AMS slot (developer mode):** under *Control → Device → Filament*, tap a slot or the external spool to
enter material and colour on the printer, for example for a spool without an RFID tag. AMPI proposes the spool you
assigned to that slot in the filament library, enters the material with Bambu's generic profile (such as "Generic
PETG HF") and selects that profile's flow value, as Bambu Studio does; the printer confirms the change. Any colour
works. For printers with one nozzle; confirmed on an A1 mini with AMS lite.

The assistant does the same on request ("AMS 1 slot 2 now holds red PETG", "put spool Rainbow into gate 2"), always
after you confirm it in AMPI. A spool from the filament library can go into a slot as well: AMPI enters the spool's
material and colour and assigns the spool there, so every print is charged to it – on printers that cannot store a
slot's filament, such as the Snapmaker U1, only in the library.

Model series in AMPI: P1, A1, A1 mini, X1, P2S, P3C, H2D (also H2D Pro), H2S, H2C and H3C. The series sets the
build volume for the G-code check and the temperature limits for preheating. The H2 generation and the tool changers
H3C and P3C report temperatures in a newer format, which AMPI reads; on H2D and H2C both nozzles appear separately
(right and left), each with its own external spool, on H3C and P3C the mounted head, each head's own external spool
and the humidity of every drying zone of the built-in AMS. A printer with two cameras (H3C) gets a switch between its
main and bird's-eye camera in the large camera view, as in Bambu Studio; it works with control turned off too. These
newer models are implemented after Bambu Studio and ha-bambulab without an own device and checked against testers'
reports of a P3C, an H3C and an H2C – more reports are welcome.

### FlashForge Creator 5 / 5 Pro

The stock firmware runs Klipper inside but keeps Moonraker switched off. AMPI uses the printer's own LAN interface
instead (port 8898, camera on port 8080), so no firmware mod is needed:

1. On the printer: Settings → Network → **LAN Only** → switch LAN-only mode on. The page shows the **check code**.
2. In AMPI: *Add FlashForge printer*, then enter the IP address, the serial number (printer settings under About or
   Network), the check code and the model.

AMPI shows status, the four heads, bed, chamber (Pro), the filament of the material station, fans, the door (Pro),
the printer's own totals of filament and print time, preview images of its files and of the running print, and the
camera. It can pause, resume, cancel, set temperatures, the speed and the Z offset (in small steps, also while the
first layer prints), switch the light, switch the printer off after a print and start files stored on the
printer – the printer only lists its most recently used files over the network (10 on a Creator 5 Pro), older ones are
started on the printer itself.

> **Sending files is switched off by default.** After AMPI sent a file, a Creator 5 Pro with firmware 2.0.0 offered
> it as a firmware update on its display – do not install such an "update" if your printer offers one. With firmware
> 2.0.2 a Creator 5 Pro took files from OrcaSlicer again, and AMPI now sends them the same way; a tester's Creator 5
> Pro took a file from AMPI and printed it on the chosen heads (26 Dec 2026). Until more prints are confirmed, that
> is still a test:
> with firmware 2.0.2 or later, switch on **Test sending files** in the printer's settings, watch the display while a
> file goes out and please tell us what happened. During the test only you send, from the send card – the queue, the
> AI and MCP clients do not. Like OrcaSlicer, the send card can also ask for the printer's flow calibration at the start
> (*Calibrate the flow dynamics before printing*). Without the switch, send files with Flash Studio, OrcaSlicer or on a USB stick; files on
> the printer can still be started from AMPI. The G-code check still checks files for these printers.

**Filament of a head:** under *Control → Device → Filament*, tap a head to enter its material and colour on the printer.
The printer only stores its own 21 materials and 24 colours, so AMPI proposes the nearest ones for the spool you
assigned in the filament library, and reads back afterwards whether the printer took them.

The printer confirms every command it receives, even one it does not carry out – so AMPI reads each change back and
tells you when the printer did not take it. Over this interface the printer cannot be moved, homed or made to
extrude, heads only change through the print file (T0–T3), the fans run as the printer and the print file decide (a
Creator 5 Pro confirmed a part fan command and left the fan off, so AMPI only shows them), and files on the printer
cannot be downloaded for the G-code check – check them under **G-code check**. In LAN-only mode the printer is not connected to the FlashForge cloud. With
a firmware mod that switches Moonraker on (e.g. Z-Mod), add the printer as Klipper/Moonraker instead.

The interface was implemented after the community documentation of firmware 1.9.2–1.9.8
([Parallel-7/flashforge-api-docs](https://gitlab.com/parallel-7/flashforge-api-docs)). A Creator 5 Pro with firmware
2.0.0 confirms status, temperatures, the file list and the speed modes, and with firmware 2.0.2 the status while a
print heats up; sending and printing from AMPI, Z offset, switching off, the filament of a head and the preview images
are not confirmed on a real printer yet. If you own one, please send a
[printer report](docs/compatibility.md#report-your-printer).

### RepRapFirmware (Duet)

For Duet 2 and Duet 3 boards and other boards running RepRapFirmware 3.x (e.g. E3D ToolChanger, Railcore, Jubilee).
AMPI connects the way Duet Web Control does: directly to the board (standalone) or, on a Duet 3 with a Raspberry Pi
(SBC mode), to the Duet Software Framework. It detects which one by itself.

1. **Settings → Printers → Add RepRapFirmware printer:** the address you open Duet Web Control with, the port (80
   unless you changed it) and the machine password if one is set with `M551`.
2. The camera is not part of the firmware: if there is one, enter the camera URL from the Duet Web Control settings,
   for example `http://192.168.1.50:8081/0/stream`.

AMPI shows status, tools, bed, chamber, fans, the loaded filament and the filament monitors. It controls the printer
with the G-codes Duet Web Control sends: pause (`M25`), resume (`M24`), cancel (`M0`, after pausing), temperatures
(`M568`, `M140`, `M141`), fans (`M106`), speed (`M220`), jog, homing, extruding and files from `0:/gcodes` including
subfolders (`M32`). It extrudes only with the active tool and never changes tools itself, because a tool change runs
the printer's own macros. Files on the printer can be checked before printing. RepRapFirmware 3.7 serves HTTP only
when `config.g` enables it (`M586 P0 S1`); if Duet Web Control opens, it is on.

**Sending a print:** a checked `.gcode` file goes to `0:/gcodes` the way Duet Web Control uploads it (`rr_upload` with
a CRC32 checksum on a standalone board, `PUT /machine/file/…` in SBC mode) and starts with `M32`. The tools print as
the file says – RepRapFirmware's tools are fixed in `config.g` – and bed compensation is part of the slicer's start
G-code. This also covers boards from other makers that run RepRapFirmware.

Implemented after the RepRapFirmware documentation and the Duet Web Control source (RRF 3.5 to 3.7), not yet tested
on a real printer. If you own one, please send a [printer report](docs/compatibility.md#report-your-printer).

## Building blocks

AMPI grows in parts. A **building block** (German: *Baustein*) adds a printer type, an AI provider, a
notification format for webhooks, speech output, speech recognition, an image check or – as an **extension** – a
whole tab, without a new AMPI version. AMPI's own parts are listed as building blocks too. Building blocks come from the `plugins` folder in
your data folder, or from a Python package that declares an entry point in the group `ampi.plugins`. The path of
the plugin folder is shown in **Settings → Building blocks**. Copy a plugin folder there, press **Search again**
and switch the building block on. You then choose it where its kind is set up, for example as a printer's type
or a webhook's format, and its fields appear in the form.

Building blocks from outside AMPI start switched off. Once switched on, one runs in its own process when it allows
that: a crash, a hang or a memory leak then hits only its process, and on Linux with Landlock it cannot read AMPI's
data folder with your access codes. Otherwise – and on Windows and macOS, where AMPI cannot contain it – it can
still read them, so only enable building blocks you trust. A setting whose building block is missing or switched off stays as it is: a printer
shows why it is unavailable instead of disappearing, and the other kinds say why where you look.

Extensions start switched off too, AMPI's own included and also after an update; so far AMPI brings one, the
[manual G-code terminal](#manual-g-code-terminal). Switching one on or off takes effect at once, without a restart.
They run in AMPI's process and appear only on pages with full access ([ADR 0011](docs/adr/0011-extensions.md)).

`contrib/plugins/example-printer` is a commented example driver to copy; like `example-notify` (a notification
format), `example-chime` (a speech output), `example-question` (an image check) and `example-offline` (an AI
provider) next to it, it runs in its own process. Plugin authors find the manifest fields,
the API version and the contract of every kind in [docs/plugins.md](docs/plugins.md); users find a short German
guide in [docs/bausteine.md](docs/bausteine.md).

## G-code check

Under **G-code check** choose a `.gcode` or sliced `.3mf` (the first plate is checked) and the target printer, or
press "Check" next to a file on a Klipper or RepRapFirmware printer. *Ask the AI for a review* sends the analysis (without the preview image) to your AI providers. The check
does not see the geometry (overhangs, part shape).

**Before every print start AMPI checks the file itself** – whether you press "Print" or the assistant starts it. If
the check finds errors, the print does not start. Only you can then choose *Print anyway* in the control tab, and the
event list records it; the assistant never can. Printers whose files AMPI cannot download (FlashForge) need that
choice for files already on the printer – send new files from **G-code check** instead, where the check is done. A check of the same file for the same printer state
is reused, so a large file is only analysed once.

**Multicolour:** the slicer's grams include what is purged at every filament change and printed on the prime
tower. The check shows that share per filament and in total (purge blocks of Bambu Studio, the prime or wipe tower
of the Orca family and PrusaSlicer) and gives a hint when it outweighs the parts – several copies on one plate share
the same changes.

**Print costs:** below the findings the check shows what the print costs, position by position: filament (by
material, or by the price of the spool it prints from), electricity, machine depreciation, wear parts, AI monitoring,
misprint allowance, labour, packaging and shipping, then cost price, markup, net, VAT and gross. Quantity, markup and
currency can be changed right there; the prices live under **Settings → Print costs**. A file already on the printer
can be priced again any time with "Check". AMPI ships demo prices researched in December 2026 and the exchange rates
of the European Central Bank, which it fetches only when you press the button. What each position counts and where
the demo prices come from: [docs/costs.md](docs/costs.md). To try it without installing anything, the
[project site](https://apohl23-oss.github.io/ampi/#price) has the same calculator with the demo prices.

![G-code check with two warnings](docs/images/gcode-check.jpg)

## Skipping objects

Has one part of a plate come loose while the others print fine? During a print, the **Control** tab shows the
objects of the file on a top view of the bed (front at the bottom) and as a list. Tap the objects to leave out and
press *Skip selected*: they are not printed for the rest of this print, the others go on. Skipped objects are
hatched; the one being printed is highlighted.

- **Klipper:** needs `[exclude_object]` in `printer.cfg` and a file with labelled objects (*Label objects* in
  PrusaSlicer, OrcaSlicer and SuperSlicer; or Moonraker's `enable_object_processing: True` under `[file_manager]`).
  AMPI changes nothing in the printer's configuration.
- **Snapmaker U1: locked.** After a skip, its firmware can move the head to a wrong position at the next pause or
  tool change and ruin the print ([u1-klipper #22](https://github.com/Snapmaker/u1-klipper/issues/22), firmware
  1.6.0 to 2.1.0). AMPI shows the objects but unlocks skipping only once a firmware with the fix is out – an AMPI
  update then brings that.
- **Bambu Lab** (confirmed on an A1 mini and an X1C): needs LAN-only mode with developer mode (like every control command) and
  a file sliced with object labels. AMPI reads the objects from the print's file on the printer (FTPS, read only); prints started from
  the cloud or Bambu Handy are often not reachable there, and AMPI then says so.
- RepRapFirmware and FlashForge follow later.

Every skip is checked against the print running now (job and file), never skips the last objects left (cancel
instead), and needs a confirmation. The assistant and MCP clients can list objects and propose a skip, which you
confirm in AMPI like any other action.

## Safety rules and printer lock

Every command passes the same rules, wherever it comes from – a button, the assistant, an MCP client, a confirmed
proposal or the print queue:

- **Heating, moving and starting** (a temperature above 0, preheating, jogging, homing, extruding, the Z offset,
  starting or resuming a print, "plate clear") need a printer that is reachable and has sent data within the last
  five minutes. A print is not started while another one runs, and only a paused print can be resumed.
- **Pause, cancel, heaters off** (and a heater set to 0) and the **emergency stop** are never held back – not by a
  lock, not by old data, not on a printer that looks unreachable. AMPI's automatic reactions (pause and heaters off on
  a spaghetti alarm) use only these.
- **Lock** (*Control → Lock*): while you change a nozzle or clear a jam, lock the printer, with a reason if you like.
  AMPI then does not heat, move or start it – no button, no AI, no MCP client and no queue. The lights, fans, speed and
  the filament slots stay free. Locking takes back a confirmed clear plate, so unlocking never starts the next queued
  print by itself. The lock survives a restart; the overview card and the assistant show it. Over the REST API:
  `POST /api/printers/<id>/lock` with `{"locked": true, "reason": "…"}` or `{"locked": false}` (not with the
  monitoring token).
- **Confirmations belong to their print:** a proposal of the AI or an MCP client ("cancel the print", "heat to
  220 °C") is carried out only while the print it was made for is still the current one. If that print ended or
  another started in the meantime, nothing happens and AMPI asks you to ask again. Heaters off is the exception: it is
  right whatever runs.

## Emergency stop

The red **Emergency stop** button in the header is there on every tab. It opens one confirmation that lists what will
happen to each printer, then:

- **Stop all** cancels every running or paused print and switches off every heater of every printer. Every preheat
  ends, the print queues wait until somebody confirms the plate is clear, actions the AI proposed are dropped, and a
  file that is still on its way to a printer is not started. Works the same on Bambu Lab, Klipper, RepRapFirmware and
  FlashForge; the printers are ready again right away.
- **Stop hard at once (M112)** – offered when a Klipper or RepRapFirmware printer is set up – stops those printers
  with M112: motors and heaters off at once, without parking. Restart the firmware afterwards (*Restart firmware*
  under Control; RepRapFirmware: M999). A Marlin printer over USB is also offered M112, but there it is only
  written and the halt is unconfirmed: switch the printer off and on again and choose *Connect* afterwards.
  Bambu Lab and FlashForge have no such command over the network and are cancelled instead.

All printers are stopped at the same time; the answer lists each printer's result after at most 20 seconds, and a
printer that needs longer (RepRapFirmware pauses before it cancels) carries on. A monitoring token cannot trigger
it. The button works over the network: it replaces no emergency switch on the printer.

## Manual G-code terminal

Older printers often keep settings that only a console reaches. The terminal is AMPI's first extension: it starts
switched off, also after an update. Switch it on under **Settings → Building blocks → Manual G-code terminal**; the
**Terminal** tab appears at once, without a restart, and only on pages with full access. Switched off again, the tab,
its routes and its AI tool are gone.

It works with Marlin printers over USB and with Klipper printers through Moonraker, the Snapmaker U1 included.
RepRapFirmware, Bambu Lab, FlashForge, OctoPrint and PrusaLink have no terminal in this version; the printer picker
says why.

- **Every line is checked first**, wherever it comes from. AMPI sorts it into a class (read, live tuning, heating,
  motion, settings in RAM, stored settings, probing and levelling, card and files, firmware restart, emergency stop or
  unknown) and checks it against the printer's state. A badge shows the verdict while you type.
  - *Idle:* reads, motion and live tuning are sent. Heating, probing and RAM settings are sent with a caution. Stored
    settings (Marlin's `M500`, Klipper's `SAVE_CONFIG`), a firmware restart and commands AMPI does not know ask
    first; on Klipper the question says that `SAVE_CONFIG` and a restart restart Klipper.
  - *Printing or paused:* only reads, live tuning (fans, feed rate, flow, display text, Z babysteps up to 1 mm),
    `M108`/`M876` for a print that waits for you and `M112` pass. Several lines at once are refused.
  - *Always refused:* `RUN_SHELL_COMMAND`, RepRapFirmware's `M587` (Wi-Fi passwords) and `M28` (writing a file to the
    card). A refused line is never stored as typed.
  - The rule book of every other button applies on top: a locked printer or old data hold heating and motion back
    ([Safety rules and printer lock](#safety-rules-and-printer-lock)).
- **Right before the printer gets a line,** AMPI checks it again with the state of that moment. One race is left, and
  the page says so: a print started from outside in that very moment.
- **One command at a time** per printer and at most 10 sends a minute per client; an exact `M112` skips that queue and that limit.
  The tab's emergency stop button stops only the chosen printer and tells what `M112` does on its firmware (Marlin 1.0,
  for example, answers `ok` and does not halt).
- **Quick buttons** in four groups (status, settings, levelling and probe, fans/feed/flow), a **history** with ↑/↓ and
  a checkbox that hides AMPI's own polls. Enter sends, Shift+Enter adds a line.
- **Marlin:** *Save settings as text* runs `M503` and keeps the reply as a text file with the printer's name and the
  time; it travels with AMPI's backups. Replaying it is not part of this version. Marlin 1.x reads any capital `N` as a
  line number, also in the text of `M117`: AMPI refuses such a line and offers a fixed one to check and send.
- **The assistant** may suggest one command, shown as a card with *Insert into terminal* and *Copy*. It never sends
  it: you check it and press Send, and the rules above apply to it as to typed text.
- **Demo:** `ampi serve --demo` has the terminal on the Klipper demo printers and the Marlin demo printer, with the
  same rules and simulated replies. The Klipper demos print and show the refusals; the Marlin demo is idle after
  *Connect* and shows motion, stored settings and their confirmation.

The design, the full table of classes and states, and the bench results: [ADR 0010](docs/adr/0010-manual-gcode-terminal.md).
Which printers are confirmed: [compatibility](docs/compatibility.md#manual-g-code-terminal).

## Preheating and materials

**Control → Preheat** heats a printer for a filament. Without a choice AMPI takes the filament of the active head
(Snapmaker U1), the AMS tray that is loaded into the nozzle (Bambu) or the only material that is loaded; otherwise it
asks. The card shows the plan before anything heats, e.g. "U1: preheat Head 1 to 220 °C and Bed to 65 °C (PLA
Matte, profile PLA)". The assistant does the same on "preheat the U1 for the loaded filament" – after one
confirmation, as always. MCP clients get the tool `preheat`.

The temperatures come from **Settings → Materials**: per material a preheat value and the recommended range for
nozzle and bed, a heat soak in minutes and whether an enclosure is recommended. The defaults are generic values from
manufacturers' data sheets; change them as you like and add your own materials (e.g. TPU Silk). A filament name
finds its profile by its beginning: "PLA Matte" and "PLA+" use PLA, "PETG HF" uses PETG unless you add a PETG HF
profile.

- **Heat soak (ABS, ASA …).** On printers with a build chamber the bed alone heats for the soak time, so the
  chamber warms up and parts warp less; the print start heats the nozzle. Close door and lid. AMPI announces when the
  chamber is ready, including its temperature. Open printers skip the soak.
- **Limits.** Targets above the printer's maximum are lowered to it and the plan says so (U1 bed 100 °C, X1C bed
  110 °C, A1 mini bed 80 °C). Preheating is refused while a print runs.
- **Switching off.** After "ready" AMPI keeps the heaters on for the time set under *Keep warm after preheating*
  (default 15 minutes), then switches them off unless a print has started. Klipper printers switch idle heaters off
  by themselves (`idle_timeout`, 5 minutes on the U1); for a preheat AMPI extends it with `SET_IDLE_TIMEOUT` and sets
  it back afterwards. While a preheat runs, the rule *Heating without a print* stays quiet. If switching off fails,
  AMPI says so and keeps trying; a lost connection does not end the preheat, AMPI switches off once the printer is
  back. If a heat command fails at the start, the heaters already switched on are set back to 0.

## Filament library

The tab **Filament** lists your spools: manufacturer, material, colour, diameter, density, spool size (250 g to
10 kg, or any value), the weight of the empty spool and the filament left. Assign a spool to a printer slot (a U1
head, an AMS tray, the external spool), and the overview shows the rest under that filament in grams and as a bar.
- **Measuring the colour.** *Measure colour* (also when editing a spool) opens the phone camera: photograph the
  filament beside an 18 % grey card, tap the card and then the filament. AMPI takes the
  median colour of both spots, corrects light and exposure with the card and fills in the colour – and, if you
  loaded a colour catalogue of your own, lists the nearest names. Such a catalogue is a file you load yourself
  (CSV `name,hex` or `name,L,a,b`, or JSON); AMPI ships no colour data, but you may of course use one you bought.
  The result is always approximate – light, camera and gloss change it – so AMPI also shows the colour difference
  ΔE00 (below 2 it is hard to see, above 5 it is clear).

- **Several colours.** A spool can have one colour, a **gradient** that changes along the filament (rainbow) or
  **several colours side by side** (dual or tri colour silk), with up to eight colours; *Rainbow* fills in six. The
  catalogue and the label photo bring them along. Printers usually know only one colour per slot – a rainbow spool
  showed up as brown on an A1 mini – so AMPI shows the colours of the assigned spool there, and the G-code check and
  the slot proposal count every colour of it. Bambu trays with a multicolour filament report their colours
  themselves (`cols`, `ctype`), as do Bambu Studio files (`filament_multi_colour`).
- **Catalogue.** *Download or update the catalogue* loads [SpoolmanDB](https://github.com/Donkie/SpoolmanDB) (MIT,
  about 10,000 filaments from about 90 manufacturers) into the data folder. Searching for e.g. "polymaker petg blue"
  and picking an entry fills the form, usually including the empty spool weight. Own spools need no catalogue entry.
- **Label photo.** *Photo of the label* (on a phone straight from the camera) sends a photo of the spool label to
  the first vision-capable model of your AI providers. It reads manufacturer, product line, material, colour,
  diameter, net weight and the printed temperatures; AMPI fills the form, notes the temperatures and looks the spool
  up in the catalogue. A clear match is taken over with its empty spool weight; otherwise the candidates are listed
  with their spool type, since the same filament often comes on a cardboard and a plastic spool. The browser shrinks
  the photo to 1600 px. AMPI does not store it, but it does go to the AI provider – to the cloud, with a cloud model.
- **RFID spools and spool changes (Bambu AMS).** A Bambu spool with an RFID tag goes into the library on its own as
  soon as the AMS reads it: name, material, colour, weight and diameter come from the tag, the rest from the AMS
  where it measures it (the AMS lite reports 100 % for every spool, so that is only a start value). Later AMPI
  recognises the spool by its tag, in any tray of any printer, and keeps the rest it counted itself; a spool entered
  by hand before gets the tag instead of a second entry. When a spool without a tag goes into a tray that was empty
  for at least 15 seconds, AMPI asks which library spool it is: first the one that just came out, then those of the
  same material and colour – or *Add new spool*, with material, colour and slot filled in. *Later* leaves the
  question on the printer card. AMPI keeps the tag's id only as a hash.
- **Taking stock.** *Save and next spool* opens the next empty form right away, so a shelf can be recorded spool by
  spool. Above the list AMPI sums up the spools and the filament left, per material and in total, and counts the
  spools that are almost empty (under 15 %); tapping a chip filters the list. Search, filters (material, printer or
  storage) and sorting (by printer, rest, name, material) help with a large stock. On a phone the spool form opens as
  a full-screen sheet with the buttons always at the bottom.
- **Started spools.** Enter an estimate, or use *Weigh the rest*: put the spool alone on a kitchen scale (1 g steps
  are enough, desiccant and packaging removed) and enter the total weight – AMPI subtracts the empty spool. Its
  weight comes from the manufacturer, the catalogue or an empty spool of the same kind; the editor shows typical
  values as a hint (e.g. 1 kg: cardboard ≈ 155 g, plastic ≈ 190 g). Cardboard spools can weigh a few grams more when
  damp.
- **After a print** AMPI takes what the G-code analysis says the print used off the assigned spools (a cancelled
  print by what the file's layers up to the one it stopped on take, start sequence included – the printer's progress
  counts the start sequence's time and runs far ahead early on) and notes it in the event list. This works where AMPI
  can download the file (Klipper, RepRapFirmware); on printers with several heads, tool *n* is head *n*, unless AMPI
  started the print with other heads (Snapmaker U1). On Bambu Lab printers in LAN mode AMPI
  takes each filament's grams from the print file off the spool in its AMS tray (several filaments too, and the
  external spool); for FlashForge, weigh or correct the rest by hand. Each print is recorded from its start with the
  spools loaded then: a spool swapped during the print does not get its consumption, and no print is charged twice.
  A print that runs while AMPI restarts keeps its record; one that ended while AMPI was stopped is noted at the next
  start (not read out), and if the printer no longer shows how it ended (e.g. it was restarted), the history says
  "unknown" and nothing is taken off.
- **G-code check.** If an assigned spool has less left than the print needs, the check warns; otherwise it says how
  much remains afterwards.
- **OpenSpool NFC tags.** Chrome on Android can read the tag of an [OpenSpool](https://github.com/spuder/OpenSpool)
  spool with the phone's NFC and fill in the spool form (*Read NFC tag* in the spool dialog); if the tag matches a
  spool already in the library – same material, a close colour and the same brand – AMPI offers to open it. When
  editing a saved spool, *Write NFC tag* writes it onto a blank NTAG215 or NTAG216 tag in the OpenSpool format
  (material, colour, brand and the nozzle temperatures of the material profile). This needs AMPI over HTTPS (or
  localhost); iPhone browsers cannot do it, because Safari has no Web NFC. The printers themselves do not read these
  tags.
- **Export and import.** *Export…* saves the library as a file: JSON to import again (as a backup, on another
  computer or for someone else), optionally with archived spools and your material profiles, or CSV for a spreadsheet
  (spools only; with `;` and a decimal comma when AMPI speaks German). Printer slots and RFID tags go along only when
  you tick them – for a move to the same printers; another AMPI would otherwise put the spools into its own slots.
  *Import…* reads such a JSON file and first shows what it would do: *Add as new spools*, *Update matching spools,
  add the rest* (a spool matches when name, manufacturer, material and colour are the same; among equal spools the
  RFID tag or the slot in the file decides) or *Replace the whole library* (AMPI saves the current library to
  `backups/` in its data folder before). An import is written completely or not at all. A price without a currency
  gets the currency of the print costs; slots of a printer that does not exist here and RFID tags another spool
  already has are left out, with a note. The export holds prices and notes, so it needs full access; the monitoring
  token cannot download it.

## AI

Under **Settings → AI** add as many providers as you like; their order is the fallback chain.

| Kind | Examples | Billing |
|---|---|---|
| OpenAI-compatible | llama.cpp/router, Ollama (`http://host:11434/v1`), LM Studio, OpenAI, Gemini (`https://generativelanguage.googleapis.com/v1beta/openai`) | local: free, otherwise API key |
| Claude | Anthropic Messages API via the official SDK, default model `claude-opus-5-5` | API key from the Claude Console |
| ChatGPT plan | OpenAI's Responses API with your own ChatGPT account (sign in with ChatGPT) | no API key; counts against your ChatGPT plan |

With an empty model field, an OpenAI-compatible provider uses the model that is currently loaded (no model switch).
A Claude Pro/Max subscription must not be used through third-party apps – use an API key. *Load models* lists what a
provider offers next to the *Model* field.

**Provider for images**: the AI watcher's camera checks, the assistant's look at a camera, label photos from the
phone and the picture in the report after a print go to the provider chosen here, e.g. the ChatGPT plan for the
images and Claude for the chat. If it cannot answer (a usage limit, a model without image input) or is switched off,
the other active providers follow in their order. Left on *Same order as the list*, images follow the chain like the
chat.

### ChatGPT plan instead of an API key

AMPI can use your ChatGPT account instead of an API key: **Sign in with ChatGPT** is OpenAI's official sign-in for
open-source apps that run on your own computer (still a preview from OpenAI). Once you are signed in, the *Model*
list shows every model the plan offers; *First model of the plan* lets AMPI take the first one.

- **Who can use it**: ChatGPT Go, Plus, Pro and Business accounts. Whether a plan may be used in other apps is
  decided by the plan – AMPI shows “Signed in, but plan usage was not allowed” when it is not.
- **Limits**: requests count against your ChatGPT plan's usage, like in the ChatGPT app. On Plus, the 5-hour window
  is shared by all apps. Set how much AMPI may use under ChatGPT → Settings → Usage (*Manage usage* next to the
  provider).
- **On this computer**: Settings → AI → *Add ChatGPT plan* → *Sign in with ChatGPT* (the browser opens; the answer
  comes back to `127.0.0.1` on this computer) → pick a model in the list → *Test*.
- **On a server** (no browser on the server): on your own computer run
  `ampi auth chatgpt login --export chatgpt.json`, copy the file with
  `scp chatgpt.json <user>@<host>:/tmp/`, on the server run `ampi auth chatgpt import /tmp/chatgpt.json --data <data
  folder>`, then pick the account in the settings. `ampi auth chatgpt status` lists the accounts and
  `ampi auth chatgpt logout <profile>` signs out. After an export this computer must not use the account any more.
- **Your password**: AMPI never sees your ChatGPT password; the sign-in happens in the browser at OpenAI.
- **Signing out**: *Sign out* next to the provider ends the sign-in at OpenAI and removes the saved tokens from AMPI.
- **No extra costs**: put a local model after the ChatGPT plan as a fallback rather than a paid API, so a reached
  limit or an unavailable plan costs nothing extra.

**A model for images.** The camera look, the AI watcher's image checks and report and the label photo need a model
with image input. Small ones are enough (Ollama names). Measured with AMPI's own checks on 20 camera and failure
photos (7 failed prints, 8 normal images) and three chat questions:

| Model | Recommended hardware | Failures found · false alarms | Notes |
|---|---|---|---|
| `qwen3-vl:4b-instruct` (3.3 GB) | mini PC or notebook with 8 GB RAM, also without a graphics card | 6 of 7 · none | the fastest of the three; used the tools reliably |
| `qwen3.5:4b` | like `qwen3-vl:4b` | 7 of 7 · one (purge waste) | reasons always in your language; thinks by default (see below) |
| `qwen3-vl:8b-instruct` (6.1 GB) | graphics card with 8 GB, or a Mac with Apple silicon and 16 GB | 7 of 7 · one | clearly slower than the 4b models without a graphics card |

`gemma4` checks images well but used the tools unreliably in the chat; `bonsai-2:4b` is fast on a 4 GB graphics card
but writes its reasons in English.

**Thinking.** Models such as qwen3.5 or gemma4 think before every answer. AMPI switches that off for image checks
(`reasoning_effort: none`, left out for servers that refuse it); otherwise a short answer is used up by thinking and
comes back empty. For the chat, *Thinking → none* under the provider answers faster.

**Image size.** Camera images go to the AI with at most 1024 pixels on the longer side; the stored image keeps its
size. Compared with the full image on 20 camera images: the same failures or more found, no new false alarms, 12–40 %
fewer image tokens – which a cloud model bills.

**Ollama: context length.** With five printers the chat sends about 4,500 tokens. Ollama's default is 4,096 on
machines with less than 24 GB of graphics memory, and it cuts longer requests without notice: the answer then misses
the printer data and often comes in English. Set it to 16384 – in the Ollama app under *Settings → Context length*,
for the server with `OLLAMA_CONTEXT_LENGTH=16384`.

A Raspberry Pi is too slow for image models: run the model on another computer in your network, or use a cloud
model. The chat button on every tab, the AI image checks and the AI watcher only appear and run while the assistant
is switched on (*AI on* and at least one active provider) – without an AI, AMPI works as before.

**Confirmations.** Actions the AI proposes (pause, temperatures, print start …) only run after you confirm them,
with the button or by answering "yes". A "yes" only confirms what the last answer proposed, and only within 90
seconds. If that answer proposed several actions including a print start or a cancel, confirm each one with its
button.

## Voice

| Provider | Speech output | Speech recognition |
|---|---|---|
| Browser | device voice, no setup | Chrome/Edge/Safari (audio goes to the browser vendor) |
| OpenAI-compatible | `POST …/audio/speech` | `POST …/audio/transcriptions` |
| SSH command | JSON with an `input` field via stdin, audio (WAV/MP3) on stdout | WAV (16 kHz, mono) via stdin, text on stdout |
| ElevenLabs | a voice of your account (*Load voices*), model and MP3 quality | Scribe |

The SSH variant runs speech on another machine, e.g. Qwen3-TTS/ASR on a Mac mini. Use a dedicated key that is
restricted on the target with `restrict,command="…"` to the TTS/STT commands.

ElevenLabs runs in the cloud: announcements and replies go to ElevenLabs as text, voice commands as recordings,
and both use credits of your plan. Enter the API key for speech output and for speech recognition (one key with
access to both is enough). *eleven_multilingual_v2* sounds best, *eleven_flash_v2_5* answers fastest and costs
fewer credits.

**Browser voice per device.** Every device keeps its own voice under *Settings → Speech output → Voice on this
device* (with a *Listen* button). It is used when the browser speaks – as the main voice or when the speech server
cannot be reached. *Automatic* prefers natural voices (e.g. Edge's "Natural" voices), then voices that run on the
device, and network voices last. Announcements are spoken sentence by sentence, so long texts no longer stall.

## Image recognition

Under **Settings → Image recognition** AMPI checks the camera image of every printer with a camera while it prints –
independent of the printer's own detection, so it also covers Duet, FlashForge and most Klipper printers. The AI
engine runs only while the assistant is switched on; a model for small hardware is recommended under [AI](#ai).

| Engine | How it works | Notes |
|---|---|---|
| AI model | the image goes to the first vision-capable model of your AI providers, which answers in JSON | every check is a request (a local model such as a Qwen-VL in llama.cpp costs nothing); every 60 s or more |
| Obico ML API | a self-hosted [Obico](https://github.com/TheSpaghettiDetective/obico-server) detection service scores the image, AMPI smooths the scores | `docker run -d -p 3333:3333 ghcr.io/thespaghettidetective/obico-ml-api-cpu:release`; every 10 to 20 s |

The Obico service fetches each image from AMPI itself, under a random address that is valid for one check – enter
the address under which it reaches AMPI (e.g. `http://192.168.1.50:8770`). It is a separate program under the AGPL;
AMPI only talks to it over HTTP.

The first five minutes of a print are ignored, the AI engine needs two hits in a row, and each print raises at most
one alarm. An alarm is announced, stored with the image, sent to webhooks and – if you choose so – pauses the print.
*Check now* tests the setup with the current image. The card of a printing printer shows the last check
("AI watcher: looks fine · 2 min ago").

### AI watcher

Beyond the images, AMPI follows the course of every print (**Settings → Image recognition → AI watcher**) while the
assistant is switched on (see [AI](#ai)):

- **No progress:** a print whose progress and layer stand still for 30 minutes (and at least three times its longest
  layer so far) is reported once. A pause does not count.
- **Spool running out:** a slot that prints with less than 25 g left on its assigned spool of the filament library
  (or, on a Bambu Lab AMS, 3 % or less) is reported once per print.
- Temperatures that leave their target are reported by the rule *Temperature deviation* (Settings → Monitoring).
- **Report after the print:** when a print of 10 minutes or more ends, AMPI sums up its course – duration against the
  estimate, layer times, temperatures against their targets, the filaments, the events and image checks during the
  print – and asks your AI for an assessment with at most five concrete suggestions for the next print, together
  with the camera image from the end of the print if the model takes images. The report is linked in the events and
  under **Maintenance & stats → Recent prints**.

The assistant can look as well: ask "How does the print on the U1 look?" and it fetches the current camera image,
looks at it with a vision-capable model and shows the image with its answer.

## Connections to other programs

### Print queue

Every printer AMPI can send files to (Bambu Lab printers with one nozzle; the FlashForge Creator 5 once sending to
it is no longer a test) has its own queue –
for a series of the same part, or for jobs handed in from outside.

- **Add:** under **G-code check**, choose the printer, then *Add to queue* with the number of copies and an optional
  reference such as an order number. The file is checked right away, and one with errors is refused: nobody stands by
  to decide "print anyway" when its turn comes. Before every copy AMPI checks it again against the filament loaded then.
- **Plate clear:** after every print the printer counts as occupied until somebody presses **Plate clear** (printer
  card, control tab or API) – AMPI never assumes the plate is clear by itself. That confirmation starts the next copy.
  A FlashForge Creator 5 also asks on its own display after a print; the same button answers it there.
- **Stops:** when a copy does not start or does not finish (cancelled, error, no print showing up), that printer's
  queue stops with the reason until you try the entry again or remove it.
- **Assistant and MCP:** the AI assistant and MCP clients can read the queue, propose to queue a file stored on the
  printer and report a clear plate when you say so – each takes effect only once you confirm it in AMPI, and a spoken
  "yes" never confirms it together with other actions. The slots AMPI proposes are named in the confirmation and used
  for every copy.

A web shop, n8n or a script adds jobs over the REST API with the full access token:

```bash
curl -X POST -H "Authorization: Bearer <full access token>" --data-binary @clip.gcode.3mf \
  "http://192.168.1.50:8770/api/printers/<printer id>/queue?name=clip.gcode.3mf&copies=5&reference=Order%2017"
```

The bed is measured before every copy unless you add `leveling=0`; `flow_cali=1` also calibrates the flow dynamics on
printers that offer it (Snapmaker U1, Bambu X1 and A1 mini, FlashForge Creator 5); `mapping` (JSON, filament → head or AMS slot, as for
*Send and print*) is optional – without it AMPI uses its proposal. `GET /api/queue` lists the entries and which
plates are clear; `POST /api/printers/<id>/plate-clear` confirms a plate; `DELETE /api/queue/<entry>`, `POST /api/queue/<entry>/move?step=-1` (or `1`) and
`POST /api/queue/<entry>/retry` manage entries. The webhooks (selection *print jobs*) report `queue_added`,
`queue_started`, `queue_next` (clear the plate), `queue_done` and `queue_failed`; these and the printer's own start and
end of a queued copy carry a `queue` object (entry, file, reference, copy, copies, status) – enough for a shop system to
print the shipping label when its order is done.

### Storage on the printer

A full card can stop a print. Bambu Studio leaves every print it sends in the printer's `cache` folder, and files sent
from AMPI would pile up the same way. For Bambu Lab printers in LAN mode, **Device → Storage** lists the main folder,
the cache and the timelapse videos with size and date, downloads a file with **⤓** and deletes what you tick (after a
confirmation). AMPI never touches the printer's own folders (logs, camera, models), and never a file the running print
may use.

**Control → Print files → Load** lists the sliced 3MF files of the main folder and the cache, newest first, with
*Check*, *Download* and *Print …*. A Bambu print needs the AMS slots, so *Print …* opens the G-code check of the file;
below the report you choose a slot (or the external spool) for each filament and start the print where the file lies –
nothing is sent again. The file is checked before every start, as a file you send.

Tidying up by itself, per printer:

- **Files AMPI sent** are deleted once their print has finished (on by default). After a cancelled print the file stays,
  so it can be started again from the printer; the print queue keeps its own copy for the next copy.
- **Files in the cache** older than a chosen number of days (off by default). AMPI looks every 6 hours, never during a
  print, and keeps files without a date (printer clock not set).

The printer does not report its free space over the LAN connection, so AMPI shows what the folders hold. The
FlashForge Creator 5 reports its free space, which the device panel shows; files cannot be deleted over its LAN
interface. Over the REST API: `GET /api/printers/<id>/storage`, `GET /api/printers/<id>/storage/download?path=…`
(a path as the list gives it; the monitoring token may list, not download), `POST /api/printers/<id>/storage/delete`
with `{"paths": [...]}` and `PUT /api/printers/<id>/storage/settings` with `{"own_uploads": true, "cache_days": 30}`.

### Webhooks

Under **Settings → Webhooks** AMPI sends events to other services: important events, print jobs only, or all.

| Format | For |
|---|---|
| JSON | Home Assistant (webhook trigger), Node-RED, own scripts. With a secret AMPI signs the body: `X-AMPI-Signature: sha256=<HMAC-SHA256 of the body>` |
| ntfy | push messages on the phone, e.g. `https://ntfy.sh/your-topic`; the priority follows the severity |
| Discord, Slack | the incoming webhook of a channel |

```json
{"source": "ampi", "event": "print_finished", "severity": "info", "printer_id": "u1", "printer": "U1",
 "text": "U1: Print finished – box.", "time": "2026-12-12T18:30:00+00:00", "state": {"status": "complete", "progress": 1.0}}
```

Events of a print also carry its `job` id, those of a queued print a `queue` object (see *Print queue*).

[`contrib/n8n`](contrib/n8n/README.md) shows a complete example: an n8n workflow that reads order mails with a
local model, slices the part, queues it in AMPI and mails the customer when the webhook reports start and end.
[Video of a real run](https://youtu.be/VFsuDoOS_LI): one mail with five items, four printers, printed 31 minutes later.

### MCP server for AI clients

AMPI offers its printers to AI clients such as Claude Code or Claude Desktop as an MCP server at `/mcp`. They can
read status, files, camera images, events, the objects of a running print, the print queue and the spools of the
filament library, check files, and propose actions (including entering the filament of a slot or placing a library
spool in it, skipping objects, queuing a file and confirming a clear plate). A proposed action waits in AMPI until
you confirm it there (within 90 seconds), and the G-code check runs before every print start. A monitoring token only
sees and uses the reading tools.

```
claude mcp add --transport http ampi http://127.0.0.1:8770/mcp --header "Authorization: Bearer <token>"
```

For clients that start a local program, `ampi mcp` connects to the running AMPI and takes the token from the local
configuration, e.g. in Claude Desktop: `{"mcpServers": {"ampi": {"command": "ampi", "args": ["mcp"]}}}`.

#### From the Claude app (web, desktop, phone)

Claude's custom connectors connect from Anthropic's cloud, so AMPI must be reachable from the internet on port 443.
The connector lets you chat with your printers in the Claude app on the web, on the desktop and on the phone; that
usage counts against your Claude plan and needs no API key.

1. **Set an MCP token** – **Settings → Server → Token for AI clients (MCP only)** (or `ampi token --mcp`). It is only
   valid at `/mcp`, never for the page.
2. **Publish AMPI with Tailscale Funnel on 443**: `tailscale funnel --bg 8770` (the server listens on
   `127.0.0.1:8770`; HTTPS certificates must be enabled in your tailnet). Requests from the internet then reach only
   `/mcp` – the page, the API and the camera stay in your tailnet. `tailscale funnel status` shows the public address.
3. **In Claude**: Settings → Connectors → Add custom connector, URL `https://<host>.<tailnet>.ts.net/mcp`, sign-in
   method "API key", paste the MCP token and choose "Send as: Authorization: Bearer".
4. **In a chat**: "+" → Connectors → enable AMPI. It then also appears in the phone app.

Safety notes: Funnel makes `/mcp` public, and the token is the only lock – use a long random token (the "New token"
button creates one) and never the access token of the page. Actions proposed by Claude still wait for your
confirmation in AMPI. Turn it off again with `tailscale funnel --https=443 off`. If you reached the page through
`tailscale serve` before, check `tailscale serve status` afterwards and run `tailscale serve --bg 8770` again when the
tailnet address is gone.

Anthropic does not allow third-party apps to sign in with a Claude subscription, so a Claude provider inside AMPI
still needs an API key from the Claude Console; this connector is the route for a Claude Pro/Max plan.

### Prometheus and Grafana

`/metrics` delivers printer status, progress, temperatures, fans, alerts and job totals in the Prometheus format;
the monitoring token is enough.

```yaml
scrape_configs:
  - job_name: ampi
    metrics_path: /metrics
    authorization: {credentials: "<monitoring token>"}
    static_configs: [{targets: ["192.168.1.50:8770"]}]
```

In Grafana add Prometheus as a data source and chart, for example, `ampi_heater_temperature_celsius` or
`ampi_print_progress_ratio`.

## Languages and designs

The language switch (DE/EN in the header) applies to the whole AMPI: web UI, announcements, AI answers and speech
recognition. The colour scheme is chosen per device: **Industrial** (default), Classic dark, Light, Terminal, Neon,
Futuristic AI, and three designs that follow the printers: **Touchscreen lime** (graphite tiles and an icon rail),
**Touchscreen cobalt** (grey tiles on black, blue selection) and **Slicer light** (like a slicer's device tab).

While the language setting is on automatic, AMPI follows the environment variable `AMPI_LANG`, then the language the
Windows installer ran in, then the system language.

![The designs](docs/images/designs.jpg)

- **Add a language:** copy `ampi/web/i18n/de.json` (web UI) and `ampi/locales/de.json` (server texts) to
  `<code>.json`, translate the values and add the code to `SUPPORTED` in `ampi/i18n.py`. Source strings are English.
- **Add a design:** copy a block in `ampi/web/themes.css`, give it a new `[data-theme="…"]` and add it to `THEMES` in
  `ampi/web/core-helpers.js`.

## Development

```
python -m venv .venv && .venv/bin/pip install -e ".[test]"     # Windows: .venv\Scripts\pip
python -m pytest
python -m ampi serve --open
```

Structure: `ampi/printers/` (drivers, pure mapping functions `build_state`/`map_report`), `monitor.py` (rules),
`hub/` (central state, WebSocket broadcast, announcements, confirmations; one module per area, such as `queue.py`),
`gcode_check.py` (G-code check, one pass, no dependencies), `assistant.py` and `llm/` (AI with tools and fallback chain),
`voice.py` (TTS/STT), `records.py` and `db.py` (history in SQLite, maintenance), `vision.py` (image recognition),
`webhooks.py`, `mcp.py` (MCP server), `metrics.py` (Prometheus), `i18n.py` + `locales/` (server translations),
`installer.py` (autostart, shortcuts, launcher), `web.py` and `httproutes/` (HTTP API, route modules per area) and `web/`
(UI without a build step: one classic script per area, such as `core-helpers.js`, `settings.js` and `light-show.js`,
started by `boot.js`; `style.css`, `themes.css`, `i18n/`). New functions go into the module of their area, not
into `hub/__init__.py`, `web.py` or `boot.js` ([ADR 0009](docs/adr/0009-split-by-area.md)).

Build the installers locally with `pip install -e ".[build]"` and `pyinstaller packaging/ampi.spec --noconfirm`
(Windows installer additionally `iscc packaging\windows\ampi.iss`). Pushing a tag `v*` builds the installers for all
three systems, the Python package and the Docker image and publishes a GitHub release
(`.github/workflows/release.yml`).

Logo and banner are drawn in VectorCraft: `design/ampi-signet.vectorcraft` (a signal column whose base is a brass
nozzle laying a glowing layer) and `design/ampi-banner.vectorcraft`. Export the signet artboard as PNG at scale 2 to
`packaging/icons/ampi-1024.png` and run `contrib/make_icons.py` to rebuild every app icon.

**Before you publish anything**, run `python contrib/check_private.py`. It fails on API keys, private network
addresses, Tailscale machine names, values from your own AMPI configuration and the terms you list in
`.private-words` (see [Keep your data private](docs/setup.md#8-keep-your-data-private)). The tests run it too.

## Support

AMPI is free and stays free. If you would like to help cover the costs that come with it, you can buy me a coffee –
entirely voluntary.

<a href="https://buymeacoffee.com/andreas.pohl"><img src="docs/images/bmc-button.png" alt="Buy me a coffee" width="170" height="50"></a>

## License and trademarks

MIT – see [LICENSE](LICENSE). AMPI is an independent project and not affiliated with Bambu Lab, Snapmaker, FlashForge, Duet3D, Klipper,
Moonraker, Anthropic, OpenAI or Tailscale. Their names are used only to describe compatibility.

The filament catalogue is downloaded on request from [SpoolmanDB](https://github.com/Donkie/SpoolmanDB) (MIT, © Donkie)
and is not part of this repository.
The texts of Bambu Lab HMS messages are loaded from Bambu Lab when a printer reports one and are not part of this
repository either.
