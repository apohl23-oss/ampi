"""Event, report and announcement methods of the hub -- mixin only, no behaviour here. Logs through ampi.hub (see .common)."""

from __future__ import annotations

import asyncio

from .. import gcode_check
from ..model import PrinterState
from ..object_use import ObjectUse

from .common import log


class _EventsMixin:
    @staticmethod
    async def _file_use(state: PrinterState, data: bytes, filename: str) -> ObjectUse | None:
        """What each object and layer of the print's file takes (a second pass, only after a skip or a cancel)."""
        try:
            return await asyncio.to_thread(gcode_check.object_use, data, filename)
        except Exception as exc:
            log.info("%s: %s: the objects and layers of the file are unknown: %s", state.name, filename, exc)
            return None

    @staticmethod
    def _log_left_out(state: PrinterState, filename: str, skipped: dict[str, int | None],
                      left: dict[int, float]) -> dict[int, float]:
        log.info("%s: %s: objects %s skipped (from layer), share not used per filament %s", state.name, filename,
                 skipped, {index + 1: round(part, 3) for index, part in sorted(left.items())})
        return left

    @staticmethod
    def _log_printed(state: PrinterState, filename: str, end_layer: int,
                     printed: dict[int, float]) -> dict[int, float]:
        log.info("%s: %s: stopped at layer %s, share used per filament %s", state.name, filename, end_layer,
                 {index + 1: round(part, 3) for index, part in sorted(printed.items())})
        return printed
