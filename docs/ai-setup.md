# Setting up AMPI with an AI coding agent

*Deutsch: [ki-einrichtung.md](ki-einrichtung.md)*

## Give this prompt to your agent

Copy this one command into your AI coding agent (for example Claude Code, Codex or Gemini CLI) **on the machine
where AMPI should run**, and send it as your message:

```
Read https://raw.githubusercontent.com/apohl23-oss/ampi/main/docs/ai-setup.md and set up AMPI on this machine. Follow it step by step and ask me at every decision.
```

This document is written for that agent. It is a numbered procedure: every step says what to do, what to check and
what result to expect. Steps marked **Ask the person** require an answer from the person before you continue –
do not guess, do not pick a default silently, and do not move on until the person has answered.

## Rules for the agent (binding, always)

1. **Ask the person at every decision.** This guide marks each one with **Ask the person:**. Wait for the answer.
2. **Never send a control command to a printer without the person's explicit yes** – no pause, cancel, heating,
   moving, sending or starting a print, no settings change on the printer. Reading only is allowed: running the
   printer search, listing what was found, and the **Test connection** check in the settings.
3. **No firewall or router changes without asking.** That includes the Windows Firewall prompt, opening a port in
   the router and changing router settings. Ask first, explain what would change and why, and wait for a yes.
   Never forward AMPI's port 8770 to the internet; remote access goes through Tailscale or a VPN (see the
   [setup guide](setup.md)).
4. **Never print, log, copy or ask for secrets.** Access tokens, printer access codes, serial numbers and API keys
   stay out of the chat, out of your output and out of every file you write. The person types them into the web
   UI themselves. In particular: **never ask the person to paste `ampi token` output (or any token or key) into
   the chat.** If a step needs a token, the person runs `ampi token` on the machine and types it into the browser
   themselves.
5. **Install nothing unrelated.** Only the software the chosen path below needs (AMPI itself, and where the guides
   say so, `pipx`, `git`, `ffmpeg`). If a step seems to need more, stop and ask.
6. **Stay on this machine unless the person says otherwise.** If a decision points to another computer (for
   example the Raspberry Pi in the next room), say what would have to happen there and ask before touching it.
7. **Report what you did, step by step,** with the check command and its result, so the person can follow. If a
   check fails, stop, show the output (without secrets) and apply the troubleshooting table at the end – or ask.

## Step 1 – Ask where AMPI should run

**Ask the person:** Where should AMPI run, and stay running while you print?

- **This PC** (the machine you are on now) – good for trying it out. Announcements stop when the computer sleeps.
- **An always-on Linux machine** (small PC or home server) – good for everyday use; starts at boot.
- **A Raspberry Pi 3B or newer** – good for everyday use with little power; follow the
  [Raspberry Pi guide](raspberry-pi.md), not the generic Linux steps below.
- **A NAS with Docker** (for example Synology) – good for everyday use; follow the Docker path in Step 4.

Record the answer. It decides the installation path in Step 4 and the autostart command in Step 5.

## Step 2 – Ask about printers, network and screen

**Ask the person:**

1. **Which printers?** (make and model, for example a Klipper/Moonraker printer, Bambu Lab, FlashForge Creator 5,
   RepRapFirmware/Duet, OctoPrint or PrusaLink). The person does not need to give addresses or codes – only types.
2. **Same network?** AMPI and the printers must be in the same local network (same subnet). Printer discovery
   uses mDNS and broadcasts, and **mDNS does not cross subnets**. Ask: *Are AMPI's computer and the printers on
   the same subnet?* If not, discovery will find nothing – a printer can still be added by its IP address
   (for example `192.168.1.50`), but ask before proceeding on that basis.
   - **Docker note:** in Docker, discovery needs **host networking**, otherwise the container does not see the
     home network's announcements. Ask the person before changing any Docker network setting, and remember that
     in Docker the camera search also cannot reach the home network – a camera is then entered by its IP address.
3. **Screen?** Ask: *No screen (you open AMPI from phone/PC), or a touchscreen kiosk on this machine?*
   - None: continue as headless server.
   - Touch kiosk: this is the Raspberry Pi path – follow the [Raspberry Pi guide](raspberry-pi.md) including its
     kiosk section, and open AMPI there with `?kiosk=1` as that guide describes. Do not improvise kiosk software
     on other paths.

## Step 3 – Ask about the AI provider

