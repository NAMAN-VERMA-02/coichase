import json
import logging
import os
import re
import secrets
import threading
import time
from datetime import date, datetime
from pathlib import Path

from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, PlainTextResponse, RedirectResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from . import db
from .checks import ADDL_FIELDS, BOOL_FIELDS, COVERAGES, PRODUCER_FIELDS, SUBR_FIELDS, GREEN, LIMIT_FIELDS, RED, YELLOW, check, money, nice_date
from .intake import read_eml
from .extract import MAX_BYTES, ExtractionError, default_extractor, detect_kind, read_gaps
from .reminders import settings as reminder_settings
from .reminders import SUBJECT, mailto, reminded_recently, reminder_text, write_reminders
from .vendors import COLUMNS, FLAGS, parse_amount, parse_vendor, parse_vendors_csv

HERE = Path(__file__).parent
TOKEN_SHAPE = re.compile(r"^[A-Za-z0-9_-]{20,64}$")
EXTENSIONS = {"pdf": "pdf", "jpeg": "jpg", "png": "png", "heic": "heic"}
STATUS_ORDER = {RED: 0, YELLOW: 1, GREEN: 2}
# "Meets requirements", not "Covered": a certificate is the vendor's claim, not proof the policy is active.
STATUS_WORDS = {RED: "Action needed", YELLOW: "Expiring soon", GREEN: "Meets requirements"}
HAND_CHECK = "Check this one by hand"  # the yellow badge when the file was only partly read
MAX_UPLOADS_PER_DAY = 20  # per vendor; each upload is a paid Claude call
basic = HTTPBasic(auto_error=False)
log = logging.getLogger("coichase")
SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    # Vendor links carry their token in the URL, so never send it to other sites. Not "no-referrer":
    # that makes browsers send "Origin: null" on our own forms, which the cross-site check refuses.
    "Referrer-Policy": "same-origin",
}
CSP = ("default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; "
       "frame-ancestors 'none'; form-action 'self'; base-uri 'none'")
# The words printed next to each limit box on an ACORD 25, so vendors can find them.
BOX_LABELS = {
    "gl_each_occurrence": "Each occurrence", "gl_aggregate": "General aggregate",
    "auto_combined_single": "Combined single limit", "wc_el_each_accident": "E.L. each accident",
    "umb_each_occurrence": "Each occurrence",
}
REQUIREMENT_WORDS = {
    "gl_each_occurrence": "each occurrence", "gl_aggregate": "aggregate",
    "auto_combined_single": "combined single limit", "wc_el_each_accident": "employer's liability",
    "umb_each_occurrence": "each occurrence",
}


def describe_requirements(reqs):
    """['General liability: $1M each occurrence, $2M general aggregate', "Workers' comp", ...]"""
    lines = []
    for code, (cover, limits) in COVERAGES.items():
        fields = [f"{code}_{f}" for f, _ in limits if reqs.get(f"{code}_{f}") is not None]
        if not fields:
            continue
        amounts = [f"{money(reqs[f])} {REQUIREMENT_WORDS[f]}" for f in fields if reqs[f]]
        lines.append(f"{cover}: {', '.join(amounts)}" if amounts else cover)
    if reqs.get("additional_insured"):
        lines.append("Additional insured")
    if reqs.get("waiver_of_subrogation"):
        lines.append("Waiver of subrogation")
    if reqs.get("primary_noncontributory"):
        lines.append("Primary and non-contributory")
    return lines


def verify_link(cert):
    """mailto asking the agent on the certificate to confirm the policies, or None without an agent email."""
    if not (cert and cert.get("producer_email")):
        return None
    policies = [f"  - {cover}: policy {cert[f'{code}_policy']}, {cert.get(f'{code}_effective') or '?'} to "
                f"{cert.get(f'{code}_expires') or '?'}"
                for code, (cover, _) in COVERAGES.items() if cert.get(f"{code}_policy")]
    body = (f"Hello,\n\nWe received a certificate of insurance listing you as the agent for "
            f"{cert.get('insured_name') or 'our vendor'}. Could you confirm these policies are in force?\n\n"
            + "\n".join(policies) + "\n\nThank you!\n")
    return mailto(cert["producer_email"], "Please confirm a certificate of insurance", body)


