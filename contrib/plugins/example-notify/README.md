# Example building block: plain text notifications

A notification format for AMPI's webhooks. It sends each event as one line of plain text, such as
`AMPI Workshop X1C: Print finished (100 %)`, to any receiver that takes an HTTP POST. It shows what a building
block in its own process looks like and is meant to be copied as the starting point for your own format.

## Install it

1. Copy this whole folder (`example-notify`) into AMPI's plugin folder. That folder is `<data folder>/plugins`;
   the path is shown in **Settings → Building blocks**. If `plugins` does not exist yet, create it.
2. In AMPI, open **Settings → Building blocks** and press **Search again**. "Example: plain text" appears,
   switched off. Under its name AMPI says where it will run.
3. Switch it on. AMPI starts its process the first time a webhook needs it.
4. Under **Settings → Webhooks** press **Add webhook**, choose the format **Example: plain text**, enter the
   address of your receiver, set "Prefix" and "Add the progress of the print" as you like, save, then press
   **Send test**.

The building block now shows its process id and memory limit under its name.

## What to look at

- `plugin.json` – the manifest. `"runtime": ["process", "inprocess"]` lets it run in its own process (the
  default) or inside AMPI; **Settings → Building blocks** offers that choice. `"api": ">=1.1,<2"` keeps it away
  from an AMPI older than 1.1, which would ignore `runtime` and load it into its own process.
- `ampi_example_notify/text.py` – the format: a function `build(hook, record, state)` that returns the body as
  bytes and the headers. `hook` holds this block's fields and the webhook's secret, never its address.
- `ampi_example_notify/__init__.py` – only a docstring; the manifest's `entry` names the module and function.

In its own process the block's folder is its working folder and is put on `sys.path`; the package name
`ampi_example_notify` must therefore be unique, so give your own block its own name. What it logs appears in
AMPI's log under the logger `ampi.plugin.example.plain-text`. `print()` does not disturb AMPI: in the process the
output goes to the log too.

## Change it

A block in its own process loads its code when the process starts. After a change, switch it off and on again (or
press **Search again**): AMPI stops the old process, and the next notification starts one with the new code. Inside
AMPI a change needs a restart of AMPI.

## Turn it off or remove it

Switch it off under **Settings → Building blocks**; its process ends. Webhooks with its format stay in the
settings, are not sent and say why. To remove it completely, switch it off, delete the folder and press
**Search again**.

## More

`docs/plugins.md` in the AMPI repository describes the manifest fields, the plugin API, the notification format
contract and what a block in its own process may do.