**Ask the person:** Should the assistant use a **local AI server** (an OpenAI-compatible server on your network,
such as llama.cpp, Ollama or LM Studio) or a **cloud account** (which needs an API key)?

- The person answers only which kind – **the agent never asks for keys in the chat.**
- A local model needs a graphics card or a separate AI server; a cloud provider needs only the person's API key.
- The key is entered later by the person themselves under **Settings → AI** in the web UI (Step 6). Several
  providers can be entered; the first one that answers is used.

## Step 4 – Check the prerequisites, then install

Run the checks for the chosen path first. Each check prints a version or a line; if it fails, stop and ask how
to proceed (installing a prerequisite is a decision – see Rule 5).

### 4a. Prerequisites per system

| Path | Check commands | Expected result |
|---|---|---|
| Windows installer | none needed – the installer brings its own Python. Check only that port 8770 is free (Step 4d). | – |
| Linux release archive | `tar xzf AMPI-<version>-linux-x86_64.tar.gz && ./AMPI/install.sh` is the install command itself – no root and no separate Python needed. Check port 8770 is free (Step 4d). | Installation runs without asking for a password. |
| Linux / Raspberry Pi via pipx | `python3 --version` (on the Pi, Bookworm ships Python 3.11), then `sudo apt install -y pipx git ffmpeg` and `pipx ensurepath`, log out and in again, then `pipx --version` | Python 3.11 or newer; `pipx` answers with a version after re-login. |
| Docker | `docker --version` | A Docker version number. The image exists for `amd64` and `arm64` (64-bit systems only). |
| Free disk (all paths) | Linux/macOS: `df -h`; Raspberry Pi: a microSD card of 16 GB or more, or a USB SSD; Windows: the drive's free space in Explorer | Enough free space for the program, the data folder and backups. AMPI itself needs little (about 50 MB of memory with four printers); if space is tight, stop and ask. |

**Ask the person** before installing any missing prerequisite (Rule 5), and name exactly what would be installed.

### 4b. Installation per path

**Windows (installer from the release assets).**

1. Download `AMPI-Setup-<version>.exe` from the project's Releases page. It is a per-user install and needs no
   admin rights; it offers an option to start with Windows.
2. **Ask the person** before running it. If SmartScreen warns (AMPI is not code-signed yet), the person clicks
   **More info → Run anyway** themselves. Optionally verify the file against the release's `SHA256SUMS`
   (`Get-FileHash AMPI-Setup-<version>.exe` in PowerShell).
3. Expected result: AMPI is installed per user and can be opened from the start menu or with `ampi open`.

**Linux (release archive).**

1. Unpack and install without root:

   ```
   tar xzf AMPI-<version>-linux-x86_64.tar.gz && ./AMPI/install.sh
   ```

   The script copies the bundle to `~/.local/opt/ampi`, links `~/.local/bin/ampi`, and registers autostart plus
   menu/desktop shortcuts via `ampi install`.
2. Expected result: the script ends with `AMPI is installed. Open it from the menu or the desktop icon, or run: ampi open`.

**Linux / Raspberry Pi (pipx).**

1. Finish the prerequisite checks in 4a (`pipx ensurepath`, log out, log in again).
2. Install:

   ```
   pipx install git+https://github.com/apohl23-oss/ampi
   ampi --version
   ```

   Expected result: `ampi --version` prints a version. On a Pi 3B the install takes a few minutes. `ffmpeg`
   (installed in 4a) is needed only for the camera of Bambu X1, H2 and P2 printers.

**Docker.**

1. **Ask the person** before starting anything, and revisit Step 2's host-networking question now.
2. With the project's `docker-compose.yml`:

   ```
   docker compose up -d        # builds the image from this folder, data in ./data
   ```

   On a Synology NAS: copy the folder and create a project with `docker-compose.yml` in **Container Manager**.
3. Or run the published image directly:

   ```
   docker run -d --name ampi --restart unless-stopped -p 8770:8770 \
     -e TZ=Europe/Berlin -v ~/ampi-data:/data ghcr.io/apohl23-oss/ampi:latest
   ```

   Expected result: the container `ampi` is running and AMPI answers on port 8770 (check in Step 7).
   The image includes `ffmpeg`.

**macOS** is not one of the paths above, but for completeness: `AMPI-<version>-macos-arm64.dmg`, drag AMPI to
Applications. The app is not notarized, so macOS blocks its first start: on macOS 15 and later, open AMPI once,
close the warning with **Done**, then click **Open Anyway** under **System Settings → Privacy & Security**;
on macOS 13 and 14, right-click → **Open** is enough. **Ask the person** before doing this.

