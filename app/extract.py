"""Read a certificate file (photo, screenshot or PDF) into the certificate fields."""
import base64
import io
import json
import os
from datetime import date

import pdfplumber
from PIL import Image, ImageOps

from .checks import BOOL_FIELDS, CERT_FIELDS, COVERAGES, LIMIT_FIELDS

MODEL = "claude-sonnet-5-5"
MAX_BYTES = 10 * 1024 * 1024
MAX_PDF_PAGES = 10
MAX_IMAGE_SIDE = 2000

PROMPT = """This is a US certificate of liability insurance (usually an ACORD 25 form).
Copy the values printed on it into the JSON fields.

- gl = commercial general liability (limits: each occurrence, general aggregate)
- auto = automobile liability (limit: combined single limit)
- umb = umbrella or excess liability (limit: each occurrence)
- wc = workers compensation and employers' liability (limit: E.L. each accident)
- insurer: the insurer named for that row's INSR LTR letter.
- insured_name: the insured business name only, without address.
- producer_name, producer_email, producer_phone: the insurance agency in the PRODUCER box (name only, no address).
- addl_insd: true only if that row's ADDL INSD box is marked (Y or X).
- subr_wvd: true only if that row's SUBR WVD box is marked (Y or X), or the Description of Operations says
  a waiver of subrogation applies to that coverage.
- primary_noncontributory: true only if the Description of Operations (or remarks) says the insurance is
  primary and non-contributory.
- Dates as YYYY-MM-DD (two-digit years are 20xx). Limits in whole dollars (1,000,000 -> 1000000).
- Use "" for text and 0 for limits when the box is blank, unreadable, or holds a placeholder or
  instruction instead of a real value (for example "Policy Number", "Enter Effective Date", "TBD",
  "xx/xx/xx", "Required", "Insurance Company Name", "Name of Vendor"). Never guess.
- unreadable: "" if you could read the whole certificate. Otherwise a few words on what you couldn't read and
  why (for example "bottom half blurry", "page 2 cut off", "limits column covered by a stamp")."""
# Not a certificate field: how well the file could be read.
READ_FIELDS = CERT_FIELDS + ["unreadable"]


def output_schema():
    kinds = {f: "integer" for f in LIMIT_FIELDS} | {f: "boolean" for f in BOOL_FIELDS}
    props = {f: {"type": kinds.get(f, "string")} for f in READ_FIELDS}
    return {"type": "object", "properties": props, "required": READ_FIELDS, "additionalProperties": False}


class ExtractionError(Exception):
    pass


def detect_kind(data: bytes):
    """Trust the file's first bytes, not its name or the browser's content type."""
    if data.startswith(b"%PDF-"):
        return "pdf"
    if data.startswith(b"\xff\xd8\xff"):
        return "jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if data[4:8] == b"ftyp" and data[8:12] in (b"heic", b"heix", b"mif1", b"msf1", b"heim", b"heis"):
        return "heic"
    return None


def clean(raw):
    """Turn the model's JSON into certificate fields: blanks become None, bad dates are dropped."""
    out = {}
    for field in READ_FIELDS:
        value = raw.get(field)
        if field in BOOL_FIELDS:
            out[field] = value is True
        elif field in LIMIT_FIELDS:
            out[field] = value if isinstance(value, int) and value > 0 else None
        elif field.endswith(("_effective", "_expires")):
            try:
                out[field] = date.fromisoformat(value).isoformat() if value else None
            except ValueError:
                out[field] = None
        else:
            out[field] = (value or "").strip() or None
    return out


def read_gaps(fields):
    """What a read left out, in words. Empty when the file was read in full."""
    gaps = []
    if fields.get("unreadable"):
        gaps.append(f"part of the file couldn't be read ({fields['unreadable']})")
    if not fields.get("insured_name"):
        gaps.append("the insured name couldn't be read")
    if not any(fields.get(f"{code}_expires") for code in COVERAGES):
        gaps.append("no policy end date could be read")
    return gaps


def image_block(data: bytes, kind: str):
    if kind == "heic":
        import pillow_heif
        pillow_heif.register_heif_opener()
    img = ImageOps.exif_transpose(Image.open(io.BytesIO(data))).convert("RGB")
    img.thumbnail((MAX_IMAGE_SIDE, MAX_IMAGE_SIDE))
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=90)
    return {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                        "data": base64.b64encode(buf.getvalue()).decode()}}


def pdf_text(data: bytes):
    with pdfplumber.open(io.BytesIO(data)) as pdf:
        if len(pdf.pages) > MAX_PDF_PAGES:
            raise ExtractionError(f"That PDF has {len(pdf.pages)} pages. Please upload just the certificate.")
        return "\n\n".join(page.extract_text(layout=True) or "" for page in pdf.pages)


class ClaudeExtractor:
    """pdf_mode "document": Claude reads the PDF itself (sees the page, works for scans).
    pdf_mode "text": send pdfplumber's text for PDFs that have a text layer (cheaper)."""
    provider = "Anthropic"  # named on the pages, so people know where their file goes

    def __init__(self, client=None, model=MODEL, pdf_mode="document"):
        import anthropic
        self.client = client or anthropic.Anthropic(timeout=120, max_retries=1)  # a vendor is waiting on the page
        self.model = model
        self.pdf_mode = pdf_mode

    def content(self, data: bytes, kind: str):
        if kind != "pdf":
            return [image_block(data, kind)]
        text = pdf_text(data)
        if self.pdf_mode == "text" and len(text.split()) > 100:
            return [{"type": "text", "text": f"Certificate text (from the PDF):\n\n{text}"}]
        return [{"type": "document", "source": {"type": "base64", "media_type": "application/pdf",
                                                "data": base64.b64encode(data).decode()}}]

    def extract(self, data: bytes, kind: str):
        response = self.client.beta.messages.create(
            model=self.model,
            max_tokens=16000,
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
            output_config={"format": {"type": "json_schema", "schema": output_schema()}},
            messages=[{"role": "user", "content": self.content(data, kind) + [{"type": "text", "text": PROMPT}]}],
        )
        if response.stop_reason != "end_turn":
            raise ExtractionError(f"The reader stopped early ({response.stop_reason}).")
        text = next(b.text for b in response.content if b.type == "text")
        return clean(json.loads(text))


class FakeExtractor:
    """Offline stand-in for tests and demos: returns the same fields every time."""

    def __init__(self, fields=None):
        self.fields = fields or {}

    def extract(self, data: bytes, kind: str):
        return clean(self.fields)


def default_extractor():
    if os.environ.get("COICHASE_FAKE_EXTRACTOR"):
        return FakeExtractor()
    if os.environ.get("ANTHROPIC_API_KEY"):
        return ClaudeExtractor(pdf_mode=os.environ.get("COICHASE_PDF_MODE", "document"))
    return None
