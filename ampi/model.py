"""Shared, vendor-independent state model of a printer."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field

from .i18n import N_, tr_marked

# Normalized states every driver maps to.
STATUSES = ("offline", "standby", "busy", "printing", "paused", "complete", "cancelled", "error")
ACTIVE = ("printing", "paused")

# English source labels; translated with status_label().
STATUS_LABEL = {
    "offline": N_("offline"),
    "standby": N_("ready"),
    "busy": N_("busy"),
    "printing": N_("printing"),
    "paused": N_("paused"),
    "complete": N_("finished"),
    "cancelled": N_("cancelled"),
    "error": N_("error"),
    "unknown": N_("unknown"),
}


# Speed modes as printers show them on their touchscreens: level → (English label, percent)
SPEED_MODES = {1: (N_("Silent"), 50), 2: (N_("Standard"), 100), 3: (N_("Sport"), 124), 4: (N_("Ludicrous"), 166)}


def speed_level_for(factor: float | None) -> int | None:
    """The speed mode whose percentage matches a feed-rate factor (1.0 = 100 %), if any."""
    if factor is None:
        return None
    percent = round(factor * 100)
    return next((level for level, (_label, pct) in SPEED_MODES.items() if pct == percent), None)


def status_label(status: str) -> str:
    """Human-readable status in the current language."""
    label = STATUS_LABEL.get(status)
    return tr_marked(label) if label else status


def can_heat(state: PrinterState) -> bool:
    """Whether AMPI may set this printer's heaters at all.

    False only when the printer reports heaters and none of them is settable (OctoPrint, PrusaLink and
    Marlin over USB stage 1 raise NotSupported for set_temperature/set_fan/heaters_off). A printer that
    has not reported any heater yet is left to its driver, which refuses on its own if it must."""
    return not state.heaters or any(h.settable for h in state.heaters)


@dataclass
class Heater:
    id: str           # driver ID, e.g. "extruder1" or "heater_bed"
    label: str        # display name, e.g. "Head 2"
    kind: str         # nozzle | bed | chamber | sensor
    actual: float | None = None
    target: float | None = None   # None = plain sensor without a target
    settable: bool = True
    max_temp: float | None = None  # the printer's own limit, if known (Klipper max_temp, Bambu model data)


@dataclass
class Fan:
    id: str
    label: str
    speed: float | None = None    # 0..1
    settable: bool = True
    rpm: float | None = None      # measured by a tachometer, None without one
    hotend: bool = False          # cools a hotend (Klipper [heater_fan]): the monitor reports one that stops turning


@dataclass
class Filament:
    slot: str
    label: str
    material: str = ""
    color: str = ""               # "#RRGGBB"; with several colours the first
    colors: list[str] = field(default_factory=list)   # all colours of a several-coloured filament (else empty)
    color_type: str = "single"    # single | gradient (changes along the filament) | multi (colours side by side)
    vendor: str = ""
    present: bool | None = None
    remaining: int | None = None  # percent, if known
    loaded: bool = False          # fed into the nozzle right now (Bambu AMS / external spool)
    head: str = ""                # with two nozzles: label of the nozzle it is fed into
    spool: dict | None = None     # the assigned spool of the filament library (set by the hub)
    # What the spool's RFID tag says (Bambu spools in an AMS): tag (a hash of the spool's id, never the id itself),
    # vendor, name, product code, weight and diameter. None for a spool without a tag.
    rfid: dict | None = None
    # The nozzle range the spool itself names (Bambu: the tray's filament settings, Snapmaker: the spool's RFID tag);
    # the G-code check compares the file's temperatures with it
    nozzle_min: int | None = None
    nozzle_max: int | None = None


@dataclass
class PrintObject:
    """A labelled object of the running print, which can be left out for the rest of it (object skipping)."""
    id: str                       # the printer's own name for it (Klipper: the EXCLUDE_OBJECT name)
    name: str                     # shown to people
    center: list[float] | None = None          # x, y in printer coordinates (mm)
    polygon: list[list[float]] | None = None   # outline in printer coordinates, if the file has one
    skipped: bool = False
    current: bool = False         # being printed right now


# Calibrations a printer runs itself (ADR 0004): kind → English source label, translated with tr_marked
CALIBRATION_LABELS = {
    "flow_dynamics": N_("Flow dynamics (pressure advance)"),
    "flow_ratio": N_("Flow ratio"),
    "heater_tune": N_("Heater tuning"),
    "bed_mesh": N_("Bed mesh"),
    "bed_level": N_("Bed levelling"),
}


@dataclass
class Calibration:
    """A calibration routine the printer runs itself and AMPI can start (ADR 0004)."""
    kind: str                     # a key of CALIBRATION_LABELS
    label: str                    # in the language active when the driver listed it
    targets: list[dict] = field(default_factory=list)   # [{"id", "label"}]: heads, slots, heaters; [] = whole printer
    heats: bool = True
    moves: bool = True
    clear_plate: bool = False     # puts material on the build plate or probes it: the plate must be clear and empty
    minutes: int | None = None    # rough duration of one run, None = unknown
    needs_apply: bool = False     # the result is only kept after a second confirmed step (apply_calibration)
    available: bool = True        # False: listed with its note only (e.g. a model without the automatic routine)
    note: str = ""                # what to know before starting
    # Added later, so a driver that passes the fields above by position keeps working
    multi: bool = False           # several targets may be chosen for one run (one result row per target)
    plates: list[dict] = field(default_factory=list)  # [{"id", "label"}]: build plates to choose from; [] = none
    plate_default: str = ""       # the plate id preselected when nothing else is known


@dataclass
class Alert:
    """An active message from the printer itself (defect detection, HMS, firmware exceptions)."""
    key: str                      # stable while the message persists, e.g. "532-0-2" or "hms-0C00_0300_0003_0008"
    level: str                    # warn | critical
    text: str                     # description in the language active when it was detected
    code: str = ""


@dataclass
class PrinterState:
    id: str
    name: str
    kind: str                     # moonraker | bambu
    online: bool = False
    status: str = "offline"
    filename: str = ""
    progress: float | None = None     # 0..1
    elapsed_s: float | None = None
    remaining_s: float | None = None
    layer: int | None = None
    total_layers: int | None = None
    filament_used_mm: float | None = None
    active_tool: str = ""
    heaters: list[Heater] = field(default_factory=list)
    fans: list[Fan] = field(default_factory=list)
    filaments: list[Filament] = field(default_factory=list)
    message: str = ""
    error: str = ""
    camera: bool = False
    camera_note: str = ""             # why there is no camera image although the printer has a camera
    camera_reference_at: float | None = None   # when a passed camera placement check saved its reference image
    # A printer with two cameras whose live view shows one at a time (Bambu H3C): the ones it can show ("main",
    # "birdseye") and the one it shows ("" unknown); empty for a printer with one camera
    camera_views: list[str] = field(default_factory=list)
    camera_view: str = ""
    can_list_files: bool = True
    can_upload: bool = False          # AMPI can send a checked file to the printer (and start it there)
    upload_note: str = ""             # why it cannot, when sending is switched off on purpose; during a trial: what to watch
    upload_trial: bool = False        # sending is a supervised test: only a person at the send card, no queue, AI or MCP
    # The printer calibrates the flow (pressure advance) at a print's start when the start asks for it: the send card
    # offers it (Snapmaker U1, Bambu X1/A1 mini, FlashForge Creator 5)
    can_flow_cali: bool = False
    can_control: bool = True          # False = monitoring only (e.g. Bambu in cloud mode)
    control_note: str = ""            # reason, if it cannot be controlled
    alerts: list[Alert] = field(default_factory=list)
    detection: dict[str, bool] = field(default_factory=dict)   # built-in defect detection: name → enabled
    model: str = ""                    # known model series (u1, x1, a1mini …) for the G-code check
    build_volume: list[float] | None = None
    nozzle_diameter: float | None = None
    # Device panel (jog, extrude, speed, light); None = not reported by this printer
    motion: bool = False               # the driver can jog, home and extrude
    position: list[float] | None = None    # x, y, z in mm
    homed: str = ""                    # homed axes, e.g. "xyz"
    speed_factor: float | None = None  # 1.0 = 100 %
    speed_level: int | None = None     # key of SPEED_MODES
    can_speed: bool = False            # the speed can be set although the printer cannot be moved (motion False)
    z_offset: float | None = None      # Z offset in mm (+ = more distance to the bed); None = AMPI cannot set it
    light: bool | None = None          # chamber or work light
    door_open: bool | None = None      # door or lid open; None = no door sensor
    auto_off: dict | None = None       # the printer switches itself off after a print: {"on": bool, "minutes": int}
    totals: dict | None = None         # the printer's own counters: {"filament_m": float, "print_h": float}
    # Printers without their own counter (Bambu, RepRapFirmware) with hours entered in the settings: {"entered_h":
    # float, "recorded_h": float}, the entered hours plus what AMPI recorded since; set by the hub
    print_hours: dict | None = None
    # Klipper: the loaded bed mesh in short ({"range_mm": float, "profile": str, "points": int}), the volume of
    # filament extruded right now in mm³/s (0 while not extruding, None if the printer cannot say) and the printer's own
    # computer as Moonraker reports it every second ({"cpu_temp": °C, "mem_free_pct": %}, each may be None)
    bed_mesh: dict | None = None
    sensors: list[Heater] = field(default_factory=list)   # read-only free temperature sensors (no target, not settable)
    mcus: list[dict] = field(default_factory=list)        # Klipper MCUs: {"id", "name", "version", "awake_s", "retransmits", "invalid"}
    # Bambu: the humidity in each AMS that has a sensor ([{"id", "label", "humidity_pct", "temp_c", "dry_min"}]);
    # Snapmaker U1: the attached air purifier ({"hours": running time of its filter fan})
    ams: list[dict] = field(default_factory=list)
    purifier: dict | None = None
    flow_mm3s: float | None = None
    host: dict | None = None
    can_thumbnail: bool = False        # preview images of its files and of the running print
    can_set_slots: bool = False        # material and colour of a slot can be written to the printer
    can_manage_storage: bool = False   # files on the printer's storage can be listed and deleted
    can_emergency_stop: bool = False   # the firmware has an emergency stop (M112) AMPI can send; else only cancel
    disk_free_gb: float | None = None  # free space on the printer's storage, if it reports it
    plate_clear: bool = False          # print queue: somebody confirmed the plate is clear (set by the hub)
    queued: int = 0                    # print queue: entries waiting or printing (set by the hub)
    preheat: dict | None = None        # running preheat (set by the hub, not the driver): material, phase, until
    locked: dict | None = None         # locked by the user (set by the hub): reason, since – see policy.py
    job: str = ""                      # id of the running print job (set by the hub)
    watch: dict | None = None          # AI watcher: last image check of this print (set by the hub)
    # Object skipping: the labelled objects of the running print, whether they can be skipped and, if not, why
    objects: list[PrintObject] = field(default_factory=list)
    skip_supported: bool = False
    skip_note: str = ""
    bed: list[float] | None = None     # x_min, y_min, x_max, y_max of the bed in printer coordinates (mm)
    # Calibrations (ADR 0004): what the printer offers, the run in progress {"kind", "target", "label", "since",
    # "text"} and the last outcome {"kind", "target", "label", "at", "ok", "value", "text", "applyable", "applied"}
    calibrations: list[Calibration] = field(default_factory=list)
    calibration: dict | None = None
    calibration_result: dict | None = None
    # The newest saved result of each routine and target, newest first, as the result above plus "filament" (set by
    # the hub from its calibration log; kept across restarts, see ampi.calibrations)
    calibration_saved: list[dict] = field(default_factory=list)
    # A question the printer waits on (ADR 0005): {"id", "title", "message", "kind", "choices", "default", "min",
    # "max", "cancel"}; kind is info | ok | ok_cancel | choice | int | float | text
    prompt: dict | None = None
    can_run_macros: bool = False       # list_macros and run_macro work (ADR 0005)
    updated: float = 0.0

    def to_dict(self) -> dict:
        data = asdict(self)
        data["status_label"] = status_label(self.status)
        return data

    def heaters_of(self, kind: str) -> list[Heater]:
        return [h for h in self.heaters if h.kind == kind]

    def find_heater(self, ident: str) -> Heater | None:
        ident = (ident or "").strip().lower()
        for h in self.heaters:
            if ident in (h.id.lower(), h.label.lower()):
                return h
        return None

    def find_fan(self, ident: str) -> Fan | None:
        ident = (ident or "").strip().lower()
        for f in self.fans:
            if ident in (f.id.lower(), f.label.lower()):
                return f
        return None
