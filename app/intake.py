"""Read a saved email (.eml): who sent it, and the certificate files attached. Nothing is fetched or sent."""
import email
from email import policy
from email.utils import parseaddr

from .extract import detect_kind


def read_eml(raw: bytes):
    """Return (sender email in lower case, [(file bytes, kind)]) for attachments that are a PDF or a photo,
    including ones inside a forwarded email."""
    message = email.message_from_bytes(raw, policy=policy.default)
    sender = parseaddr(str(message.get("From", "")))[1].strip().lower()
    files = []
    for part in message.walk():
        if part.is_multipart():
            continue
        data = part.get_payload(decode=True)
        kind = detect_kind(data) if isinstance(data, bytes) else None
        if kind:
            files.append((data, kind))
    return sender, files
