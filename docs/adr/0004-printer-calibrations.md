# ADR 0004: Calibrations the printer runs itself

- Status: accepted (stage 1)
- Date: 2026-12-22

## Context

Users asked for "flow calibration" from AMPI: on the Snapmaker U1, on Bambu Lab printers and, after a confirmed
RepRapFirmware report, on Duet printers. The firmwares differ a lot in what they run themselves:

- **Snapmaker U1** (open firmware `Snapmaker/u1-klipper`, `klippy/extras/flow_calibrator.py`): `FLOW_CALIBRATE`
  measures pressure advance (K) of the active head with the head's sensor, extruding at the purge position, not on
  the plate. Select the head with `T<n> A0` first. The printer stores the result itself (`flow_calibrator.json`) and
  applies it at every print start. Progress: `machine_state_manager` (`main_state` 4, `action_code` 320–323).
  Moonraker answers the script only when the run has ended, and a cancelled run also ends without an error: only the
  closing response tells the outcome (`Got pressure advance: <k>`, `abort calibration: <reason>`, `flow k is out of
  range, use default value:<k>`). The pressure advance alone does not: every measurement point writes a test value,
  and a cancelled run leaves the last one set. `T<n> A0` is a plain tool change that the firmware does not refuse
  while printing, so AMPI checks that the printer is idle (`print_stats` and `main_state` 0) again right before it
  sends the script.
