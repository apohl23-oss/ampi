"""A fake Marlin 2.1 printer behind a pyserial-shaped object, for driver tests.

No hardware, no threads and no real time: the printer has a fake clock that a
test advances with advance(). A (future) Marlin USB driver talks to it exactly
as it talks to serial.Serial -- write(), read(), readline(), in_waiting,
is_open and close() -- and sees the replies modelled on a bench capture of
Marlin bugfix-2.1.x whose temperature sensors are dummies: M115 with its
Cap: lines, one-line M105 answers, ADVANCED_OK's "ok P15 B3", numbered lines
with XOR checksums, M155 temperature autoreports, a two-file SD card,
"echo:busy: processing" during a dwell, and a heating watch that kills the
printer because the dummy sensors never warm up.

Conventions where the capture is silent (fixed here so tests can rely on
them): M23 answers ``echo:Selected file: <name>`` (or ``echo:File not found``),
M24 without a selected file answers ``echo:No SD file selected`` plus ok,
M24/M25/M524 otherwise answer with ok only, M27 while printing answers
``SD printing byte <pos>/<size>``, and so does M27 for a file M23 only selected
(``SD printing byte 0/<size>``, captured on the bench with Marlin 2.1;
M524 closes the file), autoreport (M155) temperature lines carry
no ``ok`` prefix, and a halt answers with no ok: the heating watch emits
the two Error lines, while M112 emits the single ``Error:Printer halted.
kill() called!`` line. Opening the port says nothing (as on the bench).
Emergency commands (Cap:EMERGENCY_PARSER:1): M112 halts at once even while a
dwell/heat-wait is pending, M410 discards the pending command and the
queue at once, and M108 breaks a pending heat-wait (M109/M190) at once,
answering with that wait's single ok. ASSUMPTION (not bench-captured):
M108 itself gets no second ok, so a host sees exactly one ok - the
terminated wait's. ADR-0007 cuts M108 *injection* from the driver stage 1;
modelling it here only lets tests pin that wire behaviour. Stage 1 sends
only unnumbered commands, one in flight: the numbered/checksum replies
modelled here belong to the stage-2 outline (one numbered line in flight,
only the single rejected pending line may be resent; a burst or lost ok
of uncertain execution is a stop, never a suffix replay -- replaying an
already-executed motion line could repeat it). A repeated numbered line
(e.g. after drop_next_ok) is rejected with the usual Resend triple, as is
every wrong-number line an (invalid, bench-unverified) pipelined burst
may contain -- each bad line gets its own triple; this pins only the
fake's error replies, not a host recovery procedure. Lines received
while halted are dropped, never queued: per ADR-0007 stage 1 there is no
M999 recovery, the user power-cycles (``power_cycle()`` here) and
reconnects. SD upload (M28/M29) is stage 2, so the default M115 advertises
Cap:SD_WRITE:0 and M28/M29 stay unknown commands. The first
``echo:busy: processing`` line comes one busy_interval_s after the slow command
starts, so a dwell of exactly that length shows no busy line.
Reusing this fake through ampi.usb._ask()/check_port(): those poll a real
monotonic clock, so a caller must advance() the fake clock while polling
(or use the immediate replies, as the _ask test does). ADVANCED_OK's P15 B3
is the captured shape kept *decorative*: this fake has no planner or
receive-buffer model, so P/B must never be read as flow-control space.
Per ADR-0007 a driver keeps at most one ordinary command in flight and
parses ``ok P.. B..`` as a plain ok.

Terminal extensions (ADR 0010 step 6, bench-faithful): M0/M1/M43 W wait
until M108, which then answers with TWO oks (the wait's and M108's own);
M999 answers ``Resend: 1`` plus two oks; ``firmware_1x=True`` models the
Marlin 1.0 Creality board (no Cap: lines, plain ok, no busy keep-alive,
M112 answers ok only, any capital N is a line-number error with a Resend
triple); ``trigger_old_mintemp_block()`` emits the old-form MINTEMP
stopped block. While stopped the board does NOT drop commands (bench
2026-12-31): non-move commands run normally with one ok each, G0-G3 are
refused with the unprefixed stopped line plus ok, M108/M112 answer ok
only, and M999 answers Resend + two oks (then the block again unless
``mintemp_fixed`` is set). A command already running when the halt fires
still sends its ok at its normal end (bench). M108 breaking a
heat-wait keeps its single-ok ASSUMPTION above. On a 1.x fake the
behavioural caps are empty (no emergency parser, no prompt support, no
SD caps) and M155/M524/M108 answer ok without effect (bench); a 1.x
M108 does NOT break an M0 wait in this fake (queued) - whether real 1.0
firmware releases it is bench-only (review a#10/b#4).

Line endings on the wire are CRLF, as a real Marlin board sends them.

Round-4 test controls (review N1-N5): per-instance ``caps`` (explicit
``:0`` kept, None omits the line) plus ``m524_supported=False``; SD names
are kept and matched exactly as listed; ``remove_card()`` /
``insert_card()`` and an ``m20_hook`` make card removal injectable at any
point; ``BlockingFakeMarlin`` / ``RaisingFakeMarlin`` model a readline()
that blocks past a join bound and a read that raises; ``power_cycle()``
resets all volatile state. No-card and unknown-M524 wire shapes that no
capture confirms are marked ASSUMPTION where they are emitted.
"""

from __future__ import annotations

import re
import threading
from collections import deque

try:  # pyserial is a project dependency; when it is missing, fall back to OSError
    from serial import SerialException
except ImportError:  # pragma: no cover - exercised only without pyserial installed
    class SerialException(OSError):
        """serial.SerialException stand-in when pyserial is not installed."""

__all__ = ["FakeMarlin", "BlockingFakeMarlin", "RaisingFakeMarlin", "SerialException",
           "xor_checksum", "numbered_line", "DEFAULT_CAPS"]


def xor_checksum(text: str) -> int:
    """The Marlin line checksum: XOR of every byte before the ``*``."""
    checksum = 0
    for byte in text.encode("ascii", "replace"):
        checksum ^= byte
    return checksum


def numbered_line(number: int, command: str) -> str:
    """A numbered, checksummed line (``N<n> <cmd>*<xor>``) as a host sends it."""
    body = f"N{number} {command}"
    return f"{body}*{xor_checksum(body)}"


