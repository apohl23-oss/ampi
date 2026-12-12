# Contributing to AMPI

Thank you for helping! The most useful contribution needs no code at all:

## Report your printer

Every printer report makes AMPI work on one more printer – and keeps it working. In AMPI open **Control →
Compatibility report → Download report** (or run `ampi diagnose`) and attach the file to a
[printer report](https://github.com/apohl23-oss/AMPI---Ai-Multi-Printer-Interface/issues/new?template=printer-report.yml).
See [docs/compatibility.md](docs/compatibility.md) for what is confirmed so far.

## Develop

```
python -m venv .venv && .venv/bin/pip install -e ".[test]"     # Windows: .venv\Scripts\pip
python -m pytest
python -m ampi serve --demo --open                            # four simulated printers, no hardware needed
```

- **Source strings are English.** Every new text goes into both catalogs: `ampi/locales/de.json` (server, `tr()`)
  and `ampi/web/i18n/de.json` (web UI, `t()`). The tests fail otherwise.
- **Printer reports as tests.** A report you received goes to `tests/fixtures/printers/<maker>-<model>.json`. If a
  change alters what AMPI makes of a printer, `python -m ampi diagnose --replay tests/fixtures/printers/*.json` shows
  the difference; accept a deliberate change with `--update`.
- **Never test control commands on someone else's printer.** Use `--demo` or your own printer.
- **Keep private data out.** Run `python contrib/check_private.py` before every push. List your own host names and
  similar terms in `.private-words` (ignored by git). The test suite runs the same check.
- **Commits** follow [Conventional Commits](https://www.conventionalcommits.org/): `feat: …`, `fix: …`, `docs: …`.

## Clean room

AMPI is written from scratch. Do not copy code, texts or assets from other printer tools whose licence does not
allow it, and do not use manufacturers' logos or product images.
