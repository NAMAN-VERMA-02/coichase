import json
import secrets
import sqlite3
from datetime import datetime, timedelta

from .vendors import REQ_FIELDS

SCHEMA = f"""
CREATE TABLE IF NOT EXISTS vendors (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    email TEXT NOT NULL,
    token TEXT NOT NULL UNIQUE,
    {", ".join(f"req_{f} INTEGER" for f in REQ_FIELDS)},
    last_reminded TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS certificates (
    id INTEGER PRIMARY KEY,
    vendor_id INTEGER NOT NULL REFERENCES vendors(id),
    data TEXT NOT NULL,
    source TEXT NOT NULL,
    file_name TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS uploads (
    file_name TEXT PRIMARY KEY,
    vendor_id INTEGER NOT NULL,
    gaps TEXT,
    source TEXT NOT NULL,
    created_at TEXT NOT NULL
);
"""


def connect(path):
    conn = sqlite3.connect(path, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    have = {row["name"] for row in conn.execute("PRAGMA table_info(vendors)")}
    for column in [f"req_{f} INTEGER" for f in REQ_FIELDS] + ["last_reminded TEXT"]:  # older databases
        if column.split()[0] not in have:
            conn.execute(f"ALTER TABLE vendors ADD COLUMN {column}")
    return conn


def now():
    return datetime.now().isoformat(timespec="seconds")


def add_vendor(conn, name, email, requirements):
    cols = ", ".join(f"req_{f}" for f in REQ_FIELDS)
    marks = ", ".join("?" for _ in REQ_FIELDS)
    with conn:
        cur = conn.execute(
            f"INSERT INTO vendors (name, email, token, {cols}, created_at) VALUES (?, ?, ?, {marks}, ?)",
            [name, email, secrets.token_urlsafe(24)] + [requirements.get(f) for f in REQ_FIELDS] + [now()],
        )
    return cur.lastrowid


def requirements(vendor_row):
    return {f: vendor_row[f"req_{f}"] for f in REQ_FIELDS}


def all_vendors(conn):
    return conn.execute("SELECT * FROM vendors ORDER BY name COLLATE NOCASE").fetchall()


def vendor_by_id(conn, vendor_id):
    return conn.execute("SELECT * FROM vendors WHERE id = ?", (vendor_id,)).fetchone()


def email_taken(conn, email, except_id=None):
    """The other vendor already using this email, or None."""
    return conn.execute("SELECT * FROM vendors WHERE email = ? AND id IS NOT ?", (email, except_id)).fetchone()


def vendor_by_email(conn, email):
    return conn.execute("SELECT * FROM vendors WHERE email = ?", (email,)).fetchone()


def vendor_by_token(conn, token):
    return conn.execute("SELECT * FROM vendors WHERE token = ?", (token,)).fetchone()


def save_certificate(conn, vendor_id, data, source, file_name=None):
    with conn:
        conn.execute(
            "INSERT INTO certificates (vendor_id, data, source, file_name, created_at) VALUES (?, ?, ?, ?, ?)",
            (vendor_id, json.dumps(data), source, file_name, now()),
        )


def add_upload(conn, file_name, vendor_id, gaps, source):
    """gaps: what couldn't be read from the file; source: where it came from. Kept here, not in the form,
    so the vendor can't change them."""
    with conn:
        conn.execute("INSERT INTO uploads (file_name, vendor_id, gaps, source, created_at) VALUES (?, ?, ?, ?, ?)",
                     (file_name, vendor_id, json.dumps(gaps), source, now()))


def upload_row(conn, file_name, vendor_id):
    return conn.execute("SELECT * FROM uploads WHERE file_name = ? AND vendor_id = ?", (file_name, vendor_id)).fetchone()


def uploads_today(conn, vendor_id, day):
    return conn.execute("SELECT COUNT(*) FROM uploads WHERE vendor_id = ? AND created_at LIKE ?",
                        (vendor_id, f"{day.isoformat()}%")).fetchone()[0]


def cleanup_uploads(conn, uploads_dir, at):
    """Delete uploaded files more than 24 hours old (a saved file is already gone). Returns how many.

    The upload rows hold no certificate data, only what couldn't be read; they're kept 30 days for the
    daily upload cap and for a review form left open past the 24 hours."""
    cutoff = at - timedelta(hours=24)
    deleted = 0
    for path in uploads_dir.iterdir():
        if datetime.fromtimestamp(path.stat().st_mtime) < cutoff:
            path.unlink(missing_ok=True)
            deleted += 1
    with conn:
        conn.execute("DELETE FROM uploads WHERE created_at < ?", ((at - timedelta(days=30)).isoformat(),))
    return deleted


def mark_checked(conn, certificate_id):
    """The owner checked a partly read certificate by hand."""
    row = conn.execute("SELECT data FROM certificates WHERE id = ?", (certificate_id,)).fetchone()
    data = json.loads(row["data"])
    data.pop("partly_read", None)
    with conn:
        conn.execute("UPDATE certificates SET data = ? WHERE id = ?", (json.dumps(data), certificate_id))


def latest_certificate(conn, vendor_id):
    row = conn.execute(
        "SELECT * FROM certificates WHERE vendor_id = ? ORDER BY id DESC LIMIT 1", (vendor_id,)
    ).fetchone()
    return (json.loads(row["data"]), row) if row else (None, None)


def update_vendor(conn, vendor_id, name, email, requirements):
    sets = ", ".join(f"req_{f} = ?" for f in REQ_FIELDS)
    with conn:
        conn.execute(f"UPDATE vendors SET name = ?, email = ?, {sets} WHERE id = ?",
                     [name, email] + [requirements.get(f) for f in REQ_FIELDS] + [vendor_id])


def set_reminded(conn, vendor_id, day):
    with conn:
        conn.execute("UPDATE vendors SET last_reminded = ? WHERE id = ?", (day.isoformat(), vendor_id))


def new_token(conn, vendor_id):
    with conn:
        conn.execute("UPDATE vendors SET token = ? WHERE id = ?", (secrets.token_urlsafe(24), vendor_id))


def delete_vendor(conn, vendor_id):
    with conn:
        conn.execute("DELETE FROM certificates WHERE vendor_id = ?", (vendor_id,))
        conn.execute("DELETE FROM vendors WHERE id = ?", (vendor_id,))
