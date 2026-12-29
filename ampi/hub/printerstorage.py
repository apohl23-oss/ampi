"""Printer-storage methods of the hub: sending files, the file list and the cache of a printer.

Mixin only, no behaviour here. Logs through ampi.hub (see .common).
"""

from __future__ import annotations

import asyncio
import time
from typing import AsyncIterator

from .. import plugins, policy
from ..i18n import tr
from ..model import ACTIVE
from ..printer_files import (CHECK_EVERY_S, FIRST_CHECK_S, SANE_TIME, file_list, normalize_settings, same_print,
    size_text)
from ..printers import NotSupported, PrinterError

from .common import CheckBlocked, MAX_DELETE, log, no_trial, no_upload, upload_name


class _PrinterStorageMixin:
    async def send_file(self, printer_id: str, filename: str, data: bytes, *, start: bool = True,
                        mapping: dict | None = None, leveling: bool = False, force: bool = False,
                        source: str = "user", flow_cali: bool = False) -> str:
        """Sends a file to the printer and, with start, prints it with the chosen filament → slot mapping.

        The file in hand is checked like before every print start (an error stops the start; only a user may print
        anyway). The mapping goes with the start, never with a plain upload (see FlashForgePrinter._send). flow_cali:
        calibrate the flow at the start, on a printer that can (state.can_flow_cali; elsewhere it is left out)."""
        driver = self.driver(printer_id)
        state = driver.state
        epoch = self._stop_epoch
        if not state.can_upload:
            raise no_upload(state)
        if state.upload_trial and source != "user":
            raise no_trial(state)
        name = upload_name(filename)
        if not data:
            raise ValueError(tr("No file received."))
        if start and (state.status in ACTIVE or state.status == "busy"):
            raise PrinterError(tr("{name}: the printer is busy; nothing was sent.", name=state.name))
        if start:
            policy.check(state, "start_print", lock=self.lock_of(printer_id), now=time.time())
        forced = bool(force) and source == "user"
        flow_cali = bool(flow_cali) and state.can_flow_cali
        report = await self.analyze_printer_file(printer_id, name, data)
        mappings, words, heads = None, [], None
        if name.lower().endswith(".3mf") or driver.remaps_gcode:
            if start:
                mappings, words = await plugins.settle(driver.filament_mapping(report.get("tools") or [], mapping))
                heads = await plugins.settle(driver.mapped_heads(mappings))
                if heads:                  # check the heads this start uses, not those the file would use
                    report = await self.analyze_printer_file(printer_id, name, data, heads=heads)
        elif mapping and any(str(v) != str(int(k) + 1) for k, v in mapping.items() if str(k).isdigit()):
            raise PrinterError(tr("Heads can only be chosen for 3MF files: a plain G-code file prints filament 1 "
                                  "with head 1, filament 2 with head 2 and so on."))
        if start and not forced and report.get("verdict") == "fehler":
            errors = [f["text"] for f in report.get("findings") or [] if f.get("level") == "fehler"]
            raise CheckBlocked(tr("{name}: print not started – the G-code check found errors: {errors}",
                                  name=state.name, errors=" ".join(errors[:3]) or "?"), "gcode_check")
        # What goes out may differ from the file in hand (FlashForge: a 3MF's plate G-code): its name is the one stored
        # and started, and a plate number belongs to the 3MF only
        stored, payload = await asyncio.to_thread(driver.stored_file, name, data, report.get("plate"))
        plate = report.get("plate") if payload is data else None
        name = upload_name(stored)
        together = start and driver.starts_with_upload      # one request sends and starts (FlashForge)
        if together:
            if self._stop_epoch != epoch:
                raise PrinterError(tr("{name}: emergency stop while the file was being checked – it was not started.",
                                      name=state.name))
            await driver.upload_and_start(name, payload, mappings=mappings, leveling=leveling, plate=plate,
                                          flow_cali=flow_cali)
            if self._stop_epoch != epoch:             # the stop came while the file was on its way: undo the start
                try:
                    await driver.cancel()
                except Exception as exc:              # never report a cancel that did not happen
                    log.warning("%s: cancelling %s, started during an emergency stop, failed: %s", state.name, name,
                                exc)
                    raise PrinterError(tr("{name}: emergency stop while the file was being sent – the print it "
                                          "started could not be cancelled ({error}). Stop it on the printer.",
                                          name=state.name, error=exc)) from exc
                raise PrinterError(tr("{name}: emergency stop while the file was being sent – the print it started "
                                      "was cancelled.", name=state.name))
        else:
            await driver.upload(name, payload)
        path = await plugins.settle(driver.upload_path(name))
        if path and state.can_manage_storage:
            self.uploads.add(printer_id, path)
        if start and not together and self._stop_epoch != epoch:
            raise PrinterError(tr("{name}: emergency stop while the file was being sent – it was not started.",
                                  name=state.name))
        if start:
            if not together:
                await driver.start_print(name, mappings=mappings, leveling=leveling, plate=plate,
                                         flow_cali=flow_cali)
            self._note_heads(printer_id, name, heads)
            description = tr("{name}: send “{file}” and start the print", name=state.name, file=name)
            if words:
                description += " (" + ", ".join(words) + ")"
        else:
            description = tr("{name}: send “{file}”", name=state.name, file=name)
        await self._action_event(printer_id, state.name, description, source, forced and start)
        return tr("Done: {action}.", action=description)

    # --- Printer storage ------------------------------------------------
    def storage_settings(self, printer_id: str) -> dict:
        return normalize_settings((self.config.get("storage") or {}).get(printer_id))

    def set_storage_settings(self, printer_id: str, settings: dict) -> dict:
        """Changes how AMPI tidies up one printer's storage (own uploads, age limit of the cache)."""
        self.driver(printer_id)                                   # an unknown printer is an error
        if not isinstance(settings, dict):
            raise ValueError(tr("Invalid storage settings."))
        storage = dict(self.config.get("storage") or {})
        storage[printer_id] = normalize_settings({**self.storage_settings(printer_id), **settings})
        self.config.update({"storage": storage})
        self._storage_checked.pop(printer_id, None)               # a new age limit is looked at soon
        return self.storage_settings(printer_id)

    def _in_use(self, printer_id: str):
        """A test for files the printer may be using now: those of the running print. While a print runs whose file
        AMPI does not know, every file counts as in use."""
        state = self.states.get(printer_id)
        if state is None or not (state.status in ACTIVE or state.status == "busy"):
            return lambda name: False
        current = state.filename
        if not current:
            return lambda name: True
        return lambda name: same_print(name, current)

    async def storage_overview(self, printer_id: str) -> dict:
        """The files in the printer's storage folders with their sizes, which of them AMPI sent and which the running
        print may use."""
        driver = self.driver(printer_id)
        folders = await driver.list_storage()
        in_use, own = self._in_use(printer_id), self.uploads.paths(printer_id)
        for folder in folders:
            folder["files"].sort(key=lambda f: f.get("modified") or 0, reverse=True)
            for f in folder["files"]:
                f["in_use"] = in_use(f["path"])
                f["own"] = f["path"] in own
            folder["total"] = sum(f["size"] for f in folder["files"])
        return {"printer_id": printer_id, "folders": folders, "free_gb": driver.state.disk_free_gb,
                "cache_folder": driver.cache_folder(), "settings": self.storage_settings(printer_id)}

    async def delete_storage(self, printer_id: str, paths: list, source: str = "user") -> list[str]:
        """Deletes chosen files in the printer's storage; never one the running print may use."""
        driver = self.driver(printer_id)
        name = driver.state.name
        paths = list(dict.fromkeys(str(p) for p in (paths or []) if p))
        if not paths:
            raise ValueError(tr("No files chosen."))
        if len(paths) > MAX_DELETE:
            raise ValueError(tr("At most {count} files at once.", count=MAX_DELETE))
        in_use = self._in_use(printer_id)
        busy = [p for p in paths if in_use(p)]
        if busy:
            raise PrinterError(tr("{name}: “{file}” may belong to the running print; nothing was deleted.",
                                  name=name, file=busy[0].rpartition("/")[2]))
        deleted = await driver.delete_storage(paths)
        if deleted:
            await self._action_event(printer_id, name, tr("{name}: delete on the printer: {files}", name=name,
                                                          files=file_list(deleted)), source, False)
        return deleted

    async def storage_file(self, printer_id: str, path: str) -> tuple[str, int | None, AsyncIterator[bytes]]:
        """One file of the printer's storage for a download: its name, its size (None if unknown) and its blocks.
        The path checks and the connection happen here, before the browser gets an answer."""
        blocks = self.driver(printer_id).read_storage(str(path or ""))
        size = await anext(blocks)
        return str(path).rpartition("/")[2], size, blocks

    async def _delete_own_upload(self, printer_id: str, job: str) -> None:
        """After a finished print: deletes the file AMPI sent for it, if that is switched on for the printer. The
        print queue keeps its own copy, so a later copy is sent again."""
        paths = self.uploads.take(printer_id, job)
        driver = self.drivers.get(printer_id)
        if not paths or driver is None or not self.storage_settings(printer_id)["own_uploads"]:
            return
        try:
            deleted = await driver.delete_storage(paths)
            log.info("%s: deleted after its print: %s", driver.state.name, ", ".join(deleted))
        except (PrinterError, NotSupported, OSError) as exc:
            log.warning("%s: %s not deleted after its print: %s", driver.state.name, ", ".join(paths), exc)

    def _storage_tick(self, now: float) -> None:
        """Every few hours, for each printer with an age limit: delete older files in its cache, between prints."""
        for printer_id, state in list(self.states.items()):
            driver = self.drivers.get(printer_id)
            days = self.storage_settings(printer_id)["cache_days"]
            if not days or driver is None or not driver.cache_folder() or not state.can_manage_storage:
                continue
            last = self._storage_checked.setdefault(printer_id, now - CHECK_EVERY_S + FIRST_CHECK_S)
            if (now - last < CHECK_EVERY_S or not state.online or state.status in ACTIVE or state.status == "busy"
                    or printer_id in self._ending or printer_id in self._dispatching):
                continue
            self._storage_checked[printer_id] = now
            asyncio.get_running_loop().create_task(self._tidy_cache(printer_id, days))

    async def _tidy_cache(self, printer_id: str, days: int) -> None:
        """Deletes the files in the printer's cache older than days. A file whose date the printer does not know
        (clock not set) stays, as does one the running print may use."""
        driver = self.drivers.get(printer_id)
        if driver is None:
            return
        name, folder = driver.state.name, driver.cache_folder()
        try:
            listed = await driver.list_storage([folder])
            limit, in_use = time.time() - days * 86400, self._in_use(printer_id)
            old = [f for d in listed for f in d["files"]
                   if f.get("modified") and SANE_TIME < f["modified"] < limit and not in_use(f["path"])]
            deleted = set(await driver.delete_storage([f["path"] for f in old])) if old else set()
        except (PrinterError, NotSupported, OSError) as exc:
            log.warning("%s: old files in the cache not deleted: %s", name, exc)
            return
        if deleted:
            size = sum(f["size"] for f in old if f["path"] in deleted)
            text = tr("{name}: clear out the cache – {count} file(s) older than {days} days, {size}", name=name,
                      count=len(deleted), days=days, size=size_text(size))
            await self._action_event(printer_id, name, text, tr("storage cleanup"), False)
