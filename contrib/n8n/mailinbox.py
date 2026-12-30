"""A small local mail inbox for the order demo (Python standard library only).

It speaks just enough SMTP to receive mail without accounts, stores every message as .eml and hands mail for the
order address to an n8n webhook. Replies n8n sends land here too, so both sides of the conversation can be shown.
In production n8n reads the shop's real mailbox (IMAP trigger) instead.

Settings: the file named by AMPI_N8N_MAIL_CONFIG, else ~/.config/ampi-n8n/mail.json (see mail.example.json)."""

from __future__ import annotations

import asyncio
import email
import email.policy
import json
import logging
import os
import re
import time
import urllib.request
from pathlib import Path

log = logging.getLogger("ampi-n8n-mail")
CONFIG = Path(os.environ.get("AMPI_N8N_MAIL_CONFIG") or Path.home() / ".config/ampi-n8n/mail.json")
MAX_SIZE = 2 * 1024 * 1024


def load_config() -> dict:
    return json.loads(CONFIG.read_text(encoding="utf-8"))


def plain_text(msg: email.message.EmailMessage) -> str:
    part = msg.get_body(preferencelist=("plain", "html"))
    if part is None:
        return ""
    text = part.get_content()
    if part.get_content_type() == "text/html":
        text = re.sub(r"<[^>]+>", " ", text)
    return text.strip()


def forward(cfg: dict, raw: bytes, path: Path) -> None:
    msg = email.message_from_bytes(raw, policy=email.policy.default)
    to = ", ".join(str(a) for a in (msg.get_all("To") or []))
    if cfg["order_address"].lower() not in to.lower():
        log.info("stored %s (not for the order address)", path.name)
        return
    payload = {"from": str(msg.get("From", "")), "to": to, "subject": str(msg.get("Subject", "")),
               "message_id": str(msg.get("Message-ID", "")), "date": str(msg.get("Date", "")),
               "text": plain_text(msg), "file": path.name}
    req = urllib.request.Request(cfg["webhook"], data=json.dumps(payload).encode("utf-8"),
                                 headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=600) as resp:
            log.info("handed %s to n8n: HTTP %s", path.name, resp.status)
    except Exception as exc:
        log.warning("n8n did not take %s: %s", path.name, exc)


class Session:
    def __init__(self, cfg: dict, reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        self.cfg, self.reader, self.writer = cfg, reader, writer
        self.sender, self.rcpts = "", []

    async def send(self, line: str) -> None:
        self.writer.write((line + "\r\n").encode())
        await self.writer.drain()

    async def run(self) -> None:
        await self.send("220 ampi-inbox ESMTP")
        while True:
            line = await self.reader.readline()
            if not line:
                return
            cmd = line.decode("utf-8", "replace").strip()
            verb = cmd.split(" ", 1)[0].upper()
            if verb in ("EHLO", "HELO"):
                await self.send("250-ampi-inbox" if verb == "EHLO" else "250 ampi-inbox")
                if verb == "EHLO":
                    await self.send("250-8BITMIME")
                    await self.send(f"250 SIZE {MAX_SIZE}")
            elif verb == "MAIL":
                self.sender, self.rcpts = cmd[10:].strip(), []
                await self.send("250 OK")
            elif verb == "RCPT":
                if len(self.rcpts) >= 10:
                    await self.send("452 too many recipients")
                else:
                    self.rcpts.append(cmd[8:].strip())
                    await self.send("250 OK")
            elif verb == "DATA":
                if not self.rcpts:
                    await self.send("503 need RCPT first")
                    continue
                await self.send("354 End data with <CR><LF>.<CR><LF>")
                await self.data()
            elif verb == "RSET":
                self.sender, self.rcpts = "", []
                await self.send("250 OK")
            elif verb == "NOOP":
                await self.send("250 OK")
            elif verb == "QUIT":
                await self.send("221 bye")
                return
            else:
                await self.send("502 command not implemented")

    async def data(self) -> None:
        lines, size = [], 0
        while True:
            line = await self.reader.readline()
            if not line or line in (b".\r\n", b".\n"):
                break
            if line.startswith(b".."):
                line = line[1:]
            size += len(line)
            if size <= MAX_SIZE:
                lines.append(line)
        if size > MAX_SIZE:
            await self.send("552 message too large")
            return
        raw = b"".join(lines)
        folder = Path(self.cfg["folder"]).expanduser()
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"{time.strftime('%Y%m%d-%H%M%S')}-{len(list(folder.iterdir())):04d}.eml"
        path.write_bytes(raw)
        await self.send("250 OK: queued")
        asyncio.get_running_loop().run_in_executor(None, forward, self.cfg, raw, path)


async def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    cfg = load_config()

    async def client(reader, writer):
        try:
            await asyncio.wait_for(Session(cfg, reader, writer).run(), timeout=120)
        except Exception as exc:
            log.info("session ended: %s", exc)
        finally:
            writer.close()

    servers = [await asyncio.start_server(client, host, int(cfg["port"])) for host in cfg["hosts"]]
    log.info("listening on %s port %s", ", ".join(cfg["hosts"]), cfg["port"])
    await asyncio.gather(*(s.serve_forever() for s in servers))


if __name__ == "__main__":
    asyncio.run(main())