- **Bambu Lab** (MQTT): `extrusion_cali` runs the automatic flow dynamics (K) calibration on the X1 series (`fun`
  bit 7, and not bit 40) and the A1 mini (no `fun` in its reports; a `fun` with bit 40 is not offered). It runs as a
  system print on the build plate. The P1 series and the other models have no routine AMPI supports. A result is
  read with `extrusion_cali_get_result`, kept with `extrusion_cali_set` and assigned to its slot with
  `extrusion_cali_sel` (the user's choice, 2026-12-24: kept means the next print from the slot uses it).
  `flowrate_cali` (flow ratio, X1 `fun` bit 6) is not built.
- **RepRapFirmware**: no automatic pressure advance or flow calibration. It does run heater tuning (`M303 H<n>
  S<temp>`, `Heat::TuneHeater` / `Heater::StartAutoTune`; the heater's state is `tuning` meanwhile and its result is
  `heat.heaters[n].model`), bed probing (`G29 S0`, saved to `heightmap.csv` at once) and bed levelling (`G32`, the
  user's `bed.g`; residuals in `move.calibration`). Plain `M500` writes the heater model to `config-override.g`
  (`GCodes::WriteConfigOverrideFile`; `P10` is about tool offsets, not heaters) and warns when `config.g` has no
  `M501`. AMPI tunes a tool heater with `M303 T<tool>` (the firmware then uses the tool's heater and its fans, so
  the model includes fan cooling) and bed and chamber with `M303 H<n>`; `StartAutoTune` refuses a target at or above
  the heater's limit and one not more than 20 °C above its temperature now, so AMPI offers neither. The firmware uses
  a new model at once; `M500` only makes it last. A routine is judged by what it changed in the object model (the
  heater model; `move.compensation.meshDeviation` after `G29 S0`; `move.calibration.final` or the mesh deviation
  after `G32`), because standalone mode returns no G-code replies. A `bed.g` that measures nothing leaves no result.
- **FlashForge Creator 5**: levelling at print start (`levelingBeforePrint`); `flowCalibration` has no documented
  effect on this model (an AD5X feature in the community documentation). Not part of stage 1.

Test prints (pressure advance lines, flow ratio patterns) that a person judges are a separate, later stage.

## Decision

One action for every printer, `calibrate`, and one for keeping a result, `apply_calibration`.

### Model

`ampi.model.Calibration` describes one routine a printer offers:

| Field | Meaning |
|---|---|
| `kind` | `flow_dynamics`, `flow_ratio`, `heater_tune`, `bed_mesh`, `bed_level` |
| `label` | text in the active language (`CALIBRATION_LABELS`) |
| `targets` | `[{"id", "label"}]`: heads, slots or heaters to choose from; `[]` = the whole printer |
| `heats`, `moves` | what it does physically (shown before it starts) |
| `clear_plate` | it puts material on the plate or probes it: the user confirms an empty plate |
| `minutes` | rough duration per run, `None` when unknown |
| `needs_apply` | the result is only kept after a second confirmed step |
| `available` | `False`: listed with `note` only (e.g. "the P1 series has no automatic routine") |
| `note` | what to know before starting |

`PrinterState` gets three fields:

- `calibrations: list[Calibration]`: what this printer offers right now (the driver fills it; empty = no card).
- `calibration: dict | None`: the run in progress, `{"kind", "target", "target_label", "label", "since", "text"}`.
- `calibration_result: dict | None`: the last outcome, `{"kind", "target", "target_label", "label", "at", "ok",
  "value", "text", "applyable", "applied"}`. `value` is short text for people ("K 0.032"; for several targets one
  part per target, see `rows`). `applyable` = `apply_calibration` would
  keep it; `applied` = the printer keeps it already.

A fourth field is set by the hub, not by the driver (added 23 Dec 2026):

- `calibration_saved: list[dict]`: the newest successful result of each routine and target, newest first, as
  `calibration_result` plus `filament`. A driver holds its result only until AMPI restarts, so the hub's
  `CalibrationLog` (`ampi/calibrations.py`) writes every result into the table `calibrations` of `ampi.db` once,
  keyed by printer and `at`, and rewrites it when `applied` or the outcome changes. `filament` is noted when the
  result first arrives, for flow calibrations only: the filament fed into the calibrated head, else the slot with the
  head's number (Snapmaker U1), on a single nozzle the loaded or only filament (`{"slot", "label", "material",
  "color", "vendor", "spool"}`, `None` when not known). A failed run never replaces a saved value.

Status Bambu Lab (23 Dec 2026): part 2 starts and keeps the automatic flow dynamics (K) calibration; flow ratio is
not built yet. What it sends and reads:

- Offer (`flow_dynamics`), only online, in LAN mode (`can_control`), `status in CALIBRATION_READY` and no run:
  X1 series only when `print.fun` bit 7 is set and bit 40 is not; the A1 mini by model (its reports have no `fun`;
  a `fun` with bit 40 is not offered). Targets: AMS trays of units 1–4 and the external spool with a known generic
  profile (Bambu Studio's generic system filament profiles, resolved Dec 2026, in the driver as a table per series:
  setting_id, nozzle °C, bed °C per build plate, max volumetric speed), never TPU from an AMS tray (by `tray_type`
  or by the profile GFU99), never `tray_info_idx` GFU03/GFU04, never an AMS HT, never a tray without `tray_type`
  (an empty tray may keep its RFID id). Plate choice (`BUILD_PLATES`, default Textured PEI). Nozzle diameter
  0.4/0.6/0.8 exactly (0.45 is not rounded to 0.4) and flow type known (standard or high flow from
  `device.nozzle.info[0].type`, else, also when that is unreadable, `print.nozzle_type`), else `available=False` with
  a note. A `fun` that cannot be read offers nothing (also on the A1 mini). High-bed and cool-bed materials (Bambu's filament classes)
  must not mix in one run.
- Start: `extrusion_cali` with `nozzle_diameter` (string), `mode` 0, `filaments` (one object per chosen slot, in
  offer order: `tray_id` = AMS × 4 + tray or 255, `ams_id`, `slot_id`, `extruder_id` 0, `bed_temp`, `nozzle_temp`,
  `filament_id` (the tray's own id, else the generic one), `setting_id`, `nozzle_id` "HS00-0.6"/"HH00-0.6",
  `nozzle_diameter`, `max_volumetric_speed` as `"12.000000"`). Refused: unknown/duplicate slot, plate with bed 0 for
  a chosen filament, mixed classes, the external spool together with other slots (an A1 mini answers for it with
  `tray_id` 0, the number of AMS slot 1-1, so its row could not be told apart; the user's choice, 2026-12-24: the
  external spool alone), a run in progress, printer not ready.
- Answer window: the printer answers `extrusion_cali` within up to 15 s. From the moment the command goes out the
  printer is `busy`, the previous result is gone, the hub counts the plate as used (no print from the queue starts on
  it), and the reports of the run may come first; a result that arrives before the answer stays. A refusal brings
  the previous result back; the plate stays used (confirming it again is safe, guessing it clear is not: a lock or an
  emergency stop may have used it meanwhile). No answer at all: the run stays sent until it shows up or 120 s pass
  (the answer may be lost while the printer calibrates). No print starts while `state.calibration` is set, on any
  printer and whatever the status says (`policy`).
- Run: a `gcode_file` containing `auto_filament_cali` in PREPARE/SLICING/RUNNING/PAUSE is shown as `busy` with
  `state.calibration` (text "Calibrating the flow dynamics …" or the printer's stage), no filename, no progress, no
  print events and no job row; it is not a print. Runs started at the screen or in Bambu Studio look the same with
  empty target. The run AMPI sent goes through three phases: sent (shown as "Starting the calibration …") until a
  report shows the system print running, then running, then fetching from its end until the printer answers. After
  an earlier calibration the report keeps that run's file and FINISH, so a FINISH seen before the new run showed up is
  not its end; a run that does not show up within 120 s fails ("AMPI did not see the calibration start on the
  printer."). A report names only what changed: the reports of the run AMPI sent may name PREPARE or RUNNING and
  still carry the file from before the send, so while the run is sent or running an active report with that file
  belongs to the calibration (no print event, no job, no early result request). An active report with another file
  is a print started elsewhere: shown as a print, and the run ends as not started.
  Running ends with any state that is not active – FINISH, FAILED, IDLE, or another file after AMPI missed its end.
  The calibration's tray mapping is no candidate for the next print, neither while it runs nor when the firmware
  repeats it afterwards. The watchdog checks the
  deadlines every 15 s without reports too (offline only the deadlines; a running calibration waits for the
  printer). The printer's answers to
  `extrusion_cali`, `extrusion_cali_set`, `extrusion_cali_get_result`, `extrusion_cali_get`, `extrusion_cali_sel`
  and `extrusion_cali_del` are no reports, also when another client (Bambu Studio) asked for them: their fields
  (`nozzle_diameter`, `filaments`, `tray_id`, `cali_idx` …) never go into the printer's state (Bambu Studio reading
  the 0.4 list would otherwise show a 0.6 nozzle as 0.4). Since every client sees every reply, a reply under the
  sequence id and command AMPI waits for is its answer only when it repeats what was sent wherever it names it
  (`nozzle_diameter`; the filaments' names for a keep; `tray_id`, `ams_id`, `slot_id`, `cali_idx`, `filament_id` for
  an assignment: the printers repeated their requests in the hardware test). A result reply is matched by its
  command alone (its sequence id need not match) and is ignored when it names another nozzle diameter than the
  run's. A reply says no when its `result` is anything but "success"; an empty one counts as taken, as for
  `ams_filament_setting` (start, result, keep, list and assignment alike). After every new login AMPI forgets which
  job ran last (see End).
- End: a report that ends the run without `gcode_file` (an A1 mini empties it in the report that says FINISH) still
  ends it as the calibration when `subtask_name` names the system file and `gcode_file` names no other, unless AMPI
  saw another job run since its last login (a print whose reports never named its file would else end as the
  calibration under the old `subtask_name`; what ran while AMPI was away is unknown, so after a login the names
  decide); this only shows the end, the trays and their mapping follow `gcode_file` alone.
  FINISH → `standby` (never `complete`), a FAILED without error code → `standby` (never `cancelled`), a
  FAILED with one keeps the `error` mapping and its alert, but makes no job row (`JobLog`: an error event without a
  running job and without a file is no job, on every printer). After FINISH of the run
  AMPI started, `extrusion_cali_get_result` (`nozzle_diameter`) is repeated on reports at most every 5 s for at most
  120 s, then the result fails ("The printer sent no result."); FAILED → failed result without a request. The reply
  is a `print` message with `command` `extrusion_cali_get_result`; rows with `k_value` < 0 or > 10 are dropped, a
  row with `tray_id` 254 counts as 255, the last row for a slot wins; with the external spool sent alone and a
  single row back under another number the row is the external spool's (an A1 mini answers for it with `tray_id`
  0) when it names the filament that was sent; otherwise AMPI does not guess; `confidence` 0 is ok else "the printer could
  not measure it", no row "no result for this slot". Result rows per chosen slot, `value` "K 0.032", top-level
  `ok`/`value` via `calibration_rows_value`, `applyable` any row ok. `at` is when the run ended, not when the
  printer answered. A run that fails as a whole gives every row its reason. A row without `nozzle_diameter` takes the
  reply's; a `k_value` that is not a finite number is dropped. A run AMPI did not start fetches no result.
- Keep: `extrusion_cali_set` with the run's `nozzle_diameter` on the message and one object per ok row, built from
  the printer's own row with the types Bambu Studio sends: numbers for `tray_id`, `extruder_id`, `ams_id` and
  `slot_id`; text for `nozzle_id`, `nozzle_diameter`, `filament_id`, `setting_id`, `name`, `k_value` and `n_coef`;
  no `cali_idx` (a new entry; Bambu Studio sends one only to overwrite an entry). The printer's own `tray_id` goes
  back (Bambu Studio does the same; 255 when the row has none); a field the row leaves out comes from the slot the
  row was matched to (`ams_id`, `slot_id`, `nozzle_id`; the external spool always `ams_id` 255); `name` is one per
  slot, "AMPI <tray_type> <slot>" ("AMPI PLA 1-2", "AMPI TPU ext"; the user's choice, 2026-12-24), or the row's own
  name with the slot: an A1 mini overwrites an entry of the same name and filament, so without the slot a later run
  of the same profile in another slot would overwrite this slot's value, and two such slots of one run would share
  one entry; `n_coef` 0 when the row has none. Then the printer's list (`extrusion_cali_get`, `filament_id` "", the run's
  `nozzle_diameter`) and one `extrusion_cali_sel` per kept slot (`tray_id`, `ams_id`, `slot_id`, `cali_idx`,
  `filament_id`, `nozzle_diameter`; the external spool by its `vt_tray` id) with the list entry of the same
  `filament_id` and `name` (and `setting_id` where the entry names one) whose `k_value` is nearest, within 0.0005
  (the printer shortens it: 0.041358… is kept as "0.04135"; on a tie the one with the kept `n_coef`, then the
  newest) and a `cali_idx` of 0 or more (-1 would select the default); an older entry with that name and value
  holds the same value. A list read or an assignment without an answer is asked once more (repeating them changes
  nothing; a keep is never repeated, an X1C would add another entry). One keep at a time, and no start or offer
  while it waits: the printer shows `busy` meanwhile, so no print starts (`policy`). No answer to the set: not kept
  ("did not confirm"), the user may keep it again. No assignment is sent once the printer is offline, runs a job or
  names another job than when the keep began, nor to a slot that holds another filament or material than it was
  measured with by now. Kept but not assigned (no list, no
  entry, an assignment refused or not answered, the connection lost, a job started, another filament in the slot):
  kept all the same, since keeping it again would only add another entry; each such row says "kept, but not assigned
  to this slot yet" (in the dialog, in the history and as `note` in the AI's report), and the error names the slots
  to choose it for in Bambu Studio or on the printer. In the history only the ok rows are applyable and applied. The hub marks the plate as used (`plates[pid] = False`) when it sends a calibration with `clear_plate`.

Hardware test of 2026-12-24 (an X1C with a 0.6 nozzle and an AMS; an A1 mini with an AMS lite; an A1 mini with TPU
on the external spool), by the eight open points of the design:

1. A branded `filament_id` with a generic `setting_id` is measured and kept (X1C `GFA01`/`GFSL99`, A1 mini
   `GFL96`/`GFSL96_00`).
2. Assignment: the X1C assigns each new entry to its tray by itself, 0.7 s after the set, and answers a second
   assignment with success without changing anything. The A1 mini keeps the entry without assigning it (the slot
   still says `cali_idx` -1 and the default K), so AMPI always sends `extrusion_cali_sel`: on the A1 mini it was
   answered at once, and the next report showed the slot with the entry and its K. Keeping a value again under the
   same name and filament overwrites the A1 mini's entry (same `cali_idx`, the new K) instead of adding one.
3. `device.plate.cur_id` stays empty while the X1C runs: the plate comes from the dialog.
4. The system print shows in the reports 1 s (X1C) to 3 s (A1 mini) after `extrusion_cali`.
5. TPU on the A1 mini's external spool runs to the end, but the printer measures nothing (`confidence` 2,
   `k_value` 0.5); AMPI still offers it and shows "the printer could not measure it" (the user's choice). A
   TPU-for-AMS filament in an AMS tray was not tested.
6. The external spool is 254 in the A1 mini's reports and 255 in the X1C's; the A1 mini's result row for it says
   `tray_id` 0. Keeping and assigning an external spool's value is untested (the TPU gave none).
7. Both printers answer `extrusion_cali_set` at once with `result` success when the message has the types above.
   With every value as text and no `nozzle_diameter` on the message the X1C answered nothing and kept nothing.
8. The system file is `/data/auto_filament_cali.gcode` on the X1C and `auto_filament_cali.gcode` on the A1 mini, in
   `gcode_file` and `subtask_name`; the A1 mini empties `gcode_file` in the report that says FINISH.

Also seen: the A1 mini sends `k_value` and `n_coef` as numbers in its result rows, the X1C as text; a run takes
about 3 minutes on the A1 mini for one slot and 13.5 minutes on the X1C for two. During the X1C's run (stage 14,
cleaning the nozzle tip) the printer raised HMS 0C00_0200_0001_0001 and finished normally; AMPI forwards it like any
other printer alert.

### Driver contract

- `PrinterDriver.calibrate(kind, target)`: starts a routine of `state.calibrations` and returns once the printer took
  it, or, where the printer answers only at the end (the U1 through Moonraker), once AMPI has sent it; it must not
  wait for the end (routines run for minutes). A refusal that comes later arrives as a failed `calibration_result`.
  The driver reports progress and outcome through the two state fields and keeps what `apply_calibration` needs
  itself.
- `PrinterDriver.apply_calibration()`: keeps the last result on the printer (Bambu: saves the measured values with
  `extrusion_cali_set` and assigns each to its slot with `extrusion_cali_sel`; RepRapFirmware: `M500`). Raises
  `PrinterError` when there is nothing to keep, and when a kept value could not be assigned (the result is kept).
- Both default to `NotSupported`. A driver lists only what the firmware really offers and what it can check (e.g. the
  U1 only when `FLOW_CALIBRATE` is a known command; Bambu by the `fun` bits; RepRapFirmware heater tuning per
  configured heater, bed probing only with a probe).

### Hub and rules

- `describe()` checks: the printer is online, idle (not printing, paused, busy), runs no calibration and no preheat;
  `kind` and `target` are listed and `available`; `plate_clear: true` is sent when `clear_plate` says so.
- `policy.risk("calibrate")` is `HEAT`: locked, unreachable or stale printers are refused like heating.
- `calibrate` and `apply_calibration` are never confirmed together with other actions by one "yes"
  (`assistant.CRITICAL`). Stage 1 offers them in the device view only: the AI and MCP clients get no tool for them.
- The monitor reports a new `calibration_result` as an event (`calibration_done`, info or warn).

### Web

- `POST /api/printers/{pid}/action` with `{"action": "calibrate", "params": {"kind", "target", "plate_clear"}}` and
  `{"action": "apply_calibration"}`.
- The device view shows a card "Calibrate" with one row per routine: target choice, what it does, the duration, the
  start button (confirmation box that names heating, moving and the plate), the run in progress and the last result
  with "Keep" where `needs_apply`. Below the last result: the saved values with date and filament, and "All
  results", loaded on opening from `GET /api/printers/{pid}/calibrations` (every result, failed ones too, newest
  first; read access is enough).
- The AI watcher's report after a print gets the saved values (routine, target, value, age in days, the filament
  they were measured with, whether the printer keeps them) and suggests a new calibration only for a fault it would
  fix or another filament in the head; the report window lists them.

### Several targets and a build plate (23 Dec 2026)

Some routines calibrate several targets in one run – Bambu Studio's flow dynamics calibration runs for several
AMS slots at once – and some need the build plate the user has put on, because the bed temperature depends on it.
A Bambu printer does not report which plate is lying on it while idle, so the user chooses it.

- `Calibration.multi` allows choosing several targets for one run (`target` as a list or ids joined with `,`); a
  run then reports one result row per target in `state.calibration_result["rows"]`
  (`{"target", "target_label", "ok", "value", "text"}`), with the top-level `ok`/`value`/`target` summarising the
  rows. `applyable`/`applied` stay top-level: keeping keeps every ok row.
- `Calibration.plates` (`[{"id", "label"}]`, from `BUILD_PLATES` in `printers/base.py`) lists the build plates to
  choose from, `plate_default` preselects one. The hub passes `plate=` to `driver.calibrate` only for such a
  routine, so existing drivers are called exactly as before.
- The calibration log writes a result with rows as one record per row (plate and plate label from the result,
  filament of the row's slot); the table is unique per `(printer_id, at, target)`.
- The `calibrate` action's description names the chosen targets and, where relevant, the plate ("… on Textured
  PEI Plate"); keeping a multi-row result is described as keeping that many results.

## Consequences

- Every printer type adds calibrations without touching the hub again; the demo printer offers all kinds so the card
  can be tried without hardware.
- Results that a firmware keeps itself (U1) need no second step; results that need one are never kept without it.
- Nothing here is confirmed on real hardware yet: every driver marks its routines as implemented after the sources,
  and docs/compatibility.md says so until a user reports them.
