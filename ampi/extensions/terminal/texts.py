"""English source texts for every terminal reason key (safety.* and terminal.*).

The service and the drivers produce only keys; this module is the one place that maps
each key to its text. Routes translate at answer time with tr_marked(), so the German
catalogue in ampi/locales/de.json carries the translations.
"""

from __future__ import annotations

from ...i18n import N_, tr_marked


REASON_TEXTS: dict[str, str] = {
    'safety.capital_n_1x':
        N_(
            'A capital N is read as a line number by this firmware; lowercase n is '
            'suggested in message text.'),
    'safety.card_write_stream': N_('Writing a file to the card through the console is refused.'),
    'safety.checksum_mismatch': N_('The line checksum does not match; the line is refused.'),
    'safety.continues_waiting_job':
        N_(
            'This command continues a job waiting for the user, but no job is '
            'waiting in that way.'),
    'safety.credentials_refused': N_('Sending Wi-Fi credentials through the console is refused.'),
    'safety.emergency_no_parser':
        N_(
            'This firmware has no emergency stop parser; M112 may not stop motion '
            'immediately.'),
    'safety.emergency_parser_ok': N_('This firmware understands the emergency stop even during motion.'),
    'safety.emergency_unconfirmed': N_('The emergency stop was sent but not confirmed by the firmware.'),
    'safety.emulation_change': N_('This changes the firmware emulation mode.'),
    'safety.firmware_restart_halted':
        N_(
            'A firmware restart needs caution in the halted state; the firmware may '
            'refuse it.'),
    'safety.firmware_restart_idle': N_('A firmware restart needs caution while idle.'),
    'safety.firmware_restart_paused': N_('A firmware restart is not allowed while paused.'),
    'safety.firmware_restart_printing': N_('A firmware restart is not allowed while printing.'),
    'safety.firmware_restart_stopped': N_('A firmware restart is not allowed in the stopped state.'),
    'safety.g29_stores_settings': N_('G29 may store the mesh in the firmware settings on this printer.'),
    'safety.heat_halted': N_('Heating needs caution in the halted state; the firmware may refuse it.'),
    'safety.heat_idle': N_('Heating needs caution while idle.'),
    'safety.heat_paused': N_('Heating is not allowed while paused.'),
    'safety.heat_printing': N_('Heating is not allowed while printing.'),
    'safety.heat_stopped': N_('Heating is not allowed in the stopped state.'),
    'safety.homing_disables_leveling': N_('Homing disables the current bed leveling until it is switched on again.'),
    'safety.klipper_restart':
        N_('This restarts Klipper: the printer is not ready for a few seconds, and a running print would end.'),
    'safety.klipper_save_config':
        N_(
            'SAVE_CONFIG writes the settings into printer.cfg and restarts Klipper: the printer is not ready '
            'for a few seconds, and a running print would end.'),
    'safety.line_number': N_('Line numbers are not sent to the printer; please remove the number.'),
    'safety.line_too_long': N_('This line is longer than the connection allows.'),
    'safety.live_tune_halted': N_('Live tuning needs caution in the halted state; the firmware may refuse it.'),
    'safety.live_tune_paused': N_('Live tuning is not allowed while paused.'),
    'safety.live_tune_printing': N_('Live tuning is not allowed while printing.'),
    'safety.live_tune_stopped': N_('Live tuning is not allowed in the stopped state.'),
    'safety.locked_or_stale': N_('The printer is locked or its state is stale; the command was refused.'),
    'safety.m501_loads_stored': N_('M501 loads the stored settings and replaces the current settings.'),
    'safety.m501_no_stored_settings':
        N_(
            'No stored settings are known; M501 would reset the settings to the '
            'firmware defaults.'),
    'safety.m501_unknown_settings':
        N_(
            'It is unknown whether stored settings exist; M501 would replace the '
            'current settings.'),
    'safety.m502_ram_only': N_('M502 only changes the settings in RAM until they are stored.'),
    'safety.m999_restart': N_('M999 restarts the firmware and expects an extra acknowledgement.'),
    'safety.macro_file': N_('This runs a macro file; its contents are not checked line by line.'),
    'safety.macro_shadowed': N_('A macro with this name would run instead of the built-in command.'),
    'safety.motion_halted': N_('Motion needs caution in the halted state; the firmware may refuse it.'),
    'safety.motion_idle': N_('Motion needs caution while idle.'),
    'safety.motion_paused': N_('Motion is not allowed while paused.'),
    'safety.motion_printing': N_('Motion is not allowed while printing.'),
    'safety.motion_stopped': N_('Motion is not allowed in the stopped state.'),
    'safety.non_ascii': N_('This line contains characters the printer cannot receive.'),
    'safety.offline': N_('The printer is offline; only an emergency stop is attempted.'),
    'safety.ok': N_('The command is allowed.'),
    'safety.paste_printing': N_('Several lines cannot be sent while printing or paused.'),
    'safety.paste_too_large': N_('This text is too large: at most 200 lines and 16384 characters are accepted.'),
    'safety.persistent_write_halted':
        N_(
            'Saving settings persistently needs caution in the halted state; the '
            'firmware may refuse it.'),
    'safety.persistent_write_idle': N_('Saving settings persistently needs caution while idle.'),
    'safety.persistent_write_paused': N_('Saving settings persistently is not allowed while paused.'),
    'safety.persistent_write_printing': N_('Saving settings persistently is not allowed while printing.'),
    'safety.persistent_write_stopped': N_('Saving settings persistently is not allowed in the stopped state.'),
    'safety.probe_level_halted':
        N_(
            'Probing or levelling needs caution in the halted state; the firmware '
            'may refuse it.'),
    'safety.probe_level_idle': N_('Probing or levelling needs caution while idle.'),
    'safety.probe_level_paused': N_('Probing or levelling is not allowed while paused.'),
    'safety.probe_level_printing': N_('Probing or levelling is not allowed while printing.'),
    'safety.probe_level_stopped': N_('Probing or levelling is not allowed in the stopped state.'),
    'safety.ram_write_halted':
        N_(
            'Changing settings in RAM needs caution in the halted state; the '
            'firmware may refuse it.'),
    'safety.ram_write_idle': N_('Changing settings in RAM needs caution while idle.'),
    'safety.ram_write_paused': N_('Changing settings in RAM is not allowed while paused.'),
    'safety.ram_write_printing': N_('Changing settings in RAM is not allowed while printing.'),
    'safety.ram_write_stopped': N_('Changing settings in RAM is not allowed in the stopped state.'),
    'safety.rrf_m501_file': N_('M501 loads the settings of the RepRapFirmware settings file.'),
    'safety.sd_file_halted':
        N_(
            'Using files on the card needs caution in the halted state; the '
            'firmware may refuse it.'),
    'safety.sd_file_idle': N_('Using files on the card needs caution while idle.'),
    'safety.sd_file_paused': N_('Using files on the card is not allowed while paused.'),
    'safety.sd_file_printing': N_('Using files on the card is not allowed while printing.'),
    'safety.sd_file_stopped': N_('Using files on the card is not allowed in the stopped state.'),
    'safety.sd_list_printing': N_('Listing the card is refused while printing or paused.'),
    'safety.second_command': N_('This line contains a second command; only single commands are sent.'),
    'safety.shell_refused': N_('Shell commands are refused.'),
    'safety.simulation': N_('This simulated printer does not apply the settings.'),
    'safety.system_file': N_('This runs a system file; its contents are not checked line by line.'),
    'safety.unbalanced_quote': N_('This line has an unbalanced quote.'),
    'safety.unknown_command_idle': N_('AMPI does not know what this command does; please confirm before sending.'),
    'safety.unknown_command_printing':
        N_(
            'AMPI does not know this command and refuses it while the printer is '
            'not idle.'),
    'safety.unknown_family': N_('This printer family has no terminal.'),
    'safety.unparsed_param': N_('Part of this command could not be parsed; the unchanged text is not sent.'),
    'safety.valueless_write': N_('This write is missing its value and would be unsafe.'),
    'terminal.aborted': N_('The command was aborted.'),
    'terminal.busy': N_('The printer is busy with another terminal command.'),
    'terminal.command_error': N_('The firmware reported an error for this command.'),
    'terminal.disconnected': N_('The printer disconnected while the command was running.'),
    'terminal.emergency_not_sent': N_('The emergency stop was not sent because the connection was busy.'),
    'terminal.error': N_('The command failed.'),
    'terminal.halted': N_('The firmware is halted.'),
    'terminal.invalid_line': N_('The line is invalid for this connection.'),
    'terminal.macros_unavailable': N_('The macro list of this printer could not be loaded.'),
    'terminal.not_recorded': N_('Traffic while the terminal extension was off was not recorded.'),
    'terminal.quarantined':
        N_(
            'A previous command was not confirmed and the terminal is quarantined '
            'until the reply is proven.'),
    'terminal.rate_limited': N_('Too many terminal commands in the last minute; please wait a moment.'),
    'terminal.recovery_uncertain': N_('The reply could not be recovered with certainty after reconnecting.'),
    'terminal.reply_truncated': N_('The reply was truncated because it was too long.'),
    'terminal.settings_backup_unsupported': N_('A settings backup is only available for Marlin printers.'),
    'terminal.settings_unavailable': N_('The settings folder is not available for this printer.'),
    'terminal.state_changed': N_('The printer state changed before the command could be sent.'),
    'terminal.stopped_state': N_('The firmware is in its stopped state.'),
    'terminal.timeout': N_('The firmware did not answer in time.'),
    'terminal.unavailable': N_('No terminal is available for this printer.'),
}


def reason_text(key: str, params=()) -> str:
    """The translated reason for a key, or the key itself when no text is mapped."""
    text = REASON_TEXTS.get(key or "")
    if text is None:
        return key or ""
    return tr_marked(text, **dict(params))
