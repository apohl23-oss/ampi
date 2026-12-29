"""Safety net: the set of module-level logger names in the ampi package stays fixed.

Step 0 of the modularisation (D1/D2).  A moved block that calls
``logging.getLogger(__name__)`` in its new module would log under a new
name and log filters/lookups keyed on the old name would silently miss it.
Every moved part must therefore keep logging under its old name (Hub parts:
``ampi.hub``).

The expected set is hard-coded sorted below.  Regenerate it (and update the
list only in a step that legitimately adds/removes a module-level logger)
by walking the package and collecting the ``name`` of every
``logging.Logger`` instance held in a module's ``__dict__``::

    import importlib, logging, pkgutil, ampi
    names = sorted({
        obj.name
        for info in pkgutil.walk_packages(ampi.__path__, prefix="ampi.")
        for obj in vars(importlib.import_module(info.name)).values()
        if isinstance(obj, logging.Logger)
    })

Note ``ampi.plugin_host``: ``ampi/plugin_process/host.py`` deliberately
creates its logger under that fixed name, not ``__name__``.
"""

import importlib
import logging
import pkgutil

import ampi

# Sorted; regenerate as described in the module docstring.
EXPECTED_LOGGER_NAMES = [
    "ampi.assistant",
    "ampi.backup",
    "ampi.camera",
    "ampi.camera_advisor",
    "ampi.config",
    "ampi.discovery",
    "ampi.hub",
    "ampi.imaging",
    "ampi.lightshow",
    "ampi.llm.chatgpt_plan",
    "ampi.llm.openai_compat",
    "ampi.local_camera",
    "ampi.mcp",
    "ampi.mdns",
    "ampi.onvif",
    "ampi.plugin_host",
    "ampi.plugin_process.containment",
    "ampi.plugin_process.kinds.printer",
    "ampi.plugin_process.process",
    "ampi.plugins",
    "ampi.preheat",
    "ampi.printers",
    "ampi.printers.bambu",
    "ampi.printers.bambu_files",
    "ampi.printers.bambu_hms",
    "ampi.printers.base",
    "ampi.printers.demo",
    "ampi.printers.flashforge",
    "ampi.printers.marlin",
    "ampi.printers.moonraker",
    "ampi.printers.octoprint",
    "ampi.printers.prusalink",
    "ampi.printers.reprap",
    "ampi.printqueue",
    "ampi.setup_api",
    "ampi.setup_jobs",
    "ampi.spool_watch",
    "ampi.spoolman_db",
    "ampi.storage",
    "ampi.sysinfo",
    "ampi.updater",
    "ampi.usb",
    "ampi.vision",
    "ampi.voice",
    "ampi.watch",
    "ampi.web",
    "ampi.webhooks",
    "ampi.webpush",
]


def _current_logger_names():
    """(logger names, import failures) over the whole package.

    An import failure is collected and asserted on by the test (F3): it must
    fail the net, never skip it -- one broken module must not discard the
    check for all the others, and an orphaned broken submodule must not pass.
    """
    names, failures = set(), []
    for info in pkgutil.walk_packages(ampi.__path__, prefix="ampi."):
        try:
            module = importlib.import_module(info.name)
        except Exception as exc:
            failures.append(f"{info.name}: import failed ({type(exc).__name__}: {exc})")
            continue
        for obj in vars(module).values():
            if isinstance(obj, logging.Logger):
                names.add(obj.name)
    return names, failures


def test_logger_names_unchanged():
    current, failures = _current_logger_names()
    assert not failures, "modules that failed to import (F3: never skip):\n" + "\n".join(failures)
    expected = set(EXPECTED_LOGGER_NAMES)
    assert current == expected, (
        "module-level logger names changed (a moved part must log under its "
        f"old name): added={sorted(current - expected)} removed={sorted(expected - current)}; "
        "if this is intended, regenerate the list as in the module docstring"
    )
    assert EXPECTED_LOGGER_NAMES == sorted(EXPECTED_LOGGER_NAMES)