# The M115 answer modelled on a bench capture, without the final ok line.
# Machine name and UUID are explicitly synthetic (never a real board's
# identity); geometry is made up. Cap:EXTENDED_M20 and
# Cap:AUTOREPORT_SD_STATUS is advertised as 1 (bench capture header) and
# M27 S<n> autoreports are modelled below. Cap:EXTENDED_M20 stays 0.
M115_LINES = (
    "FIRMWARE_NAME:Marlin bugfix-2.1.x (Dec 27 2026 10:59:00) SOURCE_CODE_URL:github.com/MarlinFirmware/Marlin "
    "PROTOCOL_VERSION:1.0 MACHINE_TYPE:Example Cartesian Printer KINEMATICS:Cartesian EXTRUDER_COUNT:1 "
    "UUID:00000000-0000-4000-8000-000000000001",
    "Cap:SERIAL_XON_XOFF:0",
    "Cap:BINARY_FILE_TRANSFER:0",
    "Cap:EEPROM:0",
    "Cap:VOLUMETRIC:1",
    "Cap:AUTOREPORT_POS:0",
    "Cap:AUTOREPORT_TEMP:1",
    "Cap:PROGRESS:0",
    "Cap:PRINT_JOB:1",
    "Cap:AUTOLEVEL:0",
    "Cap:RUNOUT:0",
    "Cap:Z_PROBE:0",
    "Cap:LEVELING_DATA:0",
    "Cap:BUILD_PERCENT:0",
    "Cap:SOFTWARE_POWER:0",
    "Cap:TOGGLE_LIGHTS:0",
    "Cap:CASE_LIGHT_BRIGHTNESS:0",
    "Cap:EMERGENCY_PARSER:1",
    "Cap:HOST_ACTION_COMMANDS:1",
    "Cap:PROMPT_SUPPORT:1",
    "Cap:SDCARD:1",
    "Cap:MULTI_VOLUME:0",
    "Cap:REPEAT:0",
    "Cap:SD_WRITE:0",
    "Cap:AUTOREPORT_SD_STATUS:1",
    "Cap:LONG_FILENAME:1",
    "Cap:LFN_WRITE:0",
    "Cap:CUSTOM_FIRMWARE_UPLOAD:0",
    "Cap:EXTENDED_M20:0",
    "Cap:THERMAL_PROTECTION:1",
    "Cap:MOTION_MODES:0",
    "Cap:ARCS:1",
    "Cap:BABYSTEPPING:0",
    "Cap:EP_BABYSTEP:0",
    "Cap:CHAMBER_TEMPERATURE:0",
    "Cap:COOLER_TEMPERATURE:0",
    "Cap:MEATPACK:0",
    "Cap:CONFIG_EXPORT:0",
    "area:{full:{min:{x:0.00,y:0.00,z:0.00},max:{x:200.00,y:200.00,z:200.00}},"
    "work:{min:{x:0.00,y:0.00,z:0.00},max:{x:200.00,y:200.00,z:200.00}}}",
)

# Per-instance capability defaults, parsed from the captured M115 lines so
# the default reply stays byte-identical. A fake may override individual
# entries (explicit False keeps the ``:0`` line) or delete one with None
# (missing cap = off, never "probably on", per ADR-0007).
DEFAULT_CAPS = {}
for _line in M115_LINES:
    if _line.startswith("Cap:"):
        _name, _, _value = _line[4:].partition(":")
        DEFAULT_CAPS[_name] = (_value == "1")
_M115_FIRST_LINE = M115_LINES[0]
_M115_AREA_LINE = M115_LINES[-1]
_DEFAULT_STEPS = {"X": 80.0, "Y": 80.0, "Z": 400.0, "E": 500.0}

# The M503 answer of the bench capture (its M92 steps also drive M114's Count).
M503_LINES = (
    "echo:; Linear Units:",
    "echo:  G21 ; (mm)",
    "echo:; Auto Temp Control:",
    "echo:  M104 S210 B250 F0.10",
    "echo:; Temperature Units:",
    "echo:  M149 C ; Units in Celsius",
    "echo:; Filament settings (Disabled):",
    "echo:  M200 S0 D1.75",
    "echo:; Steps per unit:",
    "echo:  M92 X80.00 Y80.00 Z400.00 E500.00",
    "echo:; Max feedrates (units/s):",
    "echo:  M203 X300.00 Y300.00 Z5.00 E25.00",
    "echo:; Max Acceleration (units/s2):",
    "echo:  M201 X3000.00 Y3000.00 Z100.00 E10000.00",
    "echo:; Acceleration (units/s2) (P<print-accel> R<retract-accel> T<travel-accel>):",
    "echo:  M204 P3000.00 R3000.00 T3000.00",
    "echo:; Advanced (B<min_segment_time_us> S<min_feedrate> T<min_travel_feedrate> J<junc_dev>):",
    "echo:  M205 B20000 S0.00 T0.00 J0.01",
    "echo:; Home offset:",
    "echo:  M206 X0.00 Y0.00 Z0.00",
    "echo:; Hotend PID:",
    "echo:  M301 P22.20 I1.08 D114.00",
)

# The Marlin 1.0 old-form stopped block (bench capture, Creality board).
OLD_MINTEMP_BLOCK = (
    "Error:0",
    ": Extruder switched off. MINTEMP triggered !",
    "Error:Printer stopped due to errors. Fix the error and use M999 to restart. "
    "(Temperature is reset. Set it after restarting)",
)

HALT_LINES = (
    "Error:Heating failed, system stopped! Heater_ID: 0",
    "Error:Printer halted. kill() called!",
)

# G/M words this fake actually implements (anything else is "unknown":
# advertising a bare ok for codes with no behaviour would let a wrong
# driver pass). Trimmed to the implemented set per review finding 10.
KNOWN_G = {0, 1, 4, 28, 90, 91, 92}
KNOWN_M = {
    20, 21, 23, 24, 25, 27, 92, 104, 105, 109, 110, 112, 114, 115, 119, 140,
    108, 155, 190, 410, 503, 524,
}

_WORD = re.compile(r"^([GMT])(\d+(?:\.\d+)?)\s*(.*?)\s*$", re.IGNORECASE)
_PARAM = re.compile(r"([A-Za-z])\s*(-?\d+(?:\.\d+)?)")
_NUMBERED = re.compile(r"^N(\d+)\s+(.*?)\s*$", re.IGNORECASE)


