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
- **Bambu Lab** (MQTT, command names as Bambu Studio's `DeviceManager.cpp` sends them): `extrusion_cali` runs the
  automatic flow dynamics (K) calibration on the X1 series and the A1 series (`fun` bit 7); `flowrate_cali` the
  automatic flow ratio calibration on the X1 series (`fun` bit 6). The P1 series has no automatic routine. A result
  is read with `extrusion_cali_get_result` / `flowrate_get_result`, kept with `extrusion_cali_set` and assigned to
  an AMS slot with `extrusion_cali_sel`. Both run as a system print and use the build plate.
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
  "value", "text", "applyable", "applied"}`. `value` is short text for people ("K 0.032"). `applyable` = `apply_calibration` would
  keep it; `applied` = the printer keeps it already.

A fourth field is set by the hub, not by the driver (added 23 Dec 2026):

- `calibration_saved: list[dict]`: the newest successful result of each routine and target, newest first, as
  `calibration_result` plus `filament`. A driver holds its result only until AMPI restarts, so the hub's
  `CalibrationLog` (`ampi/calibrations.py`) writes every result into the table `calibrations` of `ampi.db` once,
  keyed by printer and `at`, and rewrites it when `applied` or the outcome changes. `filament` is noted when the
  result first arrives, for flow calibrations only: the filament fed into the calibrated head, else the slot with the
  head's number (Snapmaker U1), on a single nozzle the loaded or only filament (`{"slot", "label", "material",
  "color", "vendor", "spool"}`, `None` when not known). A failed run never replaces a saved value.

Status Bambu Lab (22 Dec 2026): stage 1 ships without it. Bambu Studio fills `extrusion_cali` and `flowrate_cali`
from the slicer's filament preset (`setting_id`, temperatures, `max_volumetric_speed`, `flow_rate`, nozzle type),
which AMPI does not have, and a result row must be matched to the run by `ams_id`/`slot_id` (`DevCalib.cpp`). The
Bambu part follows after a rebuild that takes these values from the printer's own AMS report and a test on a printer.

### Driver contract

- `PrinterDriver.calibrate(kind, target)`: starts a routine of `state.calibrations` and returns once the printer took
  it, or, where the printer answers only at the end (the U1 through Moonraker), once AMPI has sent it; it must not
  wait for the end (routines run for minutes). A refusal that comes later arrives as a failed `calibration_result`.
  The driver reports progress and outcome through the two state fields and keeps what `apply_calibration` needs
  itself.
- `PrinterDriver.apply_calibration()`: keeps the last result on the printer (Bambu: save and assign to the slot;
  RepRapFirmware: `M500`). Raises `PrinterError` when there is nothing to keep.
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

## Consequences

- Every printer type adds calibrations without touching the hub again; the demo printer offers all kinds so the card
  can be tried without hardware.
- Results that a firmware keeps itself (U1) need no second step; results that need one are never kept without it.
- Nothing here is confirmed on real hardware yet: every driver marks its routines as implemented after the sources,
  and docs/compatibility.md says so until a user reports them.