def request_from_agent_link(vendor, cert, upload_link):
    """mailto asking the vendor's insurance agent for a certificate that meets the requirements.
    Addressed to the agent on the last certificate, if there is one; otherwise the owner fills it in."""
    wanted = "\n".join(f"  - {line}" for line in describe_requirements(db.requirements(vendor)))
    body = (f"Hello,\n\nWe work with {vendor['name']}, and your agency may handle their insurance. "
            f"Could you send us a certificate of insurance for them, with us as certificate holder"
            + (f", showing:\n\n{wanted}\n\n" if wanted else "?\n\n")
            + f"You can reply with it attached, or upload it here:\n{upload_link}\n\nThank you!\n")
    return mailto((cert or {}).get("producer_email") or "", f"Certificate of insurance for {vendor['name']}", body)


def create_app(db_path=None, uploads_dir=None, extractor="default", today=date.today):
    db_path = db_path or os.environ.get("COICHASE_DB", "data/coichase.db")
    uploads = Path(uploads_dir or os.environ.get("COICHASE_UPLOADS", "data/uploads"))
    Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    uploads.mkdir(parents=True, exist_ok=True)
    conn = db.connect(db_path)
    reader = default_extractor() if extractor == "default" else extractor

    def sweep():  # unsaved uploads are deleted after 24 hours, checked every hour
        while True:
            time.sleep(3600)
            try:
                db.cleanup_uploads(conn, uploads, datetime.now())
            except Exception:
                log.exception("cleaning up uploads failed")

    db.cleanup_uploads(conn, uploads, datetime.now())
    threading.Thread(target=sweep, daemon=True).start()

    app = FastAPI(title="coichase", docs_url=None, redoc_url=None)
    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
    templates = Jinja2Templates(directory=HERE / "templates")
    templates.env.globals.update(COVERAGES=COVERAGES, PROVIDER=getattr(reader, "provider", None), ADDL_FIELDS=ADDL_FIELDS, SUBR_FIELDS=SUBR_FIELDS, STATUS_WORDS=STATUS_WORDS, BOX_LABELS=BOX_LABELS,
                                 describe=lambda vendor: describe_requirements(db.requirements(vendor)))
    templates.env.filters["nice"] = nice_date

    @app.middleware("http")
    async def guard(request: Request, call_next):
        if request.method == "POST":
            length = request.headers.get("content-length")
            if not length or not length.isdigit():
                return PlainTextResponse("Length required.", status_code=411)
            if int(length) > MAX_BYTES + 100_000:
                return PlainTextResponse("That file is over 10 MB.", status_code=413)
            # Block other sites from submitting forms with the owner's saved password.
            origin = request.headers.get("origin")
            if origin and origin.split("://", 1)[-1] != request.headers.get("host"):
                return PlainTextResponse("Cross-site request refused.", status_code=403)
        response = await call_next(request)
        response.headers.update(SECURITY_HEADERS)
        if response.headers.get("content-type", "").startswith("text/html"):
            response.headers["Content-Security-Policy"] = CSP
            response.headers["Cache-Control"] = "no-store"
        return response

    def page(request, name, status_code=200, **context):
        return templates.TemplateResponse(request, name, context, status_code=status_code)

    def owner_only(credentials: HTTPBasicCredentials = Depends(basic)):
        """Owner pages always need COICHASE_OWNER_PASSWORD; with none set they stay closed."""
        password = os.environ.get("COICHASE_OWNER_PASSWORD")
        if not password:
            raise HTTPException(503, "Set the COICHASE_OWNER_PASSWORD environment variable and restart.")
        if not (credentials and secrets.compare_digest(credentials.password.encode(), password.encode())):
            raise HTTPException(401, headers={"WWW-Authenticate": 'Basic realm="coichase"'})

    def vendor_for(token):
        vendor = db.vendor_by_token(conn, token) if TOKEN_SHAPE.match(token) else None
        if not vendor:
            raise HTTPException(404)
        return vendor

    def status_of(vendor, audience="owner"):
        cert, row = db.latest_certificate(conn, vendor["id"])
        status, reasons = check(vendor["name"], db.requirements(vendor), cert, today(), audience)
        label = STATUS_WORDS[status]
        if status == YELLOW and cert.get("partly_read"):
            label = HAND_CHECK if audience == "owner" else "Being checked by hand"
        return {"vendor": vendor, "cert": cert, "cert_row": row, "status": status, "reasons": reasons, "label": label}

    def required_codes(vendor):
        reqs = db.requirements(vendor)
        return [code for code, (_, limits) in COVERAGES.items()
                if any(reqs.get(f"{code}_{f}") is not None for f, _ in limits)]

    def cert_form(request, vendor, cert, *, owner, file_name=None, note=None, errors=None):
        return page(request, "cert_form.html", status_code=400 if errors else 200, vendor=vendor,
                    cert=cert or {}, required=required_codes(vendor), owner=owner,
                    file_name=file_name, note=note, errors=errors or [])

    def read_file(request, vendor, data, kind, owner, source, again, intro=""):
        """Keep the file until its details are saved, read it, and show the editable form."""
        if db.uploads_today(conn, vendor["id"], date.today()) >= MAX_UPLOADS_PER_DAY:  # a rate limit: the real clock
            return again("That's a lot of uploads for one day. Please use “Enter manually”, or try again tomorrow.")
        file_name = f"{vendor['id']}-{secrets.token_hex(8)}.{EXTENSIONS[kind]}"
        (uploads / file_name).write_bytes(data)

        if reader is None:
            db.add_upload(conn, file_name, vendor["id"], [], source)
            note = "Automatic reading is switched off, so please type the details from your certificate."
            return cert_form(request, vendor, None, owner=owner, file_name=file_name, note=f"{intro}{note}")
        fields, gaps = None, ["the file couldn't be read automatically"]
        try:
            fields = reader.extract(data, kind)
            gaps = read_gaps(fields)
            note = "We read these details from your file. Please check them and fix anything that's wrong."
        except ExtractionError as e:
            log.warning("could not read %s for vendor %s: %s", file_name, vendor["id"], e)
            note = f"We couldn't read that file: {e} Please type the details below."
        except Exception:
            log.exception("reading %s for vendor %s failed", file_name, vendor["id"])
            note = "We couldn't read that file just now. Please type the details below."
        db.add_upload(conn, file_name, vendor["id"], gaps, source)
        if fields and gaps:
            note = (f"We could only read part of your file: {'; '.join(gaps)}. Please fill in what's missing. "
                    f"Because the file wasn't fully read, this certificate will be checked by hand.")
        return cert_form(request, vendor, fields, owner=owner, file_name=file_name, note=f"{intro}{note}")

    @app.exception_handler(404)
    async def not_found(request, exc):
        return page(request, "message.html", status_code=404, title="Link not found",
                    text="This link doesn't work. Please check it, or ask for a new one.")

    # ---------- owner ----------

    @app.get("/", response_class=HTMLResponse, dependencies=[Depends(owner_only)])
    def board(request: Request):
        cards, counts = all_cards()
        return page(request, "board.html", cards=cards, counts=counts, sent=request.query_params.get("sent"),
                    skipped=request.query_params.get("skipped"), every_days=reminder_settings()["every_days"])

    def all_cards():
        cards = [status_of(v) for v in db.all_vendors(conn)]
        cards.sort(key=lambda c: (STATUS_ORDER[c["status"]], c["vendor"]["name"].lower()))
        return cards, {s: sum(c["status"] == s for c in cards) for s in STATUS_ORDER}

    @app.get("/report", response_class=HTMLResponse, dependencies=[Depends(owner_only)])
    def report(request: Request):
        """Print-ready page; the browser's "Save as PDF" makes the PDF, so no PDF library is needed."""
        cards, counts = all_cards()
        return page(request, "report.html", cards=cards, counts=counts, today=today())

    @app.get("/vendors/new", response_class=HTMLResponse, dependencies=[Depends(owner_only)])
    def new_vendors(request: Request):
        return page(request, "vendor_new.html", errors=[], form={})

    @app.post("/vendors/import", dependencies=[Depends(owner_only)])
    def import_vendors(request: Request, file: UploadFile = File(...)):
        raw = file.file.read(MAX_BYTES + 1)
        if len(raw) > MAX_BYTES:
            vendors, errors = [], ["That file is too big. A vendor list should be well under 10 MB."]
        else:
            vendors, errors = parse_vendors_csv(raw)
            errors += [f"{v['email']} already belongs to {taken['name']}." for v in vendors
                       if (taken := db.email_taken(conn, v["email"]))]
        if errors:
            return page(request, "vendor_new.html", status_code=400, errors=errors, form={})
        for v in vendors:
            db.add_vendor(conn, v["name"], v["email"], v["requirements"])
        return RedirectResponse("/", status_code=303)

    @app.post("/vendors/add", dependencies=[Depends(owner_only)])
    async def add_vendor(request: Request):
        form = {k: str(v) for k, v in (await request.form()).items()}
        vendor, errors = parse_vendor(form)
        if not errors and (taken := db.email_taken(conn, vendor["email"])):
            errors = [f"{vendor['email']} already belongs to {taken['name']}."]
        if errors:
            return page(request, "vendor_new.html", status_code=400, errors=errors, form=form)
        vendor_id = db.add_vendor(conn, vendor["name"], vendor["email"], vendor["requirements"])
        return RedirectResponse(f"/vendors/{vendor_id}", status_code=303)

    @app.get("/vendors/{vendor_id}", response_class=HTMLResponse, dependencies=[Depends(owner_only)])
    def vendor_detail(request: Request, vendor_id: int):
        vendor = vendor_or_404(vendor_id)
        s = reminder_settings()
        info = status_of(vendor)
        link = f"{s['base_url'].rstrip('/')}/u/{vendor['token']}"
        return page(request, "vendor_detail.html", link=link, reqs=db.requirements(vendor),
                    verify=verify_link(info["cert"]), ask_agent=request_from_agent_link(vendor, info["cert"], link),
                    reminded=reminded_recently(vendor, today(), s["every_days"]), every_days=s["every_days"],
                    new_link=request.query_params.get("new_link"), **info)

    def vendor_or_404(vendor_id):
        vendor = db.vendor_by_id(conn, vendor_id)
        if not vendor:
            raise HTTPException(404)
        return vendor

    @app.get("/vendors/{vendor_id}/edit", response_class=HTMLResponse, dependencies=[Depends(owner_only)])
    def edit_vendor_form(request: Request, vendor_id: int):
        vendor = vendor_or_404(vendor_id)
        reqs = db.requirements(vendor)
        form = {"name": vendor["name"], "email": vendor["email"]}
        for column, field in COLUMNS.items():
            value = reqs[field]
            form[column] = "" if value is None else "yes" if value == 0 else f"{value:,}"
        form |= {flag: "yes" if reqs[flag] else "" for flag in FLAGS}
        return page(request, "vendor_edit.html", vendor=vendor, form=form, errors=[])

    @app.post("/vendors/{vendor_id}/edit", dependencies=[Depends(owner_only)])
    async def edit_vendor(request: Request, vendor_id: int):
        vendor = vendor_or_404(vendor_id)
        form = {k: str(v) for k, v in (await request.form()).items()}
        parsed, errors = parse_vendor(form)
        if not errors and (taken := db.email_taken(conn, parsed["email"], vendor_id)):
            errors = [f"{parsed['email']} already belongs to {taken['name']}."]
        if errors:
            return page(request, "vendor_edit.html", status_code=400, vendor=vendor, form=form, errors=errors)
        db.update_vendor(conn, vendor_id, parsed["name"], parsed["email"], parsed["requirements"])
        return RedirectResponse(f"/vendors/{vendor_id}", status_code=303)

    @app.post("/vendors/{vendor_id}/new-link", dependencies=[Depends(owner_only)])
    def reset_link(vendor_id: int):
        vendor_or_404(vendor_id)
        db.new_token(conn, vendor_id)
        return RedirectResponse(f"/vendors/{vendor_id}?new_link=1", status_code=303)

    @app.post("/vendors/{vendor_id}/delete", dependencies=[Depends(owner_only)])
    def delete_vendor(vendor_id: int):
        vendor_or_404(vendor_id)
        db.delete_vendor(conn, vendor_id)
        for path in uploads.glob(f"{vendor_id}-*"):
            path.unlink(missing_ok=True)
        return RedirectResponse("/", status_code=303)

    @app.post("/vendors/{vendor_id}/checked", dependencies=[Depends(owner_only)])
    def checked_by_hand(vendor_id: int):
        _, row = db.latest_certificate(conn, vendor_or_404(vendor_id)["id"])
        if row:
            db.mark_checked(conn, row["id"])
        return RedirectResponse(f"/vendors/{vendor_id}", status_code=303)

    @app.get("/vendors/{vendor_id}/remind", dependencies=[Depends(owner_only)])
    def remind(vendor_id: int):
        """Note the reminder, then hand over to the owner's email app with it written."""
        vendor = vendor_or_404(vendor_id)
        body = reminder_text(vendor, status_of(vendor, "vendor")["reasons"], reminder_settings()["base_url"])
        db.set_reminded(conn, vendor_id, today())
        return RedirectResponse(mailto(vendor["email"], SUBJECT, body), status_code=303)

    @app.post("/intake/eml", response_class=HTMLResponse, dependencies=[Depends(owner_only)])
    def email_intake(request: Request, file: UploadFile = File(...)):
        """A vendor's reply saved as .eml: match the sender to a vendor, then the same review form as an upload."""
        def refuse(text):
            return page(request, "message.html", status_code=400, title="Couldn't use that email", text=text,
                        back="/")

        raw = file.file.read(MAX_BYTES + 1)
        if len(raw) > MAX_BYTES:
            return refuse("That email is over 10 MB.")
        sender, files = read_eml(raw)
        vendor = db.vendor_by_email(conn, sender) if sender else None
        if sender and not vendor:  # perhaps the agent replied: the agent on exactly one vendor's certificate
            by_agent = [v for v in db.all_vendors(conn)
                        if ((db.latest_certificate(conn, v["id"])[0] or {}).get("producer_email") or "").lower() == sender]
            vendor = by_agent[0] if len(by_agent) == 1 else None
        if not vendor:
            return refuse(f"No vendor has the email address {sender or '(none found in the file)'}. "
                          f"Add it to the right vendor, or upload the certificate from that vendor's page.")
        if not files:
            return refuse(f"The email from {sender} has no PDF or photo attached.")
        data, kind = files[0]
        intro = f"From an email by {sender} for {vendor['name']}. "
        if len(files) > 1:
            intro += f"It had {len(files)} files attached; this is the first. "
        return read_file(request, vendor, data, kind, True, f"email from {sender}", refuse, intro)

    @app.post("/reminders", dependencies=[Depends(owner_only)])
    def send_reminders():
        s = reminder_settings()
        written, skipped = write_reminders(conn, s["outbox"], today(), s["base_url"], s["from_addr"], s["every_days"])
        return RedirectResponse(f"/?sent={len(written)}&skipped={skipped}", status_code=303)

    # ---------- vendor link ----------

    @app.get("/u/{token}", response_class=HTMLResponse)
    def vendor_home(request: Request, token: str, owner: bool = False):
        vendor = vendor_for(token)
        return page(request, "upload.html", vendor=vendor, required=required_codes(vendor),
                    owner=owner, can_read=reader is not None, error=None)

    @app.get("/u/{token}/manual", response_class=HTMLResponse)
    def manual(request: Request, token: str, owner: bool = False):
        return cert_form(request, vendor_for(token), None, owner=owner)

    @app.post("/u/{token}/upload", response_class=HTMLResponse)
    def upload(request: Request, token: str, file: UploadFile = File(...), owner_flag: str = Form("", alias="owner")):
        vendor = vendor_for(token)
        owner = owner_flag == "1"

        def again(error):
            return page(request, "upload.html", status_code=400, vendor=vendor, required=required_codes(vendor),
                        owner=owner, can_read=reader is not None, error=error)

        data = file.file.read(MAX_BYTES + 1)
        if len(data) > MAX_BYTES:
            return again("That file is over 10 MB. Please try a smaller photo or PDF.")
        kind = detect_kind(data)
        if not kind:
            return again("Please upload a photo (JPG, PNG, HEIC) or a PDF.")
        return read_file(request, vendor, data, kind, owner, "upload", again)

    @app.post("/u/{token}/save", response_class=HTMLResponse)
    async def save(request: Request, token: str):
        vendor = vendor_for(token)
        form = await request.form()
        owner = form.get("owner") == "1"
        file_name = form.get("file_name") or None
        upload = db.upload_row(conn, file_name, vendor["id"]) if file_name else None
        gaps = json.loads(upload["gaps"]) if upload else []
        if not (upload and (uploads / file_name).exists()):
            file_name = None

        cert, errors = {}, []
        for field in ["insured_name"] + PRODUCER_FIELDS + [f"{c}_{p}" for c in COVERAGES for p in ("insurer", "policy", "effective", "expires")]:
            cert[field] = (form.get(field) or "").strip() or None
        for field in BOOL_FIELDS:
            cert[field] = form.get(field) == "yes"
        for field in LIMIT_FIELDS:
            try:
                cert[field] = parse_amount(form.get(field) or "")
            except ValueError as e:
                cert[field] = form.get(field)
                errors.append(str(e))
        if errors:
            return cert_form(request, vendor, cert, owner=owner, file_name=file_name, errors=errors)

        if gaps:
            cert["partly_read"] = gaps
        db.save_certificate(conn, vendor["id"], cert, upload["source"] if file_name else "manual")
        if file_name:  # the details are saved, so the file itself isn't kept
            (uploads / file_name).unlink(missing_ok=True)
        return page(request, "done.html", owner=owner, **status_of(vendor, audience="owner" if owner else "vendor"))

    app.state.conn = conn
    return app
