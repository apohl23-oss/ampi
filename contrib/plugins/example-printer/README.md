# Example building block: virtual printer

A printer driver for AMPI that connects to no printer. It shows what a building block looks like and is meant to
be copied as the starting point for a real driver.

## Install it

1. Copy this whole folder (`example-printer`) into AMPI's plugin folder. That folder is `<data folder>/plugins`;
   the path is shown in **Settings → Building blocks**. If `plugins` does not exist yet, create it.
2. In AMPI, open **Settings → Building blocks** and press **Search again**. "Example: virtual printer" appears,
   switched off.
3. Switch it on. AMPI stores that choice and starts the driver in a process of its own the first time a printer
   needs it (see below).
4. Open **Settings → Printers**, press **Add Example: virtual printer**. Set
   "Nozzle temperature" and "Status message" as you like, then save.

The printer card now shows a printer that is online, has a nozzle and a bed, and slowly heats the nozzle to the
temperature you entered. The status message is the greeting from the printer settings.

## What to look at

- `plugin.json` – the manifest: id, kind, key, name, version, API range, entry point and the settings fields the
  printer form shows. The key `example-virtual` is the printer type AMPI stores.
- `ampi_example_printer/driver.py` – the driver: subclass `PrinterDriver`, set `kind`, fill `self.state` in
  `run()` and call `self.publish()` about once per second.
- `ampi_example_printer/__init__.py` – only a docstring; the manifest's `entry` names the module with the class.

When AMPI loads the building block, it adds this folder (the one holding `plugin.json` and the package) to
`sys.path`. The package name `ampi_example_printer` must therefore be unique; give your own building block its own
name.

## Where it runs

`plugin.json` allows both places (`"runtime": ["process", "inprocess"]`, which needs plugin API 1.1). AMPI starts it
in a process of its own; under **Settings → Building blocks** you can choose **inside AMPI** instead. The driver is
the same in both places: AMPI's side of the process receives every state the driver publishes and forwards every
command. On Linux with Landlock the process cannot reach the network unless the manifest asks for the permission
`network` – this example needs none, a driver that talks to a real printer does.

## Turn it off or remove it

Switch it off under **Settings → Building blocks**. Its printers stay in the settings and show why they are
unavailable instead of disappearing. To remove it completely, switch it off, delete the folder and press
**Search again**.

## More

`docs/plugins.md` in the AMPI repository describes the manifest fields, the plugin API and the driver contract.