class FakeMarlin:
    """A Marlin 2.1 printer on the other end of a fake serial port.

    files: the SD card as ``(name, size)`` pairs, or a name -> size dict
      (default two example files); pass ``sd_present=False`` for no card.
    heating_watch_s: fake seconds after a target above 0 until the dummy
      sensors trigger the heating-failed halt (default 10).
    busy_interval_s: fake seconds between ``echo:busy: processing`` lines while a
      slow command runs (default 1).
    print_speed_bps: SD print progress in bytes per fake second (default 1000).
    ambient / bed_ambient: the (never changing) dummy sensor readings.
    advanced_ok: answer ok lines as ``ok P15 B3`` (default) or plain ``ok``.
    caps: per-instance capability overrides over DEFAULT_CAPS; values are
      True/False (False keeps an explicit ``Cap:X:0`` line) or None
      (omit the line entirely). New names are appended in dict order.
    m524_supported: False models older firmware answering ``Unknown
      command`` to M524 (synthetic shape, see _execute_m).
    block_readline: readline() blocks on an empty buffer until
      release_readline() (or data arrives) -- the reader-join-timeout case.
    read_error: exception instance/class that read()/readline() raise.
    m20_hook: callable(fake, index) run after each M20 entry is emitted;
      calling remove_card() from it aborts the listing mid-stream.
    """

    def __init__(self, files=None, *, sd_present=True, heating_watch_s=10.0,
                 busy_interval_s=1.0, print_speed_bps=1000.0, ambient=25.0,
                 bed_ambient=None, advanced_ok=True, port="FAKE", baudrate=115200,
                 caps=None, m524_supported=True, block_readline=False,
                 read_error=None, m20_hook=None, sd_report_idle=False, heat_busy=True,
                 sd_abort_gcode="G28XY", firmware_1x=False, mintemp_fixed=False,
                 silent_heat=False, m999_error=False):
        if files is None:
            files = [("EXAMPLE1.GCO", 12345), ("EXAMPLE2.GCO", 6789)]
        if isinstance(files, dict):
            files = list(files.items())
        # Names are kept exactly as listed (review N2): no upper-casing, so
        # M20 shows the raw card contents and M23 must match them exactly.
        # A third tuple element is a display-only long name (ADR-0007).
        self.files = [(str(item[0]), int(item[1]), str(item[2]) if len(item) > 2 else None)
                      for item in files]
        self._sd_present = bool(sd_present)
        self.caps = dict(DEFAULT_CAPS)
        for _name, _value in (caps or {}).items():
            if _value is None:
                self.caps.pop(_name, None)
            else:
                self.caps[_name] = bool(_value)
        if firmware_1x:
            self.caps = {}   # 1.x behavioural caps: advertised and real caps are both empty (b#4)
        self.m524_supported = bool(m524_supported)
        self.m20_hook = m20_hook
        self._block_readline = bool(block_readline)
        self._read_released = threading.Event()
        self._read_wake = threading.Event()
        self._read_error = read_error
        self.heating_watch_s = float(heating_watch_s)
        self.busy_interval_s = float(busy_interval_s)
        self.print_speed_bps = float(print_speed_bps)
        self.ambient = float(ambient)
        self.bed_ambient = self.ambient if bed_ambient is None else float(bed_ambient)
        self.advanced_ok = bool(advanced_ok)
        self.port, self.baudrate = port, baudrate

        self._now = 0.0
        self._rx = bytearray()          # host -> printer, partial line
        self._tx = bytearray()          # printer -> host, ready to read
        self._open = True
        self._connected = True
        self._halted = False
        self._drop_ok = False
        self._drop_ok_skip = None   # oks to let through before dropping one (drop_second_ok)
        self._corrupt = False
        self._emitting_halt = False

        self._last_line = 0              # last accepted N<n> (M110 resets this)
        self._targets = {"hotend": 0.0, "bed": 0.0}
        self._watch = {}                 # heater -> fake time the watch fires
        self._autoreport_s = 0.0
        self._next_autoreport = None
        self._pos = {"X": 0.0, "Y": 0.0, "Z": 0.0, "E": 0.0}
        self._relative = False           # G91/G90 (M114 Count uses _steps)
        self._steps = dict(_DEFAULT_STEPS)  # M92
        self._selected = None            # (name, size) chosen by M23
        self._printing = False
        self._print_pos = 0.0            # float: step-size independent progress
        self._pending = None             # slow command: {"kind", "end", "heater", "host", "heat"}
        self._queue = deque()            # complete lines received while busy
        self._busy_at = None             # next fake time for a busy line
        self._sd_autoreport_s = 0.0
        self._next_sd_report = None
        self._next_heat_report = None
        self._paused = False
        self.sd_report_idle = bool(sd_report_idle)
        self.heat_busy = bool(heat_busy)
        self.sd_abort_gcode = sd_abort_gcode   # EVENT_GCODE_SD_ABORT lines on an EP M524 abort; None for none
        self.firmware_1x = bool(firmware_1x)   # Marlin 1.0 board shape (ADR 0010 step 6)
        self.mintemp_fixed = bool(mintemp_fixed)  # True: an M999 in the old stopped state recovers for good
        self.silent_heat = bool(silent_heat)      # True: heat waits emit no T:/W: lines at all
        self.m999_error = bool(m999_error)        # True: M999 answers unknown-command error + two oks
        self._old_stopped = False              # old-form MINTEMP block active (bench 2026-12-31 shapes)
        self._flush_rx = False                 # M999 just flushed the receive buffer (bench)
        self._sd_abort_pending = False         # EP M524 flagged at receive, abort runs at the executing command's end
        self.received: list[str] = []    # every complete host line, in order (F9)

    # --- pyserial-shaped surface ---------------------------------------------------------------------------------

    @property
    def is_open(self) -> bool:
        return self._open and self._connected

    @property
    def in_waiting(self) -> int:
        return len(self._tx) if self.is_open else 0

    @property
    def now(self) -> float:
        """Fake seconds since the printer was created."""
        return self._now

    def cap(self, name: str):
        """Capability value: True, explicit False, or None when missing.
        Missing never means on (ADR-0007); only ``cap(x) is True`` is on."""
        return self.caps.get(name)

    @property
    def sd_present(self) -> bool:
        return self._sd_present

    @property
    def halted(self) -> bool:
        """True after M112 or a heating-failed kill: the printer stays silent."""
        return self._halted

    def open(self) -> None:
        """(Re)open the port; clears a disconnect()/close(), keeps the printer state."""
        self._open = True
        self._connected = True

    def close(self) -> None:
        self._open = False
        self._tx.clear()

    def reset_input_buffer(self) -> None:
        """pyserial: discard everything waiting to be read (usb._ask calls this)."""
        self._tx.clear()

    def reset_output_buffer(self) -> None:
        """pyserial: discard unwritten output; this fake writes at once, so a no-op."""

    def flush(self) -> None:
        """pyserial: nothing is buffered on the way out, so a no-op."""

    def write(self, data) -> int:
        """Host side: bytes (or str) to the printer. Returns the byte count."""
        if not self._open:
            raise SerialException("device is closed")
        if not self._connected:
            raise SerialException("device disconnected")
        raw = data.encode() if isinstance(data, str) else bytes(data)
        self._rx += raw
        while b"\n" in self._rx:
            line, _, rest = self._rx.partition(b"\n")
            self._rx = bytearray(rest)
            self._receive(line.decode("ascii", "replace").rstrip("\r"))
            if self._flush_rx:
                # M999 flushed the firmware receive buffer (bench): the rest of
                # this write never reaches the command loop.
                self._flush_rx = False
                self._rx = bytearray()
                break
        return len(raw)

    def _raise_read_error(self) -> None:
        if self._read_error is not None:
            raise self._read_error

    def read(self, size: int = 1) -> bytes:
        """Up to size bytes; b"" when nothing is waiting (a timeout=0 port).
        Raises SerialException when closed/disconnected, like pyserial.
        Raises the injected read_error when one is set (review N4)."""
        self._raise_read_error()
        if not self.is_open:
            raise SerialException("device is closed" if not self._open else "device disconnected")
        if size is None or size < 0:
            size = len(self._tx)
        out = bytes(self._tx[:size])
        del self._tx[:size]
        return out

    def readline(self, size: int = -1) -> bytes:
        """One line including its CRLF; b"" when no complete line is waiting.
        Raises SerialException when closed/disconnected, like pyserial."""
        self._raise_read_error()
        if not self.is_open and not self._block_readline:
            raise SerialException("device is closed" if not self._open else "device disconnected")
        if not self._tx:
            # Blocking fake (review N4): hold here past any reader-join
            # bound until release_readline() or data arrives. close() does
            # not wake it -- a driver must never close under a live reader,
            # and this fake proves the wedged/reaper path can be exercised.
            self._read_released.clear()
            while self._block_readline and not self._tx and not self._read_released.is_set():
                self._read_wake.wait(0.05)
                self._read_wake.clear()
            self._raise_read_error()
            if not self.is_open:
                raise SerialException("device is closed" if not self._open else "device disconnected")
            if not self._tx:
                return b""
        end = self._tx.find(b"\n")
        end = len(self._tx) if end < 0 else end + 1
        if size is not None and size >= 0:
            end = min(end, size)
        out = bytes(self._tx[:end])
        del self._tx[:end]
        return out

    # --- test-side helpers (not part of a real Serial) -----------------------------------------------------------

    def write_line(self, line: str) -> None:
        """Send one command line; a convenience over write() for tests."""
        self.write(line.rstrip("\r\n") + "\n")

    def read_available(self) -> bytes:
        """Everything waiting, decoded with errors replaced (like a driver sees it)."""
        return self.read(self.in_waiting).decode("ascii", "replace")

    def advance(self, seconds: float) -> None:
        """Move the fake clock; fires autoreports, busy lines, watch and print end."""
        if seconds < 0:
            raise ValueError("the fake clock only moves forward")
        target = self._now + float(seconds)
        while True:
            when = self._next_event_time()
            if when is None or when > target:
                break
            self._apply_print_progress(when)
            self._now = when
            self._fire_events_at(when)
            if self._halted:
                break
        self._apply_print_progress(target)
        self._now = target

    tick = advance  # short alias some tests prefer

    def drop_next_ok(self) -> None:
        """Fault: swallow the next ok line (the lines before it still arrive)."""
        self._drop_ok = True

    def drop_second_ok(self) -> None:
        """Fault: let the next ok through, swallow the one after (a lost drain ok)."""
        self._drop_ok_skip = 1

    def corrupt_next_reply(self) -> None:
        """Fault: flip one byte of the next emitted line."""
        self._corrupt = True

    def set_block_readline(self, blocked: bool = True) -> None:
        """Test control: make/clear readline() blocking on an empty buffer."""
        self._block_readline = bool(blocked)
        if not blocked:
            self._read_released.set()
        self._read_wake.set()

    def release_readline(self) -> None:
        """Test control: release a blocked readline() (one reader wake-up;
        later calls block again once the buffer is drained)."""
        self._read_released.set()
        self._read_wake.set()

    def set_read_error(self, error) -> None:
        """Test control: make read()/readline() raise `error` (or clear with
        None), modelling a USB unplug / SerialException read failure."""
        self._read_error = error
        self._read_wake.set()

    def fail_reads(self, error=None) -> None:
        """Test control: reads raise SerialException (default) from now on."""
        self.set_read_error(SerialException("device disconnected") if error is None else error)

    def remove_card(self) -> None:
        """Test control (review N3): pull the SD card now. Any running or
        selected SD job ends at once; later SD commands answer as a
        card-less board (synthetic shapes, see _execute_m)."""
        self._sd_present = False
        self._printing = False
        self._paused = False
        self._selected = None
        self._print_pos = 0.0

    def insert_card(self) -> None:
        self._sd_present = True

    def set_sd_present(self, present: bool) -> None:
        if present:
            self.insert_card()
        else:
            self.remove_card()

    def disconnect(self) -> None:
        """Fault: the cable is pulled. Pending output is dropped, reads raise
        SerialException and writes raise, is_open False (like pyserial on a
        disconnected port - unlike the b"" a mere timeout returns)."""
        self._connected = False
        self._tx.clear()

    def reconnect(self) -> None:
        self.open()

    def power_cycle(self) -> None:
        """Simulate the user switching the printer off and on (ADR-0007 stage 1
        recovery after M112 -- not an M999 the driver sends). Clears the halt
        and print state like a reboot; port open/connected state is kept."""
        self._halted = False
        self._old_stopped = False
        self._flush_rx = False
        self._pending = None
        self._busy_at = None
        self._sd_abort_pending = False
        self._queue.clear()
        self._watch.clear()
        self._next_autoreport = None
        self._sd_autoreport_s = 0.0
        self._next_sd_report = None
        self._next_heat_report = None
        self._paused = False
        self._printing = False
        self._selected = None
        self._print_pos = 0.0
        self._targets = {"hotend": 0.0, "bed": 0.0}
        self._last_line = 0
        # Review N5: a reboot keeps no volatile motion/protocol state.
        # Steps reset too (ASSUMPTION: this fake models no M500/EEPROM
        # save, so nothing persists a changed M92 across power_cycle()).
        self._pos = {"X": 0.0, "Y": 0.0, "Z": 0.0, "E": 0.0}
        self._relative = False
        self._steps = dict(_DEFAULT_STEPS)
        self._autoreport_s = 0.0
        self._rx.clear()
        self._tx.clear()
        self._drop_ok = False
        self._corrupt = False
        self._emitting_halt = False
        self._read_wake.set()

    # --- emission and fault injection ------------------------------------------------------------------------------

    def _emit(self, line: str) -> None:
        if self._halted and not self._emitting_halt:
            return  # a halted printer is silent; only the kill lines themselves pass
        if line == "ok" or line.startswith("ok "):
            if self._drop_ok_skip is not None:
                if self._drop_ok_skip > 0:
                    self._drop_ok_skip -= 1
                else:
                    self._drop_ok_skip = None
                    return
            elif self._drop_ok:
                self._drop_ok = False
                return
        text = line
        if self._corrupt and text:
            self._corrupt = False
            at = min(2, len(text) - 1)
            text = text[:at] + ("X" if text[at] != "X" else "Y") + text[at + 1:]
        if self._connected and self._open:
            self._tx += (text + "\r\n").encode()
            self._read_wake.set()

    @property
    def old_stopped(self) -> bool:
        """True while the old-form MINTEMP stopped block is active (reads + M999 only)."""
        return self._old_stopped

    @property
    def waiting(self) -> bool:
        """True while an M0/M1/M43 W wait is open (M108 releases it with two oks)."""
        return self._pending is not None and self._pending.get("kind") == "wait"

    def begin_firmware_wait(self) -> None:
        """Test control: a firmware-side M0-style wait begins (prompt shown, two oks on M108)."""
        self._emit("//action:prompt_end")
        self._emit("//action:prompt_begin Continue?")
        self._emit("//action:prompt_button Continue")
        self._emit("//action:prompt_show")
        self._start_pending("wait", float("inf"))

    def trigger_old_mintemp_block(self) -> None:
        """Test control: emit the Marlin 1.0 old-form MINTEMP stopped block now."""
        self._old_stopped = True
        for line in OLD_MINTEMP_BLOCK:
            self._emit(line)

    def _ok(self) -> str:
        if self.firmware_1x or not self.advanced_ok:
            return "ok"
        # Decorative captured shape only: no planner/receive-buffer model
        # exists here, so P/B deliberately do NOT track _queue occupancy.
        return "ok P15 B3"

    def _emit_halt(self, lines) -> None:
        self._halted = True
        self._pending = None
        self._sd_abort_pending = False
        self._queue.clear()
        self._watch.clear()
        self._next_autoreport = None
        self._printing = False
        self._emitting_halt = True
        try:
            for line in lines:
                self._emit(line)
        finally:
            self._emitting_halt = False

    def _temperature_line(self) -> str:
        line = (f"T:{self.ambient:.2f} /{self._targets['hotend']:.2f} "
                f"B:{self.bed_ambient:.2f} /{self._targets['bed']:.2f} @:0 B@:0")
        pending = self._pending
        if pending is not None and pending.get("heat"):
            remaining = pending["end"] - self._now
            line += " W:?" if remaining > 10 else f" W:{int(remaining)}"
        return line

    # --- receiving commands ------------------------------------------------------------------------------------------

    @staticmethod
    def _emergency_code(line: str):
        """M108/M112/M410 code of a (possibly numbered/checksummed) line, else None."""
        body = line.split(";", 1)[0].split("*", 1)[0].strip()
        numbered = _NUMBERED.match(body)
        if numbered:
            body = numbered.group(2).strip()
        match = _WORD.match(body)
        if match and match.group(1).upper() == "M" and float(match.group(2)) in (108.0, 112.0, 410.0, 524.0):
            return int(float(match.group(2)))
        return None

    _READ_CODES = (105, 114, 115, 119, 503, 211, 27)

    def _is_read_line(self, line: str) -> bool:
        body = line.split(";", 1)[0].split("*", 1)[0].strip()
        numbered = _NUMBERED.match(body)
        if numbered:
            body = numbered.group(2).strip()
        match = _WORD.match(body)
        return bool(match and match.group(1).upper() == "M" and int(float(match.group(2))) in self._READ_CODES)

    def _receive(self, raw: str) -> None:
        line = raw.strip()
        if not line or line.startswith(";"):
            return
        self.received.append(line)
        if self._halted:
            return  # dropped, never queued: a halted printer stays silent
        # Old-form stopped state (Marlin 1.0, bench 2026-12-31): the board does NOT
        # drop commands. Non-move commands run normally with one ok each (G4, M0 S<n>),
        # M108/M112 answer ok only (via the 1.x paths below), G0-G3 are refused
        # in _execute_g with the unprefixed stopped line + ok, M999 recovers in
        # _execute_m. So there is no special receive branch here any more.
        # Emergency parsing exists only with Cap:EMERGENCY_PARSER:1; without
        # it M112/M108/M410 are ordinary (here: unknown) commands, so a
        # driver test can prove it never relies on them (review N1).
        emergency = self._emergency_code(line) if self.cap("EMERGENCY_PARSER") is True else None
        if emergency == 112 and self.firmware_1x:
            self._process(line)      # 1.0: M112 answers ok only, no halt (bench)
            return
        if emergency == 112:
            # EMERGENCY_PARSER: halt now, ahead of any pending command.
            self._emit_halt(("Error:Printer halted. kill() called!",))
            return
        if emergency == 108:
            # EMERGENCY_PARSER: M108 breaks a pending M0/M43 W wait at once (bench:
            # two oks arrive -- the wait's own, then M108's). A pending temperature
            # wait keeps its single-ok ASSUMPTION (see module docstring). With no
            # wait pending M108 is not emergency action: it is an ordinary command.
            if self._pending is not None and self._pending["kind"] == "wait" and not self.firmware_1x:
                self._pending = None
                self._busy_at = None
                self._emit(self._ok())
                self._emit(self._ok())
                self._drain_queue()
                return
            if self._pending is not None and self._pending["kind"] == "heat_wait":
                self._pending = None
                self._busy_at = None
                self._emit(self._ok())
                self._drain_queue()
                return
            if self._pending is not None:
                self._queue.append(line)
                return
            self._process(line)
            return
        if emergency == 524 and self.m524_supported and self.cap("SDCARD") is True:
            # F7: at receive only a flag. The abort runs when the executing command ends (its own ok first
            # for a host command), then clears the queue dropping every host line received meanwhile
            # (M524 itself included: capture 2 shows no M524 ok). Idle queue: abort at once, ok after.
            if self._pending is not None:
                self._sd_abort_pending = True
                return
            self._run_sd_abort()
            self._emit(self._ok())
            return
        if emergency == 410:
            self._pending = None
            self._busy_at = None
            self._sd_abort_pending = False
            self._queue.clear()
            self._process(line)
            return
        if self._pending is not None:
            self._queue.append(line)
            return
        self._process(line)

    def _resend_triple(self, error: str) -> None:
        self._emit(error)
        self._emit(f"Resend: {self._last_line + 1}")
        self._emit("ok")

    def _process(self, line: str) -> None:
        """Run one complete line (numbered or not); checksum first, as Marlin does.

        Error taxonomy (Marlin's documented serial replies): a bad/missing
        checksum on a numbered line is ``Error:checksum mismatch``; a
        correctly checksummed line with the wrong number is
        ``Error:Line Number is not Last Line Number+1``; a checksum with no
        line number is ``Error:No Line Number with checksum``. Each is
        followed by ``Resend: <last+1>`` and a closing ``ok`` (ASSUMPTION:
        the documented texts are confirmed, the resend triple closing
        every such error is modelled like the captured checksum case).
        Rejected lines never execute and never move the counter.
        """
        numbered = _NUMBERED.match(line)
        body = line
        if numbered:
            number = int(numbered.group(1))
            rest = numbered.group(2)
            expected = self._last_line + 1
            given = rest.rsplit("*", 1)[1].strip() if "*" in rest else ""
            before_star = line.rsplit("*", 1)[0] if "*" in rest else line
            ok_checksum = given.isdigit() and int(given) == xor_checksum(before_star)
            command = rest.rsplit("*", 1)[0].strip()
            # Documented reset handshake: a numbered ``N0 M110 N0`` must be
            # accepted (checksum still verified) whatever the counter holds,
            # so the following line can start at N1. The M110 execution
            # below then sets _last_line from its N parameter.
            # Narrow exception (review N2): only the documented reset shape
            # N0 M110 N0 bypasses numbering; any other numbered M110 (e.g. N7
            # when N2 is expected) is an ordinary out-of-order line.
            _m110 = _WORD.match(command)
            _m110_params = {k.upper(): float(v) for k, v in _PARAM.findall(command)}
            is_m110_reset = (number == 0 and bool(_m110) and _m110.group(1).upper() == "M"
                             and float(_m110.group(2)) == 110.0 and _m110_params.get("N") == 0.0)
            if not ok_checksum:
                self._resend_triple(f"Error:checksum mismatch, Last Line: {self._last_line}")
                return
            if number != expected and not is_m110_reset:
                self._resend_triple(
                    f"Error:Line Number is not Last Line Number+1, Last Line: {self._last_line}")
                return
            self._last_line = number
            body = command
        elif "*" in line:  # checksum without a line number: rejected, never run
            self._resend_triple(f"Error:No Line Number with checksum, Last Line: {self._last_line}")
            return
        body = body.split(";", 1)[0].strip()
        if not body:
            return
        if self.firmware_1x and "N" in body:
            # Marlin 1.0: ANY capital N is a line number (bench: M118 AMPI-...).
            self._resend_triple(f"Error:Line Number is not Last Line Number+1, Last Line: {self._last_line}")
            return
        self._execute(body)

    def _drain_queue(self) -> None:
        while self._queue and self._pending is None and not self._halted:
            self._process(self._queue.popleft())

    # --- fake-clock events ------------------------------------------------------------------------------------------------

    def _next_event_time(self):
        times = []
        if self._next_autoreport is not None:
            times.append(self._next_autoreport)
        if self._next_sd_report is not None:
            times.append(self._next_sd_report)
        if self._next_heat_report is not None:
            times.append(self._next_heat_report)
        if self._pending is not None:
            times.append(self._pending["end"])
            if self._busy_at is not None:
                times.append(self._busy_at)
        if self._watch:
            times.append(min(self._watch.values()))
        return min(times) if times else None

    def _sd_report_line(self):
        """One M27 autoreport, or None (DECISIONS-A 4): a printing/paused job
        reports its byte, nothing at/after EOF; without a job the bench
        (QUIETER) build is silent and sd_report_idle=True sends
        'Not SD printing' each tick instead. Once an EP M524 is flagged the
        print stops being reported (fetching stopped) in both idle variants."""
        if self._sd_abort_pending:
            return "Not SD printing"
        if self._selected is not None and self._sd_present and self._print_pos < self._selected[1] \
                and (self._printing or self._paused):
            return f"SD printing byte {int(self._print_pos)}/{self._selected[1]}"
        if self.sd_report_idle and self._sd_present and not self._printing and not self._paused:
            return "Not SD printing"
        return None

    def _fire_events_at(self, when: float) -> None:
        if self._pending is not None and self._busy_at is not None and when >= self._busy_at \
                and when < self._pending["end"]:
            if self.firmware_1x:
                pass                                     # Marlin 1.0 sends no busy keep-alive (bench)
            elif self._pending.get("kind") == "wait":
                self._emit("echo:busy: paused for user")
            elif not (self._pending.get("heat") and not self.heat_busy):
                self._emit("echo:busy: processing")
            self._busy_at = when + self.busy_interval_s if self.busy_interval_s > 0 else None
        if self._next_heat_report is not None and when >= self._next_heat_report:
            if self._pending is not None and self._pending.get("heat") and when < self._pending["end"]:
                self._emit(self._temperature_line())
                self._next_heat_report = when + 1.0
            else:
                self._next_heat_report = None
        if self._next_sd_report is not None and when >= self._next_sd_report:
            line = self._sd_report_line()
            if line is not None and not self._halted:
                self._emit(line)
            self._next_sd_report = when + self._sd_autoreport_s if self._sd_autoreport_s > 0 else None
        if self._next_autoreport is not None and when >= self._next_autoreport:
            # M155 ticks are suppressed (timer still consumed) while heating;
            # the heat-wait loop prints its own lines instead (VERIFY 4).
            heating = self._pending is not None and self._pending.get("heat")
            if not self._halted and not heating:
                self._emit(self._temperature_line())
            self._next_autoreport = when + self._autoreport_s if self._autoreport_s > 0 else None
        # A heating watch that fires while a M109/M190 wait is pending takes
        # the printer down instead of answering that wait with ok.
        if self._watch and when >= min(self._watch.values()):
            self._emit_halt(HALT_LINES)
            return
        if self._pending is not None and when >= self._pending["end"]:
            host = self._pending.get("host", True)
            self._pending = None
            self._busy_at = None
            self._next_heat_report = None
            if host:
                self._emit(self._ok())
            if self._sd_abort_pending:
                self._sd_abort_pending = False
                self._run_sd_abort()          # clears the queue: queued host lines get no ok
                return
            self._drain_queue()

    def _run_sd_abort(self) -> None:
        """The deferred EP-M524 abort (F7): drop every queued host line, run the firmware abort G-code's
        lines if configured, stop the print and close the file."""
        self._queue.clear()
        if self.sd_abort_gcode:
            self._emit(f'echo:enqueueing "{self.sd_abort_gcode}"')
            self._emit("X:0.00 Y:0.00 Z:5.00 E:0.00 Count X:0 Y:0 Z:2000")
        self._printing = False
        self._paused = False
        self._print_pos = 0
        self._selected = None

    def _apply_print_progress(self, when: float) -> None:
        delta = when - self._now
        if delta <= 0 or not self._printing or self._selected is None:
            return
        if self._pending is not None:
            # The file position does not advance while an in-file dwell/heat-wait (or any
            # other long command) executes (CAPTURES 1-2, VERIFY 4): the byte repeats.
            return
        # float position: the total depends only on elapsed fake time, never
        # on the advance() step size; truncated only when reporting (M27).
        self._print_pos = min(float(self._selected[1]), self._print_pos + self.print_speed_bps * delta)
        if self._print_pos >= self._selected[1]:
            self._printing = False
            self._paused = False
            self._emit("Done printing file")

    def _start_pending(self, kind: str, end: float, heater=None, host: bool = True, heat: bool = False) -> None:
        self._pending = {"kind": kind, "end": end, "heater": heater, "host": host, "heat": heat}
        self._busy_at = self._now + self.busy_interval_s if self.busy_interval_s > 0 else None
        self._next_heat_report = self._now + 1.0 if heat and not self.silent_heat else None

    def begin_sd_dwell(self, seconds: float) -> None:
        """Test control: the SD file executes a dwell of `seconds` now (F4).
        Host commands received meanwhile queue behind it and answer at its
        end, with busy lines meanwhile; the SD command owns no host ok."""
        if self._pending is not None:
            raise RuntimeError("begin_sd_dwell while another command is pending")
        self._start_pending("dwell", self._now + float(seconds), host=False)

    def begin_sd_heat_wait(self, seconds: float) -> None:
        """Test control: the SD file waits for heat for `seconds` now (F4/F5).
        M155 ticks are suppressed; the wait loop prints W: lines every 1 s
        and busy lines follow heat_busy."""
        if self._pending is not None:
            raise RuntimeError("begin_sd_heat_wait while another command is pending")
        self._start_pending("heat_wait", self._now + float(seconds), host=False, heat=True)

    # --- executing one command -------------------------------------------------------------------------------------------

    def _set_target(self, heater: str, value: float) -> None:
        self._targets[heater] = float(value)
        if value and value > 0:
            self._watch[heater] = self._now + self.heating_watch_s
        else:
            self._watch.pop(heater, None)

    def _execute(self, body: str) -> None:
        match = _WORD.match(body)
        if not match:
            self._emit(f'echo:Unknown command: "{body.split()[0]}"')
            self._emit(self._ok())
            return
        letter, number, rest = match.group(1).upper(), float(match.group(2)), match.group(3)
        params = {k.upper(): float(v) for k, v in _PARAM.findall(rest)}
        code = int(number) if number == int(number) else number

        if letter == "G":
            self._execute_g(code, params, body)
        elif letter == "M":
            self._execute_m(code, params, rest, body)
        else:
            self._emit(f'echo:Unknown command: "{body.split()[0]}"')
            self._emit(self._ok())

    def _execute_g(self, code, params, body) -> None:
        if self._old_stopped and code in (0, 1, 2, 3):
            # Marlin 1.0 stopped: moves are refused with the UNPREFIXED stopped line
            # plus ok (bench 2026-12-31), wherever the G-code executes from.
            self._emit("Printer stopped due to errors. Fix the error and use M999 to "
                       "restart. (Temperature is reset. Set it after restarting)")
            self._emit(self._ok())
            return
        if code not in KNOWN_G:
            self._emit(f'echo:Unknown command: "{body.split()[0]}"')
        elif code in (0, 1):
            for axis in "XYZE":
                if axis in params:
                    self._pos[axis] = self._pos[axis] + params[axis] if self._relative else params[axis]
        elif code == 28:
            given = body.split(None, 1)[1] if len(body.split(None, 1)) > 1 else ""
            axes = [a for a in "XYZ" if a in given.upper()] or list("XYZ")
            for axis in axes:
                self._pos[axis] = 0.0
        elif code == 90:
            self._relative = False
        elif code == 91:
            self._relative = True
        elif code == 92:
            for axis in "XYZE":
                if axis in params:
                    self._pos[axis] = params[axis]
        elif code == 4:  # dwell: the slow command a driver test can watch with busy lines
            if "P" in params:
                dwell = params["P"] / 1000.0
            else:
                dwell = params.get("S", 0.0)
            if dwell > 0:
                self._start_pending("dwell", self._now + dwell)
                return
        self._emit(self._ok())

    def _m115_lines(self):
        if self.firmware_1x:
            # Marlin 1.0 Creality board: no Cap: lines at all (bench).
            return ["FIRMWARE_NAME:Marlin V1; Sprinter/grbl mashup for gen6 "
                    "PROTOCOL_VERSION:1.0 MACHINE_TYPE:Example Cartesian Printer EXTRUDER_COUNT:1"]
        lines = [_M115_FIRST_LINE]
        lines += [f"Cap:{name}:{1 if value else 0}" for name, value in self.caps.items()]
        lines.append(_M115_AREA_LINE)
        return lines

    def _execute_m(self, code, params, rest, body) -> None:
        if code == 999:
            # Bench, both boards: Resend: 1 then TWO oks; the second must never
            # complete the next command. In the old stopped state with the cause
            # unfixed the MINTEMP block follows again (bench).
            if self.m999_error:
                self._emit('echo:Unknown command: "M999"')
                self._emit(self._ok())
                self._emit(self._ok())
                return
            self._flush_rx = True   # bench: bytes after M999 in the same write are lost
            self._emit("Resend: 1")
            self._emit(self._ok())
            self._emit(self._ok())
            if self._old_stopped and self.mintemp_fixed:
                self._old_stopped = False   # cause fixed: a drained M999 recovers for good
            elif self._old_stopped and not self.mintemp_fixed:
                for line in OLD_MINTEMP_BLOCK:
                    self._emit(line)
            return
        if code in (0, 1):
            # M0/M1: wait for M108 (prompt on 2.1 when capped); with an S<n> time-out
            # the wait ends by itself with its own ok and NO prompt_end (bench
            # 2026-12-31, 2.1 capture and 1.0 M0 S3). Every new prompt starts with
            # prompt_end, closing any earlier one.
            if self.cap("PROMPT_SUPPORT") is True and not self.firmware_1x:
                self._emit("//action:prompt_end")
                self._emit(f"//action:prompt_begin {rest.strip()}")
                self._emit("//action:prompt_button Continue")
                self._emit("//action:prompt_show")
            timeout_s = params.get("S", 0.0)
            self._start_pending("wait", self._now + timeout_s if timeout_s and timeout_s > 0 else float("inf"))
            return
        if code == 43 and re.search(r"(?<![A-Za-z])W(?![A-Za-z0-9])", rest):
            self._emit("PIN: 0")
            self._start_pending("wait", float("inf"))
            return
        if code == 112:
            if self.firmware_1x:
                self._emit(self._ok())     # Marlin 1.0: M112 answers ok only, no halt (bench)
                return
            if self.cap("EMERGENCY_PARSER") is True:
                self._emit_halt(("Error:Printer halted. kill() called!",))
            else:
                self._emit(f'echo:Unknown command: "{body.split()[0]}"')
                self._emit(self._ok())
            return
        if code == 108 and self.firmware_1x:
            self._emit(self._ok())   # Marlin 1.0: M108 ok without effect (bench b#4)
            return
        if code in (108, 410) and self.cap("EMERGENCY_PARSER") is not True:
            self._emit(f'echo:Unknown command: "{body.split()[0]}"')
            self._emit(self._ok())
            return
        if (code in (20, 21, 23, 24, 25, 27, 524) and self.cap("SDCARD") is not True
                and not (self.firmware_1x and code == 524)):
            # ASSUMPTION (synthetic, not bench-captured): without SDSUPPORT
            # (Cap:SDCARD not 1) the SD codes answer like other unknown
            # commands in this fake, using its existing unknown shape.
            self._emit(f'echo:Unknown command: "{body.split()[0]}"')
            self._emit(self._ok())
            return
        if code == 410:  # quickstop: discard pending work and everything queued
            self._pending = None
            self._busy_at = None
            self._sd_abort_pending = False
            self._queue.clear()
        elif code == 92:
            for axis in "XYZE":
                if axis in params:
                    self._steps[axis] = params[axis]
        if code == 115:
            for line in self._m115_lines():
                self._emit(line)
        elif code == 105:
            self._emit("ok " + self._temperature_line())
            return  # M105's one line already carries the ok; no second ok follows
        elif code == 114:
            self._emit(f"X:{self._pos['X']:.2f} Y:{self._pos['Y']:.2f} Z:{self._pos['Z']:.2f} "
                       f"E:{self._pos['E']:.2f} Count X:{round(self._pos['X'] * self._steps['X'])} "
                       f"Y:{round(self._pos['Y'] * self._steps['Y'])} Z:{round(self._pos['Z'] * self._steps['Z'])}")
        elif code == 119:
            self._emit("Reporting endstop status")
            self._emit("x_min: TRIGGERED")
            self._emit("y_min: TRIGGERED")
            self._emit("z_min: TRIGGERED")
        elif code == 503:
            for line in M503_LINES:
                if line.startswith("echo:  M92 "):
                    line = (f"echo:  M92 X{self._steps['X']:.2f} Y{self._steps['Y']:.2f} "
                            f"Z{self._steps['Z']:.2f} E{self._steps['E']:.2f}")
                self._emit(line)
        elif code == 118:
            # F8: bare text replies bare; M118 E1 <text> replies echo:<text> (capture 3).
            text = rest.strip()
            if text == "E1" or text.startswith("E1 "):
                self._emit(f"echo:{text[2:].strip()}")
            else:
                self._emit(text)
        elif code == 110:
            self._last_line = int(params.get("N", 0))
        elif code == 155:
            if not self.firmware_1x:   # Marlin 1.0: M155 ok without effect (bench b#4)
                seconds = params.get("S", 0.0)
                self._autoreport_s = seconds if seconds and seconds > 0 else 0.0
                self._next_autoreport = self._now + seconds if seconds and seconds > 0 else None
        elif code in (104, 109):
            if "S" in params:
                self._set_target("hotend", params["S"])
            if "B" in params:
                self._set_target("bed", params["B"])
            if code == 109 and params.get("S", 0) and params["S"] > 0:
                self._start_pending("heat_wait", self._watch["hotend"], "hotend", heat=True)
                return
        elif code in (140, 190):
            if "S" in params:
                self._set_target("bed", params["S"])
            if code == 190 and params.get("S", 0) and params["S"] > 0:
                self._start_pending("heat_wait", self._watch["bed"], "bed", heat=True)
                return
        elif code == 21:
            self._emit("echo:SD card ok" if self._sd_present else "echo:SD open failed")
        elif code == 20:
            if not self._sd_present:
                self._emit("echo:SD open failed")
            else:
                self._emit("Begin file list")
                aborted = False
                for index, (name, size, long_name) in enumerate(self.files):
                    # Exact listed name (review N2); a display-only long
                    # name follows the ADR-0007 ``<short> <size> /<long>``
                    # form and is never what M23 accepts for that entry.
                    self._emit(f"{name} {size} /{long_name}" if long_name is not None else f"{name} {size}")
                    if self.m20_hook is not None:
                        self.m20_hook(self, index)
                    if not self._sd_present:
                        # ASSUMPTION (synthetic): pulling the card mid-list
                        # aborts it -- error line, no "End file list".
                        self._emit("echo:SD open failed")
                        aborted = True
                        break
                if not aborted:
                    self._emit("End file list")
        elif code == 23:
            # Exact listed short name only (review N2): no case folding,
            # no quote stripping -- a quoted or wrong-case name simply
            # does not match any listed file.
            name = rest.strip()
            found = next((item for item in self.files if item[0] == name), None) if self._sd_present else None
            if found:
                self._selected = found
                self._print_pos = 0
                self._printing = False
                self._paused = False
                self._emit(f"echo:Selected file: {found[0]}")
            else:
                self._emit("echo:File not found")
        elif code == 24:
            if self._selected is not None and self._sd_present:
                self._printing = True
                self._paused = False
                self._emit("//action:resume")
            else:
                self._emit("echo:No SD file selected")
        elif code == 25:
            if not self._sd_present:
                # ASSUMPTION (synthetic no-card shape, review N3).
                self._emit("echo:SD open failed")
            elif self._selected is not None:
                self._emit("//action:pause")
            self._printing = False
            if self._selected is not None and self._sd_present:
                self._paused = True
        elif code == 524:
            if self.firmware_1x:
                pass   # Marlin 1.0: M524 ok without effect, no abort (bench b#4)
            elif not self.m524_supported:
                # ASSUMPTION (synthetic): older firmware without M524
                # answers with this fake's unknown-command shape plus ok,
                # and the print keeps running (ADR-0007 honest report).
                self._emit(f'echo:Unknown command: "{body.split()[0]}"')
            elif not self._sd_present:
                # ASSUMPTION (synthetic no-card shape, review N3).
                self._emit("echo:SD open failed")
                self._printing = False
                self._print_pos = 0
            else:
                self._printing = False
                self._paused = False
                self._print_pos = 0
                self._selected = None        # Marlin closes the file (abortFilePrintNow)
        elif code == 27:
            if "S" in params:
                seconds = params["S"]
                self._sd_autoreport_s = seconds if seconds and seconds > 0 else 0.0
                self._next_sd_report = self._now + seconds if seconds and seconds > 0 else None
                self._emit(self._ok())
                return
            if not self._sd_present:
                # A removed card ends the job (remove_card cleared it):
                # never report progress for a card that is gone (N3).
                self._emit("Not SD printing")
            elif self._printing and self._selected is not None:
                self._emit(f"SD printing byte {int(self._print_pos)}/{self._selected[1]}")
            elif self._selected is not None and self._print_pos < self._selected[1]:
                self._emit(f"SD printing byte {int(self._print_pos)}/{self._selected[1]}")
            else:
                self._emit("Not SD printing")
        elif code not in KNOWN_M:
            self._emit(f'echo:Unknown command: "{body.split()[0]}"')
        self._emit(self._ok())

    # --- stage C test controls (appended; DECISIONS-C) ---------------------------------------------------

    def emit_halt_block(self, lines) -> None:
        """Emit a full halt block now (the heating watch / M112 paths already use _emit_halt)."""
        self._emit_halt(tuple(lines))

    def start_print_at_board(self, short_name: str | None = None) -> None:
        """Start printing a card file as if the user had started it at the printer's display,
        before any host connects: the file is selected and printing, nothing is emitted."""
        entry = next((f for f in self.files if short_name is None or f[0] == short_name), None)
        if entry is None:
            raise RuntimeError("start_print_at_board: no such file on the fake card")
        self._selected = (entry[0], entry[1])
        self._printing = True
        self._paused = False
        self._print_pos = entry[1] / 2.0


class BlockingFakeMarlin(FakeMarlin):
    """A fake whose readline() blocks on an empty buffer until
    release_readline() -- for the reader join-timeout / wedged-reaper
    lifecycle case (ADR-0007 Tests, review N4)."""

    def __init__(self, *args, **kwargs):
        kwargs.setdefault("block_readline", True)
        super().__init__(*args, **kwargs)


class RaisingFakeMarlin(FakeMarlin):
    """A fake whose read()/readline() raise -- for the reader read-error
    case (ADR-0007 Tests, review N4)."""

    def __init__(self, *args, **kwargs):
        kwargs.setdefault("read_error", SerialException("device disconnected"))
        super().__init__(*args, **kwargs)
