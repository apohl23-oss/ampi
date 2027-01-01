# Printer compatibility

AMPI talks to Klipper printers through the standard Moonraker API to Bambu Lab printers through their LAN MQTT
interface, to the FlashForge Creator 5 through its LAN HTTP interface and to RepRapFirmware printers through the
same HTTP interfaces Duet Web Control uses. Printers that use these interfaces should work – this list shows what is **confirmed**.

| Mark | Meaning |
|---|---|
| ✅ | tested on real hardware |
| 🟡 | implemented, not yet confirmed on this printer |
| ❔ | untested – a [printer report](#report-your-printer) would tell |
| ➖ | not available on this printer |

## Confirmed printers

| Printer | Firmware | Status, temperatures, filament | Camera | Control¹ | Device panel² | Failure alerts³ | G-code check profile |
|---|---|---|---|---|---|---|---|
| Snapmaker U1 (4 heads) | Klipper 2.0.0.205 | ✅ | ✅ | ✅ | ✅ | ✅ settings · 🟡 alerts | ✅ |
| Bambu Lab X1C + AMS | 01.12.01.00 | ✅ incl. chamber | ✅ RTSPS (needs ffmpeg) | ✅ | ✅ jog, home, light · 🟡 extrude, speed | ✅ settings · 🟡 HMS | ✅ |
| Bambu Lab A1 mini + AMS lite | 01.09.00.00 | ✅ | ✅ | ✅ pause, resume, temperatures, fans · 🟡 cancel | ✅ jog, home, extrude, light · 🟡 speed | ✅ settings · 🟡 HMS | ✅ |
| Bambu Lab A1 mini, external spool | 01.08.01.00 | ✅ | ✅ | ✅ | ✅ jog, home, light, speed · 🟡 extrude | ✅ settings · 🟡 HMS | ✅ |
| Bambu Lab P1S, external spool (a tester's two reports) | 01.10.00.00 | ✅ while printing (bed levelling) and after a print of 1050 layers | 🟡 | 🟡 | 🟡 | 🟡 HMS (the report has no detection settings) | 🟡 |
| Bambu Lab P3C (7 tool heads, built-in AMS; a tester's report) | 01.01.00.00 | ✅ after a print: built-in AMS with 7 slots (id 33) and its humidity, chamber, HMS; the nozzle temperature is the mounted head's | ❔ RTSPS expected, no image yet at the tester | 🟡 | 🟡 | 🟡 HMS (0300_3300 part fan seen) | 🟡 |
| Bambu Lab H3C (9 tool heads, built-in AMS; a tester's report) | 01.01.03.44 | ✅ while printing: the mounted head's nozzle temperature, the active head, built-in AMS with 9 slots (id 32) and the humidity of both drying zones, each head's external spool (TPU 75A, 2.85 mm), chamber | ✅ RTSPS (the tester sees the live image) · 🟡 switch between its two cameras (main, bird's-eye) in the large camera view, new, not yet confirmed | 🟡 | 🟡 | 🟡 detection settings shown, no HMS seen | 🟡 |
| Bambu Lab H2C (2 nozzles, two AMS and an AMS HT; a tester's report) | 01.03.00.00 | ✅ at rest: both nozzles, 9 AMS slots, the external spool of each nozzle (left from `vir_slot` 254, right 255; shown, not entered) | ✅ RTSPS | 🟡 | 🟡 | 🟡 detection settings shown, no HMS seen | 🟡 |
| VzBot 330, RepRapFirmware 3.4.6 standalone (Mellow FLY Super8; a tester's report) | 3.4.6 | ✅ at rest: nozzle, bed, 10 fans (the thermostatic hotend fan is shown, not settable) | ➖ none of its own, only via a configured URL · 🟡 a USB webcam, Pi camera module or network camera (RTSP) of your own can be set up, new, not yet confirmed (see below) | 🟡 | 🟡 | ➖ | 🟡 |
| Klipper on a Mellow FLY-C8 with a FLY-SHT36 CAN toolboard (test bench without heaters or motors) | FlyOS-Fast 1.4.1 (Klipper 1.4) | ✅ at rest (1 Jan 2027): 8 temperature sensors without a heater (toolboard, electronics box, host; unconnected inputs read implausible values), the 3 MCUs (main board as USB-CAN bridge, toolboard, host) with version, awake time and transmission counters; `kinematics: none` hides the motion controls | ➖ none connected | 🟡 nothing to control on the bench | 🟡 | ➖ | ➖ |
| FlashForge Creator 5 Pro (4 heads) | 2.0.0 · 2.0.2 | ✅ at rest: 4 heads, bed, chamber, material station, light · ✅ heating up a print (2.0.2) · ✅ a print sent from AMPI: started by itself on the chosen heads and followed (2.0.2, test switch) · files ⁴ | ✅ | 🟡 | 🟡 light ✅ · speed ✅ · Z offset, filament of a head, plate clear ⁵ · ➖ fans | 🟡 error codes | 🟡 |
| Marlin 2.x boards over USB (stage 1, ADR 0007) | 2.1.x shapes | 🟡 status and temperatures after Connect (autoreports on 2.x), SD file list, progress, print end, the file name of a print started at the printer · tested on bench boards (2.1, an old 1.x), not yet confirmed on a printer | ➖ none of its own (a USB/webcam of your own can be set up) | 🟡 pause, resume, cancel, SD start · ➖ upload, heaters off, jog/home (stage 1) | ➖ | 🟡 thermal warning, halt reason in plain words, host actions and prompts, unconfirmed emergency stop | ➖ unchecked: AMPI cannot read an SD file back, so no G-code check runs before a start |

¹ Pause, resume, cancel, temperatures and fans. Bambu Lab printers need LAN only mode with developer mode. Confirmed
on all four printers above in one hardware test (17 Dec 2026), with the device panel² while idle and printing. A
Bambu Lab printer ends a cancelled print as `FAILED` with print error 0300_400C ("The task was canceled", X1C 01.12
and A1 mini 01.08): AMPI counts it as cancelled, not as a fault, and charges the spools with what the file's layers
up to the one it stopped on take (the printer's progress counts the start sequence's time: an X1C reported 60 % on
layer 3 of 33, the layers took 23 %). Moonraker answers pause, resume and cancel only when the printer's macro has run (the U1's resume
heats the head up again first), so AMPI waits up to 5 minutes for them. A Bambu Lab printer runs commands sent
during homing after it. Sending a
sliced 3MF to a Bambu Lab printer with one nozzle and starting it with the chosen AMS slots (FTPS upload, then
`print.project_file` with `ams_mapping`): ✅ confirmed on an A1 mini with AMS lite (firmware 01.09.00.00, 13 Dec 2026)
– 62 KB uploaded in 1.4 s, `project_file` answered with `success`, printed from the chosen slot (`ams_mapping [0]`);
a two-colour print with `ams_mapping [0, 1]` switched between both slots and came out in the right colours. The upload closes the data
channel without a TLS shutdown: the printer never answers one, and an upload waiting for it timed out.
Entering material and colour of an AMS slot or the external spool on a Bambu Lab printer with one nozzle
(`print.ams_filament_setting` with the material's generic profile from Bambu Studio's profiles, then
`extrusion_cali_sel` with `cali_idx -1` for that profile's flow value, as Bambu Studio sends them): ✅ confirmed on an
A1 mini with AMS lite (firmware 01.09.00.00, 15 Dec 2026) – `ams_filament_setting` answered with `success`, and the
printer then reported the slot with the generic profile (`tray_info_idx` GFL99), the type and the colour AMPI sent.
Right after the change the firmware reports the slot with only the fields that changed; AMPI merges trays by id, so
the slot keeps its material and colour meanwhile.
Starting a 3MF that already lies on the printer (main folder or cache, `print.project_file` with
`file:///sdcard/cache/…`): ✅ confirmed on an A1 mini with AMS lite (firmware 01.09.00.00, 15 Dec 2026) – a 3MF
from the cache folder printed to the end (229 layers) from the chosen slot; and on an X1C with AMS (firmware
01.12.01.00, 16 Dec 2026) – a 3MF from the main folder started from AMS slot 4 (`file:///sdcard/…`, answered with
`SUCCESS`). The X1C reports the print's file as `/data/Metadata/plate_1.gcode`, so AMPI finds it by the job name.
An X1C answers an upload with `426 Failure reading network stream` although the file arrived whole (64886 of 64886
bytes on the printer): it misses the TLS shutdown the A1 mini never answers. AMPI counts that answer as success only
when the printer then reports the file at its full size (`SIZE`), as ha-bambulab does.
Taking each filament's grams off the spool in its AMS tray after a print (the grams from the plate in the print's
file, the trays from the printer's report): ✅ confirmed on an A1 mini with AMS lite (firmware 01.09.00.00,
16 Dec 2026) – a two-colour print (`ams_mapping [0, 1]`, 2.97 g and 6.16 g) took exactly that off the spools in
trays 1 and 2 and left the other two alone.
Sending a G-code file to the Snapmaker U1 and starting it with chosen heads (Moonraker upload, then `server.files.start_local_print` over the WebSocket with `MAP_TABLE` pairs and `BED_LEVEL`, as in Snapmaker's `u1-moonraker` and `u1-klipper`): ✅ confirmed on a U1 (firmware 2.0.0.205, 14 Dec 2026) – the printer received `SDCARD_PRINT_FILE_WITH_PARAMETERS` with the map table and `BED_LEVEL=1`, and a four-colour print with PLA and PETG came out with every part in the right colour.
Sending a G-code file to any other Klipper printer (Moonraker upload, then `/printer/print/start`; tools as sliced) and to RepRapFirmware (`rr_upload` with CRC32 standalone, `PUT /machine/file/…` with SBC, then `M32`; also third-party boards such as Mellow FLY with the TeamGloomy port): 🟡 implemented after Moonraker's and Duet Web Control's sources, not yet confirmed on a printer – reports welcome.
² Jog, home and extrude/retract (locked while a print runs, extruding below 170 °C too), light and speed modes.
³ "Settings" means AMPI reads which detections are switched on; "alerts" means a real alert was announced.
⁴ Creator 5 Pro, firmware 2.0.0: the file list (`/gcodeList`) shows only the 10 most recently used files. The
Creator 5 has no other way to list files over the network (no TCP interface, unlike older FlashForge models), so
older files are started on the printer. Sending new files is **switched off by default** since 16 Dec 2026: after
AMPI sent a file, a tester's Creator 5 Pro with firmware 2.0.0 started no print, reported the status `downloading`,
stopped answering on port 8898 and offered the file as a firmware update on its display. With firmware 2.0.2 a
Creator 5 Pro took a file from OrcaSlicer and started it, and AMPI followed the print while it heated up
(26 Dec 2026). AMPI now sends a file the way OrcaSlicer does: one `/uploadGcode` request carries the file, the start,
the chosen head per filament and every print option, and a sliced 3MF goes out as it is (one with several sliced
plates is refused, as the request cannot name a plate). A tester's Creator 5 Pro with firmware 2.0.2 took a file sent
this way, started the print by itself on the heads chosen in the send card, and AMPI followed it (26 Dec 2026). Until
more prints are confirmed (one with several colours first), it still runs only as a supervised test: with firmware
2.0.2 or later, switch on *Test sending files* in the printer's settings. During the
test only a person sends, from the send card; the queue, the AI and MCP clients send nothing. Starting files that are
on the printer is not affected.
⁵ Speed modes are confirmed: a Creator 5 Pro (firmware 2.0.0) took 100 % and 50 % and reported them back. Implemented
after the community documentation, not yet confirmed on a real printer: Z offset (`printerCtl_cmd`), switching off
after a print (`delayClose_cmd`), material and colour of a head (`msConfig_cmd`), preview images (`/gcodeThumb`,
`/getThum`) and the answer to the printer's own question after a print whether the plate is clear (`stateCtrl_cmd`
`setClearPlatform`, sent with *Plate clear*; up to AMPI 0.6.0 that button only told AMPI, and a tester had to confirm
on the display). The printer confirms even commands it ignores, so AMPI reads every change
back from `/detail` and reports when it did not happen. Fans: a Creator 5 Pro (firmware 2.0.0, idle) confirmed
`printerCtl_cmd` with the part fan at 50 % and left the fan off, and print files set it themselves throughout (Flash
Studio: `M106 S255` on every layer), so AMPI shows the fans only. Flash Studio also sets the speed back to 100 % after
every tool change (`M220 S100`), so a speed set during a multi-colour print lasts until the next change. The printer's totals are metres of filament and minutes of printing: the documentation gives no units,
but across a 14-minute print a Creator 5 Pro's counters rose by 14 and by 0.76. Files from Flash Studio keep the
filament number in the G-code (filament 5 is `T4` on four heads) and say in `filament_map` which head prints it;
AMPI checks and sends them with that head – whether the printer follows it for filament numbers above 4 is not
confirmed yet.

## Skipping objects

| Printer family | Status |
|---|---|
| Klipper with `[exclude_object]` | 🟡 implemented (objects, outlines, skipping); not yet confirmed during a real print |
| Snapmaker U1 | ➖ locked: [u1-klipper #22](https://github.com/Snapmaker/u1-klipper/issues/22) – after a skip, the next pause or tool change can move the head to a wrong position (firmware 1.6.0 to 2.1.0). Objects are shown, skipping is unlocked once a fixed firmware is out. |
| Bambu Lab A1 mini (LAN-only mode with developer mode) | ✅ confirmed during a real print (firmware 01.09.00.00, 13 Dec 2026): AMPI read the three objects and their outlines from the print's file on the printer (FTPS), the printer answered `skip_objects` with success, reported the object in `s_obj` and left it out while the others went on. |
| Bambu Lab X1C + AMS (LAN-only mode with developer mode) | ✅ confirmed during a real print (firmware 01.12.01.00, 16 Dec 2026): AMPI read the four objects from the print's file, the printer answered `skip_objects` for two of them with success (without a `reason`), reported both in `s_obj` and printed only the other two. Its `xcam.allow_skip_parts: false` does not block it. |
| Other Bambu Lab printers | 🟡 same code |
| RepRapFirmware, FlashForge | ❔ planned |

Filament of skipped objects is not charged to the spools: while the print runs AMPI notes the layer at which each
object was first reported skipped, and when it ends it takes off what that object would have used on the layers
after it. That layer itself is charged, because the object may have been printed there before the skip. The share
of each object per layer comes from the print's file: on Bambu Lab printers from the plate's G-code AMPI reads at
the start (layers as `M73 L`, the printer's `layer_num`), on Klipper from the file on the printer, read once more
after a print with skipped objects (layers as `SET_PRINT_STATS_INFO CURRENT_LAYER`, else the slicer's layer
comments). ✅ Confirmed on an A1 mini with AMS lite (firmware 01.09.00.00, 17 Dec 2026): one of four cubes skipped
at layer 44 of 50, and 4.5 g were taken off the spool where the file gives 4.54 g for that print. 🟡 On Klipper
implemented, not yet confirmed during a real print. An A1 mini may report the layer count of the print before for a
while after a print starts; AMPI then looks for the print's file again once the printer reports the new count.

## Calibrations, printer questions and macros

The device view offers the routines a printer runs itself, only while it is idle, and asks before it starts one
([ADR 0004](adr/0004-printer-calibrations.md), [ADR 0005](adr/0005-printer-prompts-and-macros.md)). The AI may only
suggest them. AMPI keeps every result with its date, a flow calibration also with the filament of the calibrated head
or slot where AMPI knows it: the device view shows the saved values, and the AI watcher takes them into account.

| Printer family | Status |
|---|---|
| Snapmaker U1 | ✅ flow dynamics (pressure advance) per head with the firmware's `FLOW_CALIBRATE` (head chosen with `T<n> A0`, measured at the purge position, the printer keeps the value); progress from `machine_state_manager`, the result from the firmware's closing message (a run cancelled at the printer or out of range is no success). Implemented after the open firmware (`flow_calibrator.py`); run from AMPI on a U1 for all four heads. |
| RepRapFirmware 3.4–3.7 | 🟡 heater tuning (`M303 T<tool>` with the tool's fans, `M303 H<n>` for bed and chamber; kept with `M500`, which config.g must load with `M501`), bed mesh (`G29 S0`, with a probe and an `M557` grid) and bed levelling (`G32`, only with a `bed.g`). Questions of the printer (`M291` boxes, all eight modes) are shown and answered with `M292` as Duet Web Control does; macros of the macro folder and one subfolder level start with `M98`. Implemented after the firmware sources (3.4/3.5) and Duet Web Control 3.6, not yet confirmed on a printer. |
| Bambu Lab X1 series, A1 mini | ✅ automatic flow dynamics (pressure advance) for one or several AMS slots, or the external spool on its own, on the plate chosen in the dialog; sent with the slot's filament and the generic values of its material for the nozzle (0.4, 0.6 or 0.8 mm), as Bambu Studio sends them. AMPI shows the measured K value per slot and, when asked, keeps it on the printer under a name per slot ("AMPI PLA 1-2") and assigns it to the slot (an X1C binds it by itself as well, an A1 mini needs AMPI's assignment). TPU only on the external spool, TPU 90A and 85A not at all. Confirmed on an X1C (0.6 mm, AMS: PETG and PLA) and two A1 minis (AMS lite: PLA; TPU on the external spool ran, but the printer could not measure it). Printers that report Bambu's newer calibration path are not offered it yet. |
| Other Bambu Lab printers (P1 series, A1, H2 series, P3C) | ➖ not offered yet |
| Other Klipper printers, FlashForge | ➖ not offered |

**Flow calibration at the print start:** like the slicers, the send card (and `flow_cali=1` over the REST API) can ask
the printer to calibrate the flow dynamics when it starts the print. 🟡 Built after the firmware sources and the
slicers, not yet seen on a printer: Snapmaker U1 (`FLOW_CALIBRATE=1` with `start_local_print`; the firmware calibrates
each head the first time it prints), Bambu Lab X1 series and A1 mini (`flow_cali` and `extrude_cali_flag` of the print
start, read by the start G-code; not with a 0.2 mm nozzle), FlashForge Creator 5 (the upload's `flowCalibration`, as
OrcaSlicer sends it).

Each confirmed printer is stored as an anonymised report in [`tests/fixtures/printers`](../tests/fixtures/printers)
and replayed by the test suite, so a change in AMPI cannot silently break it.

## Manual G-code terminal

An extension that starts switched off ([README](../README.md#manual-g-code-terminal),
[ADR 0010](adr/0010-manual-gcode-terminal.md)). Every line is checked against the printer's state before it is sent
and again right before the printer gets it; the rules are the same on every printer family below.

| Printer family | Status |
|---|---|
| Marlin over USB (2.x) | 🟡 built after recordings of a Marlin 2.1 board over USB (31 Dec 2026): busy keep-alives, `M0` with `M108` and its two `ok`s, the `M0` time-out, the emergency parser. The test suite replays them; AMPI's terminal has not yet run on a Marlin printer in use. *Save settings as text* (`M503`) included |
| Marlin over USB (1.x) | 🟡 built after recordings of a stock Creality Ender 3 board with Marlin 1.0.0 (31 Dec 2026): no `Cap:` lines and no busy keep-alive (long commands are silent until their `ok`), any capital `N` taken as a line number (refused with a fix), `M112` answered `ok` without a halt (the page says so), `M999` with `Resend: 1` and two `ok`s, the old-form MINTEMP halt. Replayed by the test suite, not yet run through AMPI's terminal on a printer in use |
| Klipper / Moonraker, Snapmaker U1 included | 🟡 built after the Moonraker and Klipper documentation and checked against a Klipper host with a simulated board (1 Jan 2027): replies from the command's own window, the printer's own chatter kept apart as unattributed, a refusal while the printer is offline and the terminal back without a lock once it reconnects, the printer's macros counted as unknown commands, `SAVE_CONFIG` and `FIRMWARE_RESTART` never while printing or paused: when idle after a confirmation that says they restart Klipper, in the halted state `FIRMWARE_RESTART` with a caution as the way back. Recovery from `gcode_store` after a connection drops during a command is covered by the test suite only. Not yet confirmed on a printer |
| RepRapFirmware | ➖ postponed: designed, but built only once a board with RepRapFirmware is on the bench |
| Bambu Lab, FlashForge, OctoPrint, PrusaLink | ➖ no terminal: Bambu Lab and FlashForge give no reply per command over the network; OctoPrint and PrusaLink are out of scope for this version |
| Demo printers (`ampi serve --demo`) | ✅ the Klipper demo printers and the Marlin demo printer, with the same rules as real printers and simulated replies |

## Finding printers, cameras of your own and the assistant helps

New in 0.13, 🟡 implemented and **new, not yet confirmed** on real hardware or cameras unless a row below says
otherwise – reports welcome. Details for the cameras: [setup guide](setup.md#a-usb-camera-on-the-computer-ampi-runs-on)
and [network camera](setup.md#a-network-camera-rtsp--onvif) (German: [einrichtung.md](einrichtung.md)).

| What | How it works | Status / limits |
|---|---|---|
| Finding more printers in the network | Besides Bambu Lab's announcement and a scan of the own /24 network for Moonraker (ports 80 and 7125, only a Moonraker-looking answer counts), the search asks by mDNS (Moonraker with `[zeroconf]`, also beyond the /24; OctoPrint and PrusaLink; `_http._tcp`, which a Duet answers with `rr_connect`; Creality's own service type) and by broadcast to FlashForge (modern models answer with name, model, serial number and HTTP port), Elegoo's SDCP printers and Snapmaker 2.0/J1/Artisan. Nothing found is stored; a printer is added only when you ask for it, and the address shown is always the one the answer came from | 🟡 new, implemented after the public protocol descriptions, not yet confirmed. In Docker the search cannot reach the home network (network cameras: enter the IP address, see the setup guide) |
| Printers AMPI cannot drive yet are still shown | Creality (outside Klipper/Moonraker), Elegoo and Snapmaker 2 printers and FlashForge models AMPI's driver does not know are listed as *not supported yet*, so you see the printer was found. (OctoPrint and PrusaLink have drivers since this release – next rows.) A Bambu Lab printer of an unknown model is not one of them: it is offered for setup, and you choose its model series there | 🟡 new; AMPI does not connect to them, and the assistant can only offer a GitHub draft for them (below) |
| OctoPrint (2.0 tested line; 1.x shapes tolerated, not promised) | Over OctoPrint's documented HTTP API with an Application-Key pairing or a pasted per-user API key (stored masked, never shown again): status, temperatures (read-only), progress, times; pause/resume/cancel with explicit action; upload `.gcode` (not selected, not started) then start via the file command; camera from the webcam settings (provider `compat.*` first), key header only to the same host, never in a URL; a read-only key can watch, a refused control request says so. Polling 2 s while printing, 5 s otherwise; heaters/fan not settable. A cancelled print is recorded as cancelled; OctoPrint's API has no cancelled state, so a cancel made in OctoPrint's own page whose short *Cancelling* phase falls between two polls still looks like a finished print | 🟡 new, not yet confirmed on real hardware (progress scale percent, provider camera shape and upload 201 measured once against a throwaway OctoPrint 2.0.3 + virtual printer) |
| PrusaLink (Prusa) | Over PrusaLink's modern `/api/v1/*` API with HTTP Digest (user name, usually `maker`, and the password shown on the printer, stored masked): status, temperatures (read-only), progress, times; pause/resume/cancel by job id; upload by raw PUT only where the firmware advertises `upload-by-put` (otherwise no upload), then start; snapshot-only camera, no stream. Polling 2 s while printing, 5 s otherwise; heaters/fan not settable; one nozzle reported on multi-tool printers (XL) | 🟡 new, not yet confirmed |
| USB webcam on the computer AMPI runs on (`usb:<name>`) | *Settings → Printers → Use a USB camera* lists the webcams, *Preview* shows one image, *Use* fills in the address; the live view, the print check and the event pictures then use it, started only while an image is needed. Needs `ffmpeg`; most webcams send MJPEG themselves. On Linux the AMPI user needs the `video` group, on macOS the camera permission for the program that runs AMPI | 🟡 new, not yet confirmed |
| Raspberry Pi camera module (`rpicam:0`) | Listed with the USB cameras and used the same way; needs `rpicam-apps` (`rpicam-vid`) on the Pi | 🟡 new, not yet confirmed |
| Network camera over RTSP/RTSPS, found with ONVIF | For every printer type: *Find a network camera* asks the home network by ONVIF WS-Discovery (Profile S), *Show streams* reads the camera's streams with the sign-in from *Sign-in for a network camera* and marks the light second stream as recommended, `ffmpeg` captures the stream (over TCP first). AMPI only reads from the camera, never changes its settings, follows no address the camera names on another device, and stores the password masked, apart from the address; a camera address you know works as well. Needs `ffmpeg` | 🟡 new, not yet confirmed; many cameras answer ONVIF only once it is switched on in their own web page |
| Camera advisor and image check (new in 0.14) | A printer without a camera shows an *Add a camera* card with placement advice (position and angle, light, focus, resolution, cable routing) and links that search Printables, MakerWorld and Thingiverse for a mount; AMPI contacts none of them, only the search term leaves the device when you click. *Check camera image* sends one snapshot to the image model you configured, which judges bed, nozzle, sharpness, light and glare, and background; a passing image becomes the printer's reference image (the previous one stays as a `.previous` file). Details: [setup guide](setup.md#placing-the-camera-well) | 🟡 new, not yet confirmed; needs a vision-capable model |
| USB serial ports listed, a board's firmware checked on request | The printer step of the setup assistant (*Settings → Setup assistant*) lists, below the printers found in the network, the USB serial devices plugged into the computer AMPI runs on (printer boards and adapters, by chip hint) and the cameras there, without serial numbers (a macOS port name that carries one is shown shortened). Listing never opens a port – opening one would restart many boards (DTR) and could end a print from an SD card. Only *Check*, pressed deliberately, opens one port and asks the board for its firmware with M115 (usual Marlin speeds; a login console is recognised and left alone) and shows name, version and machine type. Needs `pyserial`, a dependency of AMPI's Python package, installers and Docker image | 🟡 new, not yet confirmed; the chip is only a hint – what runs behind a port only the check tells |
| The assistant finds, sets up and checks printers | `find_printers` searches the home network (a few seconds) and lists the results numbered by ref – type, name, address, model, whether AMPI supports it and whether it is set up already, serial numbers hidden – plus the USB serial devices and cameras on AMPI's computer. `propose_printer_setup` shows a setup card for one supported, not yet set-up printer: you type the access code or password into the card and connect there; the AI never sees it and is not offered it for printers that are already set up or not supported. `read_printer_report` reads a printer's anonymised compatibility report to explain what looks wrong (read only). `propose_setting_fix` proposes changing one of AMPI's own settings for a printer (name, camera address, model series, port, entered print hours – never the printer's address, serial number, access code or password), after a backup, undoable for ten minutes. As before, the assistant switches a light at once and proposes homing for your confirmation | 🟡 new, not yet confirmed |
| The assistant drafts a GitHub issue | When AMPI itself lacks something (an unknown model, data it does not understand, a device it cannot drive yet) or behaves wrongly, `draft_issue` writes a draft in English, as the project's issues are. The assistant is told to leave out addresses, serial numbers and codes, and the saved values of your printers are removed from it – still read the draft before you send it. The chat shows it with buttons to copy it, to download the anonymised report and to open GitHub; AMPI sends nothing – you send it yourself | 🟡 new, not yet confirmed |

## Touch kiosk

New in 0.14 – reports welcome.

| What | How it works | Status / limits |
|---|---|---|
| A small touch screen beside the printer | Chromium full-screen under cage (no desktop, no X server), AMPI opened with `?kiosk=1`: AMPI's own on-screen keyboard and a layout that fits the common 5-inch 800×480 screen. Signing in from another device: the kiosk shows a short code that a signed-in phone or a device with full access approves ([ADR 0008](adr/0008-signing-in-a-screen.md)); the access token is never typed on the kiosk. Step by step: [Raspberry Pi guide](raspberry-pi.md#kiosk-without-a-desktop) | 🟡 new; cage needs seatd, and classic Wayland keyboards such as wvkbd cannot run under cage (AMPI's keyboard replaces them) |

## Phone and notifications (Web Push)

AMPI sends its events to devices as Web Push notifications, with its own VAPID keys and no account, relay or app
store ([ADR 0006](adr/0006-web-push.md)). Push needs AMPI at an HTTPS address, see the
[setup guide](setup.md#6-use-it-from-your-phone-with-tailscale).

| Device | Status |
|---|---|
| iPhone, AMPI added to the home screen | ✅ confirmed (23 Dec 2026): pairing with the QR code and notifications |
| PC, Google Chrome on Windows | ✅ confirmed (23 Dec 2026): notifications |
| Android, other desktop browsers (Edge, Firefox, Safari) | 🟡 implemented after the Web Push standards (RFC 8030, 8291, 8292), not yet confirmed – reports welcome |

## Print hours and filament in total

The device panel shows how long a printer has printed in all. Where the printer keeps such a counter, AMPI shows
the printer's own numbers; where it does not, the hours can be entered once in the printer's settings (*Print hours
so far*), and AMPI adds every print it records. A printer's own counter always wins over entered hours. The maintenance plan keeps counting on its own from the day the
printer was added.

| Printer | Source | Status |
|---|---|---|
| Klipper / Moonraker (Snapmaker U1, Voron, …) | Moonraker's job history (`/server/history/totals`): print time and filament of every job since the history began, read when AMPI connects and after each print | ✅ Snapmaker U1 (its totals shown in AMPI); other Klipper printers 🟡 |
| FlashForge Creator 5 / 5 Pro | the printer's own counters (`cumulativePrintTime`, `cumulativeFilament`) | ✅ |
| Bambu Lab, newer firmware | the usage time the printer shows under Device and serial number (`print.printer.print_time`, hours) | ✅ X1C 01.12.01.00 (the same 1525 h as on its screen), A1 mini 01.09.00.00 |
| Bambu Lab, older firmware | no counter in the report (A1 mini 01.08.01.00): hours entered + hours AMPI recorded | 🟡 implemented |
| RepRapFirmware / Duet | no lifetime counter in the object model: hours entered + hours AMPI recorded | 🟡 implemented |

## More readings and watchers

| What | Printers | Source | Status |
|---|---|---|---|
| Bed flatness | Klipper / Moonraker | the loaded bed mesh (`bed_mesh.probed_matrix`): the height difference between its highest and lowest point | 🟡 implemented |
| Live flow (mm³/s) | Klipper / Moonraker | the extruder's speed (`motion_report.live_extruder_velocity`) times the filament's cross section | 🟡 implemented |
| The printer's computer | Klipper / Moonraker | CPU temperature and free memory, which Moonraker sends every second (`notify_proc_stat_update`) | 🟡 implemented; the U1 reports both (read on real hardware) |
| Hotend fans and their watch | Klipper with a tachometer (Snapmaker U1) | `heater_fan` with `rpm`: a fan that is switched on but stands still for 20 s is reported (rule *Watch hotend fans*; it only counts once AMPI has seen it turning, so a tachometer that is not connected raises no alarm) | 🟡 implemented; the U1's fans have a tachometer (0 rpm at rest, read on real hardware) |
| Hotend fan too slow | Bambu Lab | the printer pauses by itself (stage 27); AMPI names the reason in the pause message | 🟡 |
| Humidity in the AMS | Bambu Lab AMS, AMS 2 Pro, AMS HT | `humidity_raw` in percent (the 1–5 level is left out: sources disagree on which end is dry); the AMS lite has no sensor | 🟡 implemented; the X1C's AMS reports it (read on real hardware) |
| The spool's nozzle range in the G-code check | Bambu Lab, Snapmaker U1 | the AMS tray (`nozzle_temp_min/max`), the RFID tag of a Snapmaker spool (`filament_detect`) | 🟡 implemented; the trays of X1C and A1 mini report it (read on real hardware), Snapmaker spools not tested |
| Filament feed errors in words | Snapmaker U1 | `filament_feed` (`channel_error` of a channel in a failed state) | 🟡 implemented |
| Power loss | Snapmaker U1 | `power_loss_check` (`power_loss_flag`) or Klipper's shutdown message | 🟡 implemented |
| Air purifier | Snapmaker U1 | `purifier` (running time of its filter fan, only while one is attached) | 🟡 implemented |
| Maintenance counters (`care`) | Bambu Lab | undocumented, the values are no plain counter | ➖ left out |

## Moving to another computer

A backup made with `ampi backup` restores on any other system, with `ampi restore` or *Settings → Backup → Restore
from a file …*: the printers with their access codes, the spools, the print history and events, the queue, camera
images, the light show music, building blocks and the ChatGPT sign-in. Step by step: [README](../README.md#backup-and-restore).

| What | Status |
|---|---|
| One backup carried once around Linux PC → Windows 11 → macOS → Debian 13 → Raspberry Pi 5 → Windows 11 → Linux PC: 4 printers, 17 spools, 21 prints, 339 events, 26 camera images and the light show music | ✅ confirmed (29 Dec 2026): every computer restored it with its own AMPI (Windows installer, pip and pipx; Python 3.11 to 3.14; x86-64 and ARM), added something and made the next backup – a queued file on Windows, four queued files with names only Linux and macOS allow on macOS, a spool on the Raspberry Pi. At the end every file was the same byte for byte, the database passed its check, the settings with their access codes were unchanged and everything added on the way was there |
| A queued file whose name Windows does not allow (`<>:"\|?*`, a name ending in a dot) | ✅ confirmed (29 Dec 2026): the queue keeps the file under a name every system can hold; the name you see and the printer gets stays the original one |
| A backup from the web UI (without access codes) | ✅ confirmed (29 Dec 2026, Windows installer): restoring it keeps the access codes set on the new computer; on a fresh install enter them again |
| Settings that name a file on the old computer (the SSH key of speech output and input) | 🟡 come along as they are: copy the key to the new computer or choose another one in the voice settings; AMPI names the missing file |
| A USB camera, a Marlin printer on a serial port | 🟡 check the device and the port after the move: their names differ between systems (`COM3`, `/dev/ttyACM0`) |

## Expected to work – reports welcome

| Printer family | Why it should work | Known limits |
|---|---|---|
| Bambu Lab P1P, A1, P2S | same MQTT protocol as X1C, A1 mini and P1S; G-code profiles included | ❔ |
| Bambu Lab H2S, H2D, H2C | 🟡 newer report format (temperatures packed with their targets in `device.*.info`) implemented after Bambu Studio and ha-bambulab; H2D/H2C show both nozzles and set them separately (`set_nozzle_temp`), and each nozzle's external spool from `vir_slot` (254 left, 255 right) | ❔ active chamber heating is shown but not set; the H2C hotend rack is not shown |
| Bambu Lab H3C, P3C (tool changers) | 🟡 as the H2 series; the loaded tray comes from `device.extruder.info[].snow`, the mounted head and its nozzle temperature from `device.nozzle.info` and `device.extruder.info`, each head's own external spool from `vir_slot` (shown, not entered), the humidity per drying zone of the built-in AMS from `zone_info` | ❔ sending prints is not built yet (ams_mapping also needs the head); both are listed above (P3C 01.01.00.00, H3C 01.01.03.44) |
| Voron, RatRig and other self-built Klipper printers | standard Moonraker; heads, fans, lights and sensors are detected from the Klipper objects | ❔ G-code check uses the travel limits as build volume |
| Klipper with Happy Hare v4 or the AFC add-on (BoxTurtle, NightOwl, HTLF …) | 🟡 implemented after the projects' sources and documentation (Happy Hare `extras/mmu/mmu_gate_maps.py`, AFC `extras/AFC_lane.py`, `AFC.py`), not confirmed on a real MMU: every gate (`mmu`: `gate_status`, `gate_material`, `gate_color`, `gate_vendor`) or lane (`AFC_lane …`: `material`, `color`, `multi_color_hexes`, `spool_vendor`) is a filament slot, the filament library assigns spools to it like to AMS trays, and after a print each tool's grams go to the spool in the gate or lane that `ttg_map` (Happy Hare) or the lane's `map` (AFC) names for it; the G-code check compares each tool with that slot; material and colour of a gate or lane can be entered from AMPI (Happy Hare `MMU_GATE_MAP`, keeping the gate's temperature; AFC `SET_MATERIAL` and `SET_COLOR`) from AMPI's material list and any colour, and are read back from the status | ❔ entering material and colour is not offered while Happy Hare is disabled or in Spoolman `pull` mode, and Spoolman puts its spool's values back at the next sync; Happy Hare v3 is not covered; gates not mapped to a tool in `ttg_map` get no filament charged |
| Sovol SV08, Elegoo Neptune 4 series, Qidi Q1 Pro / Plus4 | Klipper with Moonraker from the factory | ❔ |
| Creality K1 / K1 Max / K2 | Klipper; Moonraker usually needs root or a helper script | ❔ |
| RepRapFirmware 3.4–3.7 (3.4.6 seen, see above): Duet 2 / Duet 3 standalone, Duet 3 with SBC (e.g. E3D ToolChanger, Railcore, Jubilee) | 🟡 implemented after the object model documentation; G-codes as Duet Web Control sends them | ❔ camera only via a configured URL; extrudes only with the active tool, never changes tools |
| FlashForge Creator 5 (without Pro, 4 heads) | 🟡 same LAN interface (port 8898, LAN-only mode) as the confirmed 5 Pro, implemented after the community documentation of firmware 1.9.2–1.9.8 | ❔ no jog, homing or extruding over this interface; heads change only through the print file; fans run by the printer; no door sensors; no download for the G-code check; file list see ⁴, new controls see ⁵ |

## Report your printer

1. In AMPI open **Control**, choose the printer and click **Download report** in the *Compatibility report* card –
   or run `ampi diagnose` (all configured printers) or `ampi diagnose --host 192.168.1.50` (a Klipper printer that
   is not set up in AMPI).
2. Look into the file. Addresses, serial numbers, access codes, account ids, file names and user paths are removed;
   what stays are the printer's objects, temperatures, fans, filament and firmware versions.
3. Open a [printer report](https://github.com/apohl23-oss/ampi/issues/new?template=printer-report.yml),
   tick what works and attach the file.

Reading a report never changes anything on the printer.
