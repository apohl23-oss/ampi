# Security policy

AMPI controls 3D printers: heaters, motors and print jobs. A security problem in it can damage a printer or start a
fire, so reports are welcome and handled first.

## Reporting a vulnerability

Please **do not open a public issue**. Report it privately on GitHub:
[Security → Report a vulnerability](https://github.com/apohl23-oss/ampi/security/advisories/new).

Helpful to include:

- the AMPI version (shown under **Settings**, or `ampi --version`) and how it runs (installer, pipx, Docker, source),
- what an attacker needs (same computer, same network, a monitoring token, the internet through Tailscale Funnel …),
- the steps to reproduce it and what happens.

AMPI is maintained by one person in their spare time. You get an answer within a week, usually sooner. A fix ships
as a new release as soon as it is ready; the release notes name the problem once the release is out. Credit in the
notes if you want it.

## Supported versions

Only the latest release gets security fixes. AMPI shows a new version in its update bar and installs it with one
click, so please update before you report.

## Security model in short

- **Local first.** AMPI listens on `127.0.0.1` unless you choose a network address; on a network it always creates an
  access token. Do not forward its port on your router – use Tailscale or a VPN.
- **Three tokens.** The access token can do everything, the monitoring token only watches, the MCP token only reaches
  `/mcp`. Through Tailscale Funnel only `/mcp` is reachable, and only with a token. An AI client can read, and
  control only by proposals that a person confirms in AMPI. Wrong tokens slow the client down (a growing wait after
  five different ones), and a browser session lasts 30 days after the last visit.
- **No foreign web pages.** The WebSocket, `/mcp` and every request that changes something are refused when they come
  from another web site open in the same browser.
- **Secrets stay local.** Tokens, printer access codes and API keys live in `config.json` in the data folder
  (readable for its owner only on Linux and macOS) and never leave the API unmasked. Printer reports and the
  diagnosis leave out addresses and access codes. A backup downloaded in the web UI holds none of them; a backup
  written by `ampi backup` (and the automatic ones before updates and restores) holds all of them and is readable
  for its owner only.

Out of scope: the printers' own firmware and network protocols (report those to the printer's maker), and third-party
services AMPI talks to.

## Verifying a download

Every release lists the SHA-256 of each file in `SHA256SUMS`. Release files and the Docker image also carry a signed
build provenance that proves they were built by this repository's release workflow from the tagged source:

```
gh attestation verify AMPI-Setup-<version>.exe -R apohl23-oss/ampi
gh attestation verify oci://ghcr.io/apohl23-oss/ampi:<version> -R apohl23-oss/ampi
```
