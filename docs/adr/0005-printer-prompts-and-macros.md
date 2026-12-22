# ADR 0005: Questions from the printer and macros

- Status: accepted
- Date: 2026-12-22

## Context

RepRapFirmware runs its own command chains: macros in `0:/macros` (started with `M98 P"…"`), system macros such as
`bed.g`, and questions to the user. `M291` opens a message box (`state.messageBox` in the object model: `mode`, `seq`,
`title`, `message`, `choices`, `default`, `min`, `max`, `cancelButton`, `timeout`, `axisControls`). Modes 2 to 7 block
the channel that opened the box until an answer arrives; a macro waiting on one stops there. Facts from the sources:

- Duet Web Control 3.6.4 (`src/components/dialogs/MessageBoxDialog.vue`) answers with `M292 S<seq>` (OK, close),
  `M292 R{<n>} S<seq>` (number or choice index), `M292 R{"<text>"} S<seq>` (text, quotes doubled) and
  `M292 P1 S<seq>` (cancel), each sent without waiting for a reply.
- RepRapFirmware 3.5 (`GCodes7.cpp`, `AcknowledgeMessage`) reads `S` (sequence), `P1` (cancel) and `R` (the value);
  an answer to a box that has gone is ignored. RepRapFirmware 3.4 (`GCodes2.cpp`, case 292) reads only `P1`, so the
  same answer works there, but it closes whichever box is open: AMPI reads the printer again right before it
  answers, which leaves only a short window for a box that comes up meanwhile.
- Modes (`@duet3d/objectmodel` 3.6.6, `MessageBoxMode`): 0 no buttons, 1 close only, 2 OK, 3 OK and cancel,
  4 multiple choice, 5 integer, 6 float, 7 text.

AMPI showed the message of such a box as an alert, but could not answer it: a macro asking "Is the plate clear?"
stayed stuck until somebody walked to the printer or opened Duet Web Control.

## Decision

### A question the printer waits on

`PrinterState.prompt` is `None` or `{"id", "title", "message", "kind", "choices", "default", "min", "max",
"cancel"}`:

| kind | answers |
|---|---|
| `info` | `"ok"` closes it (RepRapFirmware modes 0 and 1: nothing waits on it) |
| `ok` | `"ok"` |
| `ok_cancel` | `"ok"`, `"cancel"` |
| `choice` | the index of one of `choices` (int) |
| `int`, `float` | a number between `min` and `max` (either may be `None`) |
| `text` | a string whose length is between `min` and `max` |

`cancel: true` adds `"cancel"` to any kind. The id is the driver's (RepRapFirmware: `seq`).

- Action `answer_prompt` `{"id", "answer"}`; `PrinterDriver.answer_prompt(prompt_id, answer)` sends it, and
  `check_prompt_answer()` checks it against the prompt shown now (a different id means the question has changed).
- `policy.risk("answer_prompt")` is `MOVE` (an answer lets a macro go on, which may move or heat), `SAFE` for
  `"cancel"`.
- The driver keeps raising its alert for the question, so it is announced as before.

### Macros

- `PrinterState.can_run_macros`; `PrinterDriver.list_macros()` returns `[{"id", "label"}]` (RepRapFirmware: the files
  of `directories.macros`, subfolders as `folder/name`), `PrinterDriver.run_macro(macro_id)` starts one.
- Action `run_macro` `{"macro"}`: only a listed macro, only while the printer is ready (not printing, paused or busy),
  risk `HEAT` (a macro may heat and move). AMPI cannot see inside a macro, so the confirmation says so.
- `GET /api/printers/{pid}/macros` lists them for the device view.

### Both

The AI and MCP clients get no tool for either; both are in `assistant.CRITICAL`.

## Consequences

- Klipper's prompts (`action:prompt_begin` …) and macros can use the same fields later.
- Nothing here is confirmed on real hardware yet; docs/compatibility.md says so until an owner reports it.
