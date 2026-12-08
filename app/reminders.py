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


def reminded_recently(vendor, today, every_days):
    """The day this vendor was last reminded if it was under every_days ago, else None."""
    last = date.fromisoformat(vendor["last_reminded"]) if vendor["last_reminded"] else None
    return last if last and (today - last).days < every_days else None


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


def write_reminders(conn, outbox, today, base_url, from_addr, every_days):
    """One file per vendor that isn't green and wasn't reminded in the last every_days days.

    Returns (files written, vendors skipped because they were reminded recently)."""
    outbox = Path(outbox)
    outbox.mkdir(parents=True, exist_ok=True)
    written, skipped = [], 0
    for vendor in db.all_vendors(conn):
        cert, _ = db.latest_certificate(conn, vendor["id"])
        status, reasons = check(vendor["name"], db.requirements(vendor), cert, today, audience="vendor")
        if status == GREEN:
            continue
        if reminded_recently(vendor, today, every_days):
            skipped += 1
            continue
        msg = EmailMessage()
        msg["From"] = from_addr
        msg["To"] = vendor["email"]
        msg["Subject"] = SUBJECT
        msg.set_content(reminder_text(vendor, reasons, base_url))
        path = outbox / f"{today.isoformat()}_vendor{vendor['id']}.eml"
        path.write_bytes(bytes(msg))
        db.set_reminded(conn, vendor["id"], today)
        written.append(path)
    return written, skipped


def settings():
    return {
        "outbox": os.environ.get("COICHASE_OUTBOX", "outbox"),
        "base_url": os.environ.get("COICHASE_BASE_URL", "http://127.0.0.1:8000"),
        "from_addr": os.environ.get("COICHASE_FROM", "insurance@your-company.example"),
        "every_days": int(os.environ.get("COICHASE_REMIND_EVERY_DAYS", "7")),
    }


if __name__ == "__main__":
    s = settings()
    conn = db.connect(os.environ.get("COICHASE_DB", "data/coichase.db"))
    paths, skipped = write_reminders(conn, s["outbox"], date.today(), s["base_url"], s["from_addr"], s["every_days"])
    print(f"Wrote {len(paths)} reminder(s) to {s['outbox']}/ (not sent). "
          f"Skipped {skipped} reminded in the last {s['every_days']} days.")
