"""Sends one test order to the local demo inbox (mailinbox.py), which hands it to the n8n workflow.

python3 send_order.py NUMBER "TEXT" COLOUR [COUNT]        e.g.  python3 send_order.py 2026-0001 "AMPI" Lila

The mail is German, as the workflow's prompts are. Only example addresses (example.com, druckerei.example) are used,
and nothing leaves the computer: the inbox stores every message. AMPI_N8N_SMTP sets the inbox (default 127.0.0.1:2525)."""
import os
import smtplib
import sys
from email.message import EmailMessage

number, text, colour = sys.argv[1], sys.argv[2], sys.argv[3]
count = int(sys.argv[4]) if len(sys.argv) > 4 else 1
host, _, port = (os.environ.get("AMPI_N8N_SMTP") or "127.0.0.1:2525").partition(":")
words = {1: "ein Stück", 2: "zwei Stück", 3: "drei Stück"}

msg = EmailMessage()
msg["From"] = "Max Beispiel <max.beispiel@example.com>"
msg["To"] = "Druckerei <bestellung@druckerei.example>"
msg["Subject"] = f"Bestellung {number}: Namensschild"
msg.set_content(f"""Hallo,

ich hätte gern ein Namensschild mit dem Text {text} in {colour}, aus PLA, {words.get(count, f"{count} Stück")}.

Viele Grüße
Max Beispiel
""")
with smtplib.SMTP(host, int(port or 2525), timeout=20) as smtp:
    smtp.send_message(msg)
print("sent:", msg["Subject"])
