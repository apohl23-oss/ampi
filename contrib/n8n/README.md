# n8n example: print orders that arrive by mail

*Deutsch: [README.de.md](README.de.md)*

▶ **[Video: this example in a real run](https://youtu.be/VFsuDoOS_LI)** – one order mail with five items, four printers,
printed 31 minutes later (1½ min) · [German version](https://youtu.be/il0qHSPaf4o)

An [n8n](https://n8n.io) workflow that turns an order mail into a print, end to end and without the cloud:

1. An order mail comes in, with one item or several ("3 name tags AMPI in purple, 2 ANNA in red, 1 LEA in gold TPU").
2. A **local model** (Ollama) reads every item from it (article, text, colour, material, count) and the order number.
3. n8n asks **AMPI** for its printers and their queue and gives every item a free printer that has its material loaded
   in its colour (the same colour by name). The items of one order spread over several printers.
4. A small **bridge** on the AMPI computer builds the name tag (STL) with all copies of an item on one plate, as many
   as fit, and **slices** it for that printer.
5. n8n puts every file into **AMPI's print queue** with the order number, the slot or head to print with, bed
   levelling and flow calibration. AMPI starts it once the plate is confirmed clear.
6. n8n mails the confirmation: the local model writes the thank-you, the list of items (spool, colour code, printer,
   print time, whether an item waits for its printer) comes from the data. AMPI's **webhook** reports every start and
   end, and n8n mails the customer again ("Druck gestartet", "Position 2 von 4 fertig", "komplett fertig").

The workflow, its prompts and the mails are German (a small German print shop); node names too. Everything else in this
folder is English.

## What is in this folder

| File | What it does |
|---|---|
| `order-by-mail.json` | The n8n workflow (import it in n8n). Credentials are referenced by name only |
| `bridge.py` | HTTP bridge between the n8n container and the AMPI computer: local model, slicing, sliced files, the orders for the status mails, AMPI pass-through |
| `slicer.py` | Slices one STL per printer: Bambu Studio's command line for Bambu printers, OrcaSlicer with Snapmaker Orca's U1 profiles for the Snapmaker U1 |
| `metadata.py` | Fills in what Bambu Studio's command line leaves out of a 3MF (model id, first layer time, plate pictures), so the printer's screen and start checks accept it |
| `nametag.py` | Builds the name tag: a rounded plate with a keyring hole and the text raised on top |
| `mailinbox.py` | A tiny local mail inbox for the demo: receives mail without accounts, stores it as `.eml` and hands order mails to n8n |
| `send_order.py` | Sends a test order to that inbox |
| `bridge.example.json`, `mail.example.json` | Settings for the bridge and the inbox |
| `systemd/` | User services for the bridge and the inbox |

## What you need

- **AMPI** 0.15.3 or newer with its access token (`data/zugangstoken.txt`) and at least one printer that has filament loaded.
- **n8n 2.x**, here in a container (Docker or Podman) on the AMPI computer.
- **Ollama** with a small model that can answer in JSON, tested with `qwen3.5:4b`.
- **Linux with Flatpak** for the slicers: Bambu Studio (`com.bambulab.BambuStudio`) for Bambu printers; OrcaSlicer
  (`com.orcaslicer.OrcaSlicer`) plus Snapmaker Orca (`io.github.Snapmaker.Snapmaker_Orca`, only its profiles are used)
  for the Snapmaker U1. Other printers need an entry in `slicer.py`.
- **Python 3.11+ with Pillow** for the bridge (AMPI's own virtual environment has it) and a bold sans font
  (DejaVu, Noto or Liberation).

## Set it up

1. **Files.** Copy this folder to `~/ampi-n8n/` on the AMPI computer.
2. **Bridge settings.** Copy `bridge.example.json` to `~/.config/ampi-n8n/config.json` (or name the file in
   `AMPI_N8N_CONFIG`). Set a long random `token`. Set `bind_host` to the address the n8n container reaches the host
   on, and `allowed_client_network` to the container network: for Docker's default network
   `docker network inspect bridge -f '{{(index .IPAM.Config 0).Gateway}} {{(index .IPAM.Config 0).Subnet}}'`, for
   Podman `podman network inspect <network>`. The bridge then listens there only and answers that network only.
   `chmod 600` the file.
3. **Printers.** Edit `PRINTERS` and `FILAMENTS` in `slicer.py`: the keys are AMPI's printer ids, the values the names
   of the slicer's system presets for machine, process and filament.
4. **Mail inbox.** Copy `mail.example.json` to `~/.config/ampi-n8n/mail.json`. Add the container gateway to `hosts` so
   n8n can send its replies there. `webhook` is n8n's production webhook URL of the workflow, seen from the host.
5. **Start both.** Copy the two files from `systemd/` to `~/.config/systemd/user/`, adjust the Python paths, then
   `systemctl --user daemon-reload && systemctl --user enable --now ampi-n8n-bridge ampi-n8n-mail`.
   Check: `curl -H "Authorization: Bearer <bridge token>" http://<bind_host>:18870/health`.
6. **n8n credentials.** Create three credentials with exactly these names, so the workflow finds them on import:

   | Name | Type | Value |
   |---|---|---|
   | `AMPI-Brücke (Modell, Slicer)` | Header Auth | name `Authorization`, value `Bearer <bridge token>` |
   | `AMPI Vollzugriff` | Header Auth | name `Authorization`, value `Bearer <AMPI access token>` |
   | `Demo-Postfach (lokal)` | SMTP | host: the container gateway (or `host.docker.internal`), port 2525, no SSL, no user |

7. **Workflow.** In n8n: *Workflows → Import from File* → `order-by-mail.json`. Open the node **Einstellungen** and set
   `bruecke` (the bridge, seen from the container: `http://host.docker.internal:18870` for Docker – start n8n with
   `--add-host=host.docker.internal:host-gateway` – or `http://host.containers.internal:18870` for Podman),
   `drucker_erlaubt` (AMPI printer ids the workflow may use, comma separated), `modell` and `absender`. Publish it.
8. **AMPI webhook.** In AMPI: *Settings → Webhooks* → new webhook, format JSON, selection *print jobs*, URL n8n's
   production URL of the path `ampi-ereignis` (for example `http://127.0.0.1:5678/webhook/ampi-ereignis`).

## Try it

```sh
python3 ~/ampi-n8n/send_order.py 2026-0001 "AMPI" Lila
```

Within a minute the queue entry "Bestellung 2026-0001" appears in AMPI and the confirmation mail lands in
`~/ampi-n8n/mail/`. Confirm in AMPI that the plate is clear: the copy starts, and the mails "Druck gestartet" and
"Druck fertig" follow. n8n's *Executions* show every step.

## Security

- The bridge listens on the container network's gateway only, answers only clients from `allowed_client_network`
  and needs its token for the model, the slicer and the files. `/ampi/…` is passed through unchanged: AMPI checks the
  access token of the n8n credential itself.
- The bridge only runs models listed in `models`.
- The demo inbox takes mail from anyone who can reach it, without a login. Bind it to local and container addresses
  only, never to a public one.
- AMPI's access token can control the printers. Keep it in the n8n credential, not in the workflow.

## Limits

- Name tags only: up to 8 items per mail, up to 14 characters and 6 pieces per item. The copies of an item share a
  plate as long as they fit; the rest goes on further plates, printed one after the other.
- The slicer profiles are Linux Flatpak paths. The Snapmaker U1 is sliced by OrcaSlicer with Snapmaker Orca's flattened
  U1 presets, because Snapmaker Orca's own command line (2.4.0) crashed while loading a process preset. The one
  setting OrcaSlicer does not know, `chamber_cooling_mode` (the U1's air purifier), is fixed to strong cooling.
- The colour is matched by name: a spool whose name holds a colour word ("Feuerrot" ends in "rot", "Matte Red")
  is that colour, any other spool or slot is the colour of the workflow's table nearest to its RGB value. Only the
  same name is accepted, so a red spool never prints a pink order however close the two RGB values are. An order for
  a colour that is not loaded is declined in the confirmation; extend the table in the node *Positionen zuordnen*
  for more colours.
- Bambu printers are sliced for the plate type `BED_TYPE` in `slicer.py`, or the one a printer names in `PRINTERS`
  (`"bed_type": "High Temp Plate"` for a smooth PEI plate), with the bed temperature a plate needs per material
  (`"bed_temps": {"PLA": 65}`). Name the plate that is really in the printer: the X1 Carbon reads it from a small QR
  code and pauses at the start ("the detected build plate does not match the G-code") when the file names another.
  The values in `slicer.py` are those of the test bench: smooth PEI plates with PLA at 65 °C and PETG at 75 °C, and a
  TPU spool rated 205–230 °C. Bambu's start code purges at the top of the spool's range, so a spool rated lower than
  the preset must give its range in `nozzle_ranges`.
- The local model writes only the thank-you of the confirmation. Everything with numbers (items, print times, which
  item waits) is put together by the node *Mail zusammensetzen*: a 4B model asked to say how far the print is
  repeated its instructions to the customer. A reply that greets on its own or talks about printing is replaced by a
  fixed sentence.
- An item waits in AMPI's queue while its printer is busy or its plate is not confirmed clear; the confirmation says
  so, and the start mail follows when it starts.
- The bridge keeps every order in a file under `orders_dir` for the status mails: n8n's static data is a snapshot per
  execution, and two orders arriving together overwrote each other's. The bridge slices one job at a time, and the
  workflow gives AMPI's queue call up to 15 minutes, because AMPI may answer only after its spoken announcement.
- For real use replace the webhook trigger and the demo inbox with n8n's IMAP trigger and the shop's SMTP server.

Tested on 2026-12-30 with AMPI 0.15.3, n8n 2.x in Podman and Ollama `qwen3.5:4b`, with one order of five items
printed on four printers at the same time: a Bambu Lab X1 Carbon and two A1 mini (Bambu Studio 2.9.2) and a Snapmaker
U1 (OrcaSlicer 2.5.5 with Snapmaker Orca 2.4.0 profiles).
