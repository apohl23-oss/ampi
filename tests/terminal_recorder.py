"""Stands in for the terminal extension in driver tests: a driver hands every terminal line to its terminal_sink
(ADR 0010 §1, ADR 0011); record() installs a sink that keeps them in the extension's own ring log, so tests read
them with recent() and entries as the extension would."""

from ampi.extensions.terminal.log import TerminalLog


class TerminalRecorder(TerminalLog):
    def __call__(self, direction: str, text: str, source: str, command_id: str, at: float) -> None:
        self.append(direction, text, source, command_id, time=at)


def record(driver) -> TerminalRecorder:
    """Installs a recording sink on the driver and returns it (driver.terminal_sink is the same object)."""
    recorder = TerminalRecorder()
    driver.terminal_sink = recorder
    return recorder