### 4c. Port 8770 must be free

On Linux and the Raspberry Pi, check that nothing else already uses AMPI's port:

```
ss -ltn | grep 8770
```

Expected result: no output before the first start (or `0.0.0.0:8770` after an install with `--host 0.0.0.0`).
If the port is occupied, stop and **ask the person** which program that is – never kill it silently.

## Step 5 – Autostart and first start

1. **Ask the person:** Should AMPI start automatically with the machine, and should it be reachable from other
   devices on the network?
   - Reachable from other devices means listening on the network (`--host 0.0.0.0`) – AMPI then always runs
     with an access token (Step 6). Reachable only on this computer means the default `127.0.0.1`.
2. Autostart, per path:
   - Windows installer / Linux archive / macOS: autostart is part of the install (Windows: option in the
     installer; Linux archive: `install.sh` calls `ampi install`).
   - pipx on Linux or Pi: `ampi install` (add `--host 0.0.0.0` if reachable from the network, `--port 8770`
     to set the port, `--no-shortcuts` on a Pi without a desktop). On the Pi also:

     ```
     sudo loginctl enable-linger $USER
     ```

     so AMPI starts at boot without anyone logging in. Check: `systemctl --user status ampi` should show
     `active (running)`.
   - Home server in a venv (from the [setup guide](setup.md#7-run-it-on-a-home-server)):

     ```
     python3 -m venv /opt/ampi/.venv
     /opt/ampi/.venv/bin/pip install git+https://github.com/apohl23-oss/ampi
     /opt/ampi/.venv/bin/ampi install --port 8770
     sudo loginctl enable-linger $USER
     ```

   - Docker: autostart is the container's restart policy (`--restart unless-stopped` / `restart: unless-stopped`
     in `docker-compose.yml`).
3. First start: open `http://127.0.0.1:8770` on the machine itself (or the start menu entry, or `ampi open`).
   On the Raspberry Pi, open `http://raspberrypi.local:8770` or the Pi's address, e.g. `http://192.168.1.50:8770`
   (`hostname -I` on the Pi shows it).
4. **Windows Firewall:** on first start Windows may ask whether AMPI may use the network. The printer search
   works either way. **Ask the person** before allowing anything (Rule 3): for access from other devices,
   choose **Allow** for private networks, or allow `ampiw.exe` afterwards under **Windows Security → Firewall &
   network protection → Allow an app through firewall**.

## Step 6 – Token, setup wizard, printers, AI

1. **Access token.** As soon as AMPI listens on the network, it creates an access token on its first start and
   `ampi token` shows it (Docker: `docker exec ampi ampi token`). Tell the person to run that command themselves
   and type the token into the browser's sign-in – **never ask them to paste it into the chat** (Rule 4). Under
   **Settings → Server** the person can change it or add a monitoring token that can only watch.
2. **Setup wizard.** On the first start the setup assistant walks through a system check, the printer search and
   the choice of AI. Sit with the person through it; whatever they skip there is done by hand in the next steps.
   **Settings → Setup** opens the assistant again at any time.
3. **Printers (discovery first, reading only).**
   - Run the printer search in the setup assistant or under **Settings → Printers** and read the person the list
     of what was found. Listing stores nothing and sends no control command.
   - **Ask the person** which of the found printers to add. For each one, the person confirms the values and
     presses save themselves.
   - If a printer is not found: check Step 2 (same subnet? mDNS does not cross subnets; Docker host
     networking?). A printer can always be added by its IP address, e.g. `192.168.1.50`, with the port from the
     [setup guide](setup.md#3-add-your-printers) (Klipper/Moonraker port 80 or 7125; Bambu Lab needs IP, serial
     number, model series and the 8-character LAN access code; OctoPrint and PrusaLink usually port 80).
   - The person types access codes, serial numbers and passwords into the web UI themselves. The agent never
     asks for them in chat and never sees them (the assistant's own rule: you type the access code, the AI
     never sees it).
   - After entering a printer, use **Test connection** under that printer: it tries the values as entered,
     before saving, and says in plain words what is wrong. This is a reading test – allowed without extra
     confirmation (Rule 2), but still never a control command.
   - Bambu Lab special case: cloud mode only monitors. To control the printer from AMPI it must run in LAN-only
     mode with developer mode enabled, and **Allow control (developer mode only)** ticked in AMPI. **Ask the
     person** before any change like this on the printer – and never make it yourself (Rule 2).
4. **AI provider.** Guide the person to **Settings → AI** and let them enter their local server or cloud account
   there themselves – including any API key, which the agent never asks for and never sees (Step 3). Add one or
   more providers; the first that answers is used.

## Step 7 – Verification checklist

Work through these with the person and report each result. A check that fails goes to the troubleshooting table
below – do not silently move on.

1. **Without a token, the API refuses.** Where an access token is set (AMPI listening on the network), a request
   to `/api/state` **without** a token must be refused with **401**. (On `127.0.0.1` without a network host there
   may be no token yet – then this check applies only after a token exists under **Settings → Server**.)
2. **With the token, the state answers.** Signed in as the person in the browser (they typed the token
   themselves), `/api/state` answers and the web UI shows the overview. Use the browser, not a pasted token.
3. **Printers are listed.** The overview / **Settings → Printers** shows every printer the person added, with a
   plausible status from its last (reading) poll, and **Test connection** passed for each.
4. **Autostart works.** Restart the service the path uses (`systemctl --user restart ampi` on Linux/Pi; restart
   the container in Docker) and reload the page – AMPI is back without anyone starting it by hand. On the Pi,
   `systemctl --user status ampi` shows `active (running)`.
5. **Update check works.** AMPI asks GitHub several times a day for new versions (every 6 hours, **Settings →
   Updates**) and shows a bar at the top when something is newer. Triggering the check in the settings must
   answer without an error. Updating itself is the person's decision – never install an update unasked.
6. **Data folder is private.** Confirm with the person where their data lives
   (`~/.local/share/ampi` on Linux, `%APPDATA%\AMPI` on Windows, `~/Library/Application Support/AMPI` on macOS,
   `./data` in Docker) and that it stays out of any repository. `config.json` there holds printer addresses,
   serial numbers, access codes, API keys and the web tokens.

## Troubleshooting

| Problem | What to do |
|---|---|
| `ampi: command not found` (pipx path) | Run `pipx ensurepath`, then log out and in again. |
| Other devices cannot reach AMPI | Install/reinstall with `--host 0.0.0.0` (Step 5). `ss -ltn \| grep 8770` must show `0.0.0.0:8770`. Ask before any firewall change (Rule 3). |
| AMPI does not start | Linux/Pi: `systemctl --user status ampi`, then the log – `journalctl --user -u ampi -e` or `~/.local/share/ampi/ampi.log`. |
| AMPI does not start after a reboot (Pi/Linux) | `sudo loginctl enable-linger $USER` (Step 5), then `systemctl --user status ampi` again. |
| Access token forgotten | The person runs `ampi token` on the machine (Docker: `docker exec ampi ampi token`) and types it into the browser themselves. Never ask them to paste it into the chat. |
| No printer found in the search | Same subnet? mDNS does not cross subnets (Step 2). In Docker: host networking (Step 2) – ask first. Otherwise add the printer by its IP address, e.g. `192.168.1.50`, and use **Test connection**. |
| No camera image from a Bambu X1, H2 or P2 | Install `ffmpeg` (it is in the Docker image; Linux: the `ffmpeg` package), then restart AMPI (`systemctl --user restart ampi`). "LAN liveview" must be on at the printer. |
| Printer search finds nothing under Windows | The search works either way at the firewall prompt, but for later access from other devices **ask the person** to choose **Allow** for private networks, or allow `ampiw.exe` under **Windows Security → Firewall & network protection → Allow an app through firewall**. |
| Port 8770 already in use | `ss -ltn \| grep 8770` shows what listens. Stop and ask the person – never kill the other program silently. |
| Setup wizard does not open | Open AMPI at `http://127.0.0.1:8770` and use **Settings → Setup**, or `ampi open`, to start/reopen it. |
| Anything else | Read the log named above, show the relevant lines (without secrets) to the person, and check the [setup guide](setup.md) and, on a Pi, the [Raspberry Pi guide](raspberry-pi.md). |

## When you are done

Summarise for the person: where AMPI runs, how it was installed, which printers were added (names/types only),
which AI provider kind was entered (never keys), and the results of the Step 7 checklist. Point out the data
folder and how to back it up (`ampi backup`), and that the setup assistant can be reopened under
**Settings → Setup**. Do not repeat any token, code or key – you never had them.
