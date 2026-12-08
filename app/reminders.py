"""Write reminder emails as .eml files. Dry run only: nothing is ever sent.

Cron example (daily at 8am):  0 8 * * *  cd /path/to/coichase && .venv/bin/python -m app.reminders
"""
import os
from datetime import date
from email.message import EmailMessage
from pathlib import Path
from urllib.parse import quote

from . import db
from .checks import GREEN, check


SUBJECT = "Please send an updated certificate of insurance"


def reminder_text(vendor, reasons, base_url):
    lines = "\n".join(f"  - {text}" for _, text in reasons)
    return (f"Hi {vendor['name']},\n\n"
            f"We need an up-to-date certificate of insurance from you:\n\n{lines}\n\n"
            f"You can upload it here. A photo from your phone is fine:\n"
            f"{base_url.rstrip('/')}/u/{vendor['token']}\n\n"
            f"Thank you!\n")


def mailto(to, subject, body):
    """A link that opens the owner's own email app with the message already written."""
    return f"mailto:{quote(to, safe='@')}?subject={quote(subject)}&body={quote(body)}"


def write_reminders(conn, outbox, today, base_url, from_addr):
    """One file per vendor that isn't green. Re-running on the same day overwrites, so no duplicates."""
    outbox = Path(outbox)
    outbox.mkdir(parents=True, exist_ok=True)
    written = []
    for vendor in db.all_vendors(conn):
        cert, _ = db.latest_certificate(conn, vendor["id"])
        status, reasons = check(vendor["name"], db.requirements(vendor), cert, today, audience="vendor")
        if status == GREEN:
            continue
        msg = EmailMessage()
        msg["From"] = from_addr
        msg["To"] = vendor["email"]
        msg["Subject"] = SUBJECT
        msg.set_content(reminder_text(vendor, reasons, base_url))
        path = outbox / f"{today.isoformat()}_vendor{vendor['id']}.eml"
        path.write_bytes(bytes(msg))
        written.append(path)
    return written


def settings():
    return {
        "outbox": os.environ.get("COICHASE_OUTBOX", "outbox"),
        "base_url": os.environ.get("COICHASE_BASE_URL", "http://127.0.0.1:8000"),
        "from_addr": os.environ.get("COICHASE_FROM", "insurance@your-company.example"),
    }


if __name__ == "__main__":
    s = settings()
    conn = db.connect(os.environ.get("COICHASE_DB", "data/coichase.db"))
    paths = write_reminders(conn, s["outbox"], date.today(), s["base_url"], s["from_addr"])
    print(f"Wrote {len(paths)} reminder(s) to {s['outbox']}/ (not sent).")
