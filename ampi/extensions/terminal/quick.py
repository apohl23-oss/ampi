"""Per-family quick-button catalogue for the manual terminal (pure data).

The server ships this catalogue in the terminal descriptor; the web page only
renders it. ``klass`` is the safety effect class the classifier
returns for the command (the final ADR wins over the gloss words in the UI
spec), so a button's badge can never promise a class the classifier would
not assign. Label keys are plain string constants; their texts enter the
catalogues in step 13/15 (F1), not here.

Ships the SPEC-ui section 4.2 lists as listed (owner decision Q9). ``M99``,
``M20``, ``G4`` and ``M116`` are deliberately absent as buttons: per the
final ADR and Q1 they are never a warn-level quick button while
printing/paused (the classifier refuses them there in every family, RRF
bare ``M20`` included). Stop/restart commands are not quick buttons either.
"""

from dataclasses import dataclass

from .safety import family_of

GROUP_STATUS = "terminal.quick.group.status"
GROUP_SETTINGS = "terminal.quick.group.settings"
GROUP_LEVELLING = "terminal.quick.group.levelling_probe"
GROUP_FANS = "terminal.quick.group.fans_feed_flow"


@dataclass(frozen=True)
class QuickButton:
    """One quick button: a label key, the command (or fill prefix) and its class."""

    label_key: str
    command: str
    klass: str
    needs_param: bool = False

    def to_dict(self):
        """Descriptor shape from SPEC-ui section 4.1 (``class`` is the safety class)."""
        return {"labelKey": self.label_key, "command": self.command,
                "class": self.klass, "needs_param": self.needs_param}


@dataclass(frozen=True)
class QuickGroup:
    """A labelled group of quick buttons, rendered as one fieldset."""

    label_key: str
    buttons: tuple[QuickButton, ...]

    def to_dict(self):
        return {"labelKey": self.label_key,
                "buttons": [button.to_dict() for button in self.buttons]}


def _b(label_key, command, klass, needs_param=False):
    return QuickButton(label_key, command, klass, needs_param)


# Family keys are the classifier families ("marlin", "klipper", "reprap").
# needs_param follows the paragraph mark in SPEC-ui section 4.2: such a button
# only fills the input, it never sends a half-typed command.
QUICK_BUTTONS = {
    "marlin": (
        QuickGroup(GROUP_STATUS, (
            _b("terminal.quick.firmware_info", "M115", "read"),
            _b("terminal.quick.positions", "M114", "read"),
            _b("terminal.quick.temperatures", "M105", "read"),
            _b("terminal.quick.endstops", "M119", "read"),
            _b("terminal.quick.file_progress", "M27", "read"),
            _b("terminal.quick.print_time", "M31", "read"),
            _b("terminal.quick.soft_endstops", "M211", "read"),
        )),
        QuickGroup(GROUP_SETTINGS, (
            _b("terminal.quick.stored_settings", "M503", "read"),
            _b("terminal.quick.store_settings", "M500", "persistent_write"),
            _b("terminal.quick.load_stored_settings", "M501", "persistent_write"),
            _b("terminal.quick.reset_to_defaults", "M502", "persistent_write"),
            _b("terminal.quick.probe_offset", "M851 Z", "ram_write", True),
            _b("terminal.quick.mesh_on_off", "M420 S", "ram_write", True),
        )),
        QuickGroup(GROUP_LEVELLING, (
            _b("terminal.quick.home", "G28", "motion", True),
            _b("terminal.quick.level_bed", "G29", "probe_level"),
            _b("terminal.quick.mesh_reporting", "M420", "read"),
            _b("terminal.quick.probe_test", "M48", "probe_level"),
            _b("terminal.quick.probe_one_point", "G30", "probe_level"),
            _b("terminal.quick.probe_up", "M401", "motion"),
            _b("terminal.quick.probe_down", "M402", "motion"),
            _b("terminal.quick.servo_probe", "M280 P0 S", "motion", True),
        )),
        QuickGroup(GROUP_FANS, (
            _b("terminal.quick.fan_on", "M106 S255", "live_tune", True),
            _b("terminal.quick.fan_off", "M107", "live_tune"),
            _b("terminal.quick.feed_rate", "M220 S", "live_tune", True),
            _b("terminal.quick.flow", "M221 S", "live_tune", True),
            _b("terminal.quick.message", "M117", "live_tune", True),
        )),
    ),
    "klipper": (
        QuickGroup(GROUP_STATUS, (
            _b("terminal.quick.firmware_info", "M115", "read"),
            _b("terminal.quick.positions", "M114", "read"),
            _b("terminal.quick.endstops", "QUERY_ENDSTOPS", "read"),
            _b("terminal.quick.probe_state", "QUERY_PROBE", "read"),
            _b("terminal.quick.temperatures", "M105", "read"),
        )),
        QuickGroup(GROUP_SETTINGS, (
            _b("terminal.quick.save_config", "SAVE_CONFIG", "persistent_write"),
            _b("terminal.quick.mesh_profile", "BED_MESH_OUTPUT", "read"),
            _b("terminal.quick.probe_accuracy", "PROBE_ACCURACY", "probe_level"),
            _b("terminal.quick.pid_tune", "PID_CALIBRATE", "heat", True),
        )),
        QuickGroup(GROUP_LEVELLING, (
            _b("terminal.quick.home", "G28", "motion", True),
            _b("terminal.quick.level", "G29", "probe_level"),
            _b("terminal.quick.gantry_level", "QUAD_GANTRY_LEVEL", "probe_level"),
        )),
        QuickGroup(GROUP_FANS, (
            _b("terminal.quick.fan_on", "M106 S255", "live_tune", True),
            _b("terminal.quick.fan_off", "M107", "live_tune"),
            _b("terminal.quick.feed_rate", "M220 S", "live_tune", True),
            _b("terminal.quick.flow", "M221 S", "live_tune", True),
        )),
    ),
    "reprap": (
        QuickGroup(GROUP_STATUS, (
            _b("terminal.quick.firmware_info", "M115", "read"),
            _b("terminal.quick.positions", "M114", "read"),
            _b("terminal.quick.diagnostics", "M122", "read"),
            _b("terminal.quick.endstops", "M119", "read"),
            _b("terminal.quick.temperatures", "M105", "read"),
        )),
        QuickGroup(GROUP_SETTINGS, (
            _b("terminal.quick.store_settings", "M500", "persistent_write"),
            _b("terminal.quick.run_config", 'M98 P"config.g"', "unknown", True),
        )),
        QuickGroup(GROUP_LEVELLING, (
            _b("terminal.quick.home", "G28", "motion", True),
            _b("terminal.quick.level", "G29", "probe_level"),
            _b("terminal.quick.probe", "G30", "probe_level", True),
        )),
        QuickGroup(GROUP_FANS, (
            _b("terminal.quick.fan_on", "M106 S255", "live_tune", True),
            _b("terminal.quick.fan_off", "M107", "live_tune"),
            _b("terminal.quick.feed_rate", "M220 S", "live_tune", True),
            _b("terminal.quick.flow", "M221 S", "live_tune", True),
        )),
    ),
}


def quick_buttons_for_family(family):
    """Catalogue groups for a classifier family; empty tuple when unknown."""
    return QUICK_BUTTONS.get((family or "").strip().lower(), ())


def quick_buttons_for_kind(kind):
    """Catalogue groups for a printer kind, via the classifier's sole family map."""
    return quick_buttons_for_family(family_of(kind))
