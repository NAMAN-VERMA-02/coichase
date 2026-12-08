"""End-to-end through the web app with the offline extractor (no API key needed)."""
import base64
from datetime import date

import httpx
import pytest
from fastapi.testclient import TestClient

from app.extract import FakeExtractor, detect_kind
from app.main import create_app

TODAY = date(2026, 12, 7)
PNG = b"\x89PNG\r\n\x1a\n" + b"\0" * 100
READ_FIELDS = {
    "insured_name": "ABC Plumbing, Inc.",
    "gl_insurer": "Valley Forge", "gl_policy": "GL1", "gl_effective": "2026-01-01", "gl_expires": "2027-06-01",
    "gl_each_occurrence": 1_000_000, "gl_aggregate": 2_000_000,
    "auto_insurer": "Valley Forge", "auto_policy": "CA1", "auto_effective": "2026-01-01", "auto_expires": "2027-06-01",
    "auto_combined_single": 500_000,
}


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("COICHASE_OWNER_PASSWORD", "s3cret")
    monkeypatch.setenv("COICHASE_OUTBOX", str(tmp_path / "outbox"))
    reader = FakeExtractor(READ_FIELDS)
    app = create_app(tmp_path / "test.db", tmp_path / "uploads", reader, today=lambda: TODAY)
    c = TestClient(app)
    c.reader = reader
    c.auth = ("owner", "s3cret")
    c.post("/vendors/import", files={"file": ("v.csv", b"name,email,gl_each_occurrence,gl_aggregate,auto\n"
                                                  b"ABC Plumbing LLC,abc@example.com,1M,2M,1M\n"
                                                  b"Sparks Electric,jo@example.com,1M,,\n")})
    c.app_state = app.state
    return c


def token_of(client, name):
    return client.app_state.conn.execute("SELECT token FROM vendors WHERE name = ?", (name,)).fetchone()[0]


def test_board_shows_red_first_with_reason(client):
    html = client.get("/").text
    assert "2 vendors need attention." in html
    assert html.count("No certificate on file yet.") == 2


def test_upload_lands_in_review_form_then_saves_and_checks(client):
    token = token_of(client, "ABC Plumbing LLC")
    review = client.post(f"/u/{token}/upload", files={"file": ("cert.png", PNG, "image/png")})
    assert review.status_code == 200
    assert "Check the details" in review.text
    assert 'value="500,000"' in review.text

    file_name = review.text.split('name="file_name" value="')[1].split('"')[0]
    form = {k: str(v) for k, v in READ_FIELDS.items()} | {"file_name": file_name, "auto_combined_single": "500,000"}
    done = client.post(f"/u/{token}/save", data=form)
    assert done.status_code == 200
    assert "Auto cover is $500k, we require $1M." in done.text

    form["auto_combined_single"] = "1M"
    client.post(f"/u/{token}/save", data=form)
    assert "All required cover is in place until Jun 1, 2027." in client.get("/").text


def test_manual_entry_with_bad_amount_shows_error(client):
    token = token_of(client, "Sparks Electric")
    assert "Enter the certificate details" in client.get(f"/u/{token}/manual").text
    r = client.post(f"/u/{token}/save", data={"insured_name": "Sparks Electric", "gl_each_occurrence": "lots"})
    assert r.status_code == 400
    assert "an amount (try 1000000, $1M or 500k)" in r.text


def test_bad_token_and_bad_file_type(client):
    assert client.get("/u/not-a-real-token-abcdefghijklmnop").status_code == 404
    assert client.get("/u/x").status_code == 404
    token = token_of(client, "Sparks Electric")
    r = client.post(f"/u/{token}/upload", files={"file": ("evil.pdf", b"MZ\x90\x00 not a pdf", "application/pdf")})
    assert r.status_code == 400
    assert "Please upload a photo" in r.text


def test_upload_too_big(client):
    token = token_of(client, "Sparks Electric")
    big = b"%PDF-" + b"0" * (10 * 1024 * 1024)
    r = client.post(f"/u/{token}/upload", files={"file": ("big.pdf", big, "application/pdf")})
    assert r.status_code == 400
    assert "over 10 MB" in r.text


def test_save_ignores_file_name_of_another_vendor(client):
    token = token_of(client, "Sparks Electric")
    client.post(f"/u/{token}/save", data={"insured_name": "Sparks Electric", "file_name": "../../etc/passwd"})
    row = client.app_state.conn.execute("SELECT file_name, source FROM certificates").fetchone()
    assert tuple(row) == (None, "manual")


def test_csv_errors_are_shown_and_nothing_added(client):
    r = client.post("/vendors/import", files={"file": ("v.csv", b"name,email\nNew,not-an-email\n")})
    assert r.status_code == 400
    assert "Row 2" in r.text
    assert client.app_state.conn.execute("SELECT COUNT(*) FROM vendors").fetchone()[0] == 2


def test_add_one_vendor(client):
    r = client.post("/vendors/add", data={"name": "Roof Co", "email": "r@example.com", "auto": "1M", "workers_comp": "yes"})
    assert r.status_code == 200 and "Roof Co" in r.text
    assert "Workers&#39; comp" in r.text or "Workers' comp" in r.text


def test_reminders_write_eml_files_only_for_non_green(client, tmp_path):
    r = client.post("/reminders")
    assert "Wrote 2 reminder emails" in r.text
    files = sorted((tmp_path / "outbox").glob("*.eml"))
    assert [f.name for f in files] == ["2026-12-07_vendor1.eml", "2026-12-07_vendor2.eml"]
    body = files[0].read_text()
    assert "To: abc@example.com" in body and "/u/" in body


def test_owner_pages_need_the_password(client, monkeypatch):
    assert client.get("/", auth=("owner", "wrong")).status_code == 401
    assert client.post("/reminders", auth=("owner", "wrong")).status_code == 401
    assert client.get("/").status_code == 200
    vendor_page = f"/u/{token_of(client, 'Sparks Electric')}"
    monkeypatch.delenv("COICHASE_OWNER_PASSWORD")
    assert client.get("/").status_code == 503  # no password set: closed, not open
    assert client.get(vendor_page).status_code == 200


def test_cross_site_post_is_refused(client):
    assert client.post("/reminders", headers={"Origin": "https://evil.example"}).status_code == 403
    assert client.post("/reminders", headers={"Origin": "null"}).status_code == 403
    assert client.post("/reminders", headers={"Origin": "http://testserver"}).status_code == 200


def test_security_headers(client):
    page = client.get(f"/u/{token_of(client, 'Sparks Electric')}")
    assert "script-src 'self'" in page.headers["content-security-policy"]
    assert page.headers["referrer-policy"] == "same-origin"
    assert page.headers["x-frame-options"] == "DENY"
    assert page.headers["cache-control"] == "no-store"
    assert "<script>" not in page.text and "onclick" not in client.get("/vendors/1").text


def test_oversized_body_refused_before_reading(client):
    token = token_of(client, "Sparks Electric")
    r = client.post(f"/u/{token}/upload", content=b"x", headers={"Content-Length": str(50_000_000)})
    assert r.status_code == 413


def test_daily_upload_cap(client, monkeypatch):
    monkeypatch.setattr("app.main.MAX_UPLOADS_PER_DAY", 2)
    token = token_of(client, "Sparks Electric")
    send = lambda: client.post(f"/u/{token}/upload", files={"file": ("c.png", PNG, "image/png")})
    assert send().status_code == 200 and send().status_code == 200
    r = send()
    assert r.status_code == 400 and "a lot of uploads" in r.text


@pytest.mark.parametrize("head, kind", [
    (b"%PDF-1.7", "pdf"), (b"\xff\xd8\xff\xe0", "jpeg"), (PNG, "png"),
    (b"\0\0\0\x18ftypheic", "heic"), (b"GIF89a", None), (b"", None),
])
def test_detect_kind(head, kind):
    assert detect_kind(head) == kind


def remind(client, vendor_id):
    """GET the reminder link without following it: httpx can't build a redirect to a mailto: URL."""
    auth = "Basic " + base64.b64encode(b"owner:s3cret").decode()
    request = httpx.Request("GET", f"http://testserver/vendors/{vendor_id}/remind", headers={"authorization": auth})
    return client._transport.handle_request(request)


def vendor_id_of(client, name):
    return client.app_state.conn.execute("SELECT id FROM vendors WHERE name = ?", (name,)).fetchone()[0]


def test_edit_vendor_prefills_and_saves(client):
    vid = vendor_id_of(client, "ABC Plumbing LLC")
    form_page = client.get(f"/vendors/{vid}/edit").text
    assert 'value="1,000,000"' in form_page and 'value="abc@example.com"' in form_page

    bad = client.post(f"/vendors/{vid}/edit", data={"name": "ABC Plumbing LLC", "email": "nope"})
    assert bad.status_code == 400 and "Nothing was changed yet." in bad.text

    ok = client.post(f"/vendors/{vid}/edit", data={"name": "ABC Plumbing LLC", "email": "new@example.com",
                                                    "gl_each_occurrence": "2M", "workers_comp": "yes"})
    assert ok.status_code == 200
    assert "$2M each occurrence" in ok.text and "Workers" in ok.text
    assert "aggregate" not in ok.text  # left blank, so no longer required


def test_new_link_kills_the_old_one(client):
    vid, old = vendor_id_of(client, "ABC Plumbing LLC"), token_of(client, "ABC Plumbing LLC")
    page = client.post(f"/vendors/{vid}/new-link")
    assert "The old one no longer works" in page.text
    assert client.get(f"/u/{old}").status_code == 404
    assert client.get(f"/u/{token_of(client, 'ABC Plumbing LLC')}").status_code == 200


def test_delete_vendor_removes_certificates_and_files(client, tmp_path):
    vid, token = vendor_id_of(client, "ABC Plumbing LLC"), token_of(client, "ABC Plumbing LLC")
    review = client.post(f"/u/{token}/upload", files={"file": ("cert.png", PNG, "image/png")})
    file_name = review.text.split('name="file_name" value="')[1].split('"')[0]
    client.post(f"/u/{token}/save", data={k: str(v) for k, v in READ_FIELDS.items()} | {"file_name": file_name})

    board = client.post(f"/vendors/{vid}/delete")
    assert "ABC Plumbing" not in board.text and "Sparks Electric" in board.text
    assert not list((tmp_path / "uploads").iterdir())
    assert client.app_state.conn.execute("SELECT COUNT(*) FROM certificates").fetchone()[0] == 0
    assert client.get(f"/u/{token}").status_code == 404
    assert client.post(f"/vendors/{vid}/delete").status_code == 404


def test_vendor_admin_needs_the_password(client):
    vid = vendor_id_of(client, "ABC Plumbing LLC")
    for path in ("edit", "new-link", "delete"):
        assert client.post(f"/vendors/{vid}/{path}", auth=("owner", "wrong")).status_code == 401
    assert client.app_state.conn.execute("SELECT COUNT(*) FROM vendors").fetchone()[0] == 2


def test_additional_insured_requirement_and_checkbox(client):
    vid, token = vendor_id_of(client, "Sparks Electric"), token_of(client, "Sparks Electric")
    client.post(f"/vendors/{vid}/edit", data={"name": "Sparks Electric", "email": "jo@example.com",
                                              "gl_each_occurrence": "1M", "additional_insured": "yes"})
    assert 'name="additional_insured" value="yes" checked' in client.get(f"/vendors/{vid}/edit").text
    assert "“ADDL INSD” is marked" in client.get(f"/u/{token}/manual").text

    form = {k: str(v) for k, v in READ_FIELDS.items()} | {"insured_name": "Sparks Electric"}
    assert "isn&#39;t ticked" in client.post(f"/u/{token}/save", data=form).text
    done = client.post(f"/u/{token}/save", data=form | {"gl_addl_insd": "yes"})
    assert "please send us a copy too" in done.text
    assert "Additional insured marked" in client.get(f"/vendors/{vid}").text


def test_vendor_page_offers_reminder_and_agent_check(client):
    vid, token = vendor_id_of(client, "ABC Plumbing LLC"), token_of(client, "ABC Plumbing LLC")
    assert f'href="/vendors/{vid}/remind"' in client.get(f"/vendors/{vid}").text
    mail = remind(client, vid)
    assert mail.status_code == 303 and mail.headers["location"].startswith("mailto:abc@example.com?subject=Please%20send")
    assert token in mail.headers["location"]  # the upload link is in the email body

    form = {k: str(v) for k, v in READ_FIELDS.items()} | {
        "auto_combined_single": "1M", "producer_name": "Acme Insurance Agency",
        "producer_email": "certs@acme-agency.example", "producer_phone": "555-0100"}
    client.post(f"/u/{token}/save", data=form)
    page = client.get(f"/vendors/{vid}").text
    assert "Meets requirements" in page and "Email ABC Plumbing LLC a reminder" not in page
    assert "Acme Insurance Agency · 555-0100" in page
    verify = page.split("Ask the agent to confirm")[0].rsplit('href="', 1)[1]
    assert verify.startswith("mailto:certs@acme-agency.example?subject=Please%20confirm")
    assert "GL1" in verify and "CA1" in verify


def test_waiver_and_primary_noncontributory_requirements(client):
    vid, token = vendor_id_of(client, "Sparks Electric"), token_of(client, "Sparks Electric")
    client.post(f"/vendors/{vid}/edit", data={"name": "Sparks Electric", "email": "jo@example.com",
                                              "gl_each_occurrence": "1M", "waiver_of_subrogation": "yes",
                                              "primary_noncontributory": "yes"})
    edit = client.get(f"/vendors/{vid}/edit").text
    assert 'name="waiver_of_subrogation" value="yes" checked' in edit
    assert 'name="primary_noncontributory" value="yes" checked' in edit
    upload_page = client.get(f"/u/{token}").text
    assert "Waiver of subrogation" in upload_page and "Primary and non-contributory" in upload_page

    form = {k: str(v) for k, v in READ_FIELDS.items()} | {"insured_name": "Sparks Electric"}
    red = client.post(f"/u/{token}/save", data=form).text
    assert "the SUBR WVD box isn&#39;t ticked" in red and "primary and non-contributory" in red
    done = client.post(f"/u/{token}/save", data=form | {"gl_subr_wvd": "yes", "primary_noncontributory": "yes"})
    assert "please send us copies too" in done.text
    page = client.get(f"/vendors/{vid}").text
    assert "Meets requirements" in page and "Waiver of subrogation marked" in page


def test_partly_read_file_is_yellow_until_the_owner_checks_it(client):
    vid, token = vendor_id_of(client, "Sparks Electric"), token_of(client, "Sparks Electric")
    client.reader.fields = READ_FIELDS | {"insured_name": "", "unreadable": "bottom half blurry"}
    review = client.post(f"/u/{token}/upload", files={"file": ("cert.png", PNG, "image/png")})
    assert "We could only read part of your file" in review.text and "bottom half blurry" in review.text

    file_name = review.text.split('name="file_name" value="')[1].split('"')[0]
    form = {k: str(v) for k, v in READ_FIELDS.items()} | {"insured_name": "Sparks Electric", "file_name": file_name}
    done = client.post(f"/u/{token}/save", data=form).text
    assert "Being checked by hand" in done
    assert ("We&#39;ll check this one by hand: part of the file couldn&#39;t be read (bottom half blurry); "
            "the insured name couldn&#39;t be read.") in done
    board = client.get("/").text
    assert "Check this one by hand" in board and "Meets requirements</span>" not in board

    assert client.post(f"/vendors/{vid}/checked", auth=("owner", "wrong")).status_code == 401
    page = client.post(f"/vendors/{vid}/checked").text
    assert "Meets requirements" in page and "by hand" not in page


def test_unreadable_file_is_never_green(client):
    token = token_of(client, "Sparks Electric")
    client.reader.fields = {}  # nothing could be read
    review = client.post(f"/u/{token}/upload", files={"file": ("cert.png", PNG, "image/png")})
    file_name = review.text.split('name="file_name" value="')[1].split('"')[0]
    form = {k: str(v) for k, v in READ_FIELDS.items()} | {"insured_name": "Sparks Electric", "file_name": file_name}
    client.post(f"/u/{token}/save", data=form)
    page = client.get(f"/vendors/{vendor_id_of(client, 'Sparks Electric')}").text
    assert "Check this one by hand: the insured name couldn&#39;t be read; no policy end date could be read." in page


def test_an_email_can_belong_to_only_one_vendor(client):
    r = client.post("/vendors/add", data={"name": "Other Co", "email": "JO@example.com"})
    assert r.status_code == 400 and "jo@example.com already belongs to Sparks Electric." in r.text
    r = client.post("/vendors/import", files={"file": ("v.csv", b"name,email\nOther Co,abc@example.com\n")})
    assert r.status_code == 400 and "abc@example.com already belongs to ABC Plumbing LLC." in r.text
    vid = vendor_id_of(client, "ABC Plumbing LLC")
    r = client.post(f"/vendors/{vid}/edit", data={"name": "ABC Plumbing LLC", "email": "jo@example.com"})
    assert r.status_code == 400 and "already belongs to Sparks Electric" in r.text
    assert client.post(f"/vendors/{vid}/edit", data={"name": "ABC", "email": "abc@example.com"}).status_code == 200
    assert client.app_state.conn.execute("SELECT COUNT(*) FROM vendors").fetchone()[0] == 2


def test_a_vendor_is_not_reminded_twice_within_the_set_days(client, tmp_path, monkeypatch):
    monkeypatch.setenv("COICHASE_REMIND_EVERY_DAYS", "3")
    vid = vendor_id_of(client, "ABC Plumbing LLC")
    assert remind(client, vid).status_code == 303  # the owner emailed ABC from its page
    assert "You last reminded them on Dec 7, 2026." in client.get(f"/vendors/{vid}").text

    r = client.post("/reminders")
    assert "Wrote 1 reminder email to" in r.text and "Skipped 1 vendor reminded in the last 3 days." in r.text
    assert [f.name for f in (tmp_path / "outbox").glob("*.eml")] == ["2026-12-07_vendor2.eml"]
    assert "Wrote 0 reminder emails" in client.post("/reminders").text  # running again the same day adds nothing


def test_reminders_resume_after_the_set_days(tmp_path):
    from datetime import timedelta
    from app import db
    from app.reminders import write_reminders
    conn = db.connect(tmp_path / "r.db")
    db.add_vendor(conn, "ABC", "a@example.com", {})
    send = lambda day: write_reminders(conn, tmp_path / "out", day, "http://x", "me@example.com", every_days=7)
    assert len(send(TODAY)[0]) == 1
    assert send(TODAY + timedelta(days=6)) == ([], 1)
    assert len(send(TODAY + timedelta(days=7))[0]) == 1


def test_uploaded_file_is_deleted_once_the_details_are_saved(client, tmp_path):
    token = token_of(client, "ABC Plumbing LLC")
    review = client.post(f"/u/{token}/upload", files={"file": ("cert.png", PNG, "image/png")})
    file_name = review.text.split('name="file_name" value="')[1].split('"')[0]
    assert (tmp_path / "uploads" / file_name).exists()
    client.post(f"/u/{token}/save", data={k: str(v) for k, v in READ_FIELDS.items()} | {"file_name": file_name})
    assert not list((tmp_path / "uploads").iterdir())
    assert "read from an uploaded file, which was then deleted" in client.get(f"/vendors/{vendor_id_of(client, 'ABC Plumbing LLC')}").text


def test_cleanup_deletes_unsaved_uploads_after_24_hours(tmp_path):
    import os
    from datetime import datetime, timedelta
    from app import db
    conn, uploads = db.connect(tmp_path / "c.db"), tmp_path / "up"
    uploads.mkdir()
    old, new = uploads / "1-old.png", uploads / "1-new.png"
    old.write_bytes(PNG), new.write_bytes(PNG)
    now = datetime.now()
    day_ago = (now - timedelta(hours=25)).timestamp()
    os.utime(old, (day_ago, day_ago))
    assert db.cleanup_uploads(conn, uploads, now) == 1
    assert [p.name for p in uploads.iterdir()] == ["1-new.png"]


def test_privacy_line_names_the_provider_only_when_files_are_sent(client, tmp_path):
    assert "aren't sent to any outside service" in client.get("/").text  # the fake reader sends nothing
    from app.extract import ClaudeExtractor
    assert ClaudeExtractor.provider == "Anthropic"
    reader = FakeExtractor()
    reader.provider = ClaudeExtractor.provider
    c = TestClient(create_app(tmp_path / "p.db", tmp_path / "up2", reader, today=lambda: TODAY))
    c.auth = ("owner", "s3cret")
    assert "sent to Anthropic under its API terms" in c.get("/").text


def test_compliance_report_lists_every_vendor_with_reasons_and_the_note(client):
    assert 'href="/report"' in client.get("/").text
    report = client.get("/report")
    assert report.status_code == 200
    text = " ".join(report.text.split())
    assert "As of Dec 7, 2026." in text and "2 vendors: 2 action needed, 0 to look at soon, 0 meet requirements." in text
    assert "ABC Plumbing LLC" in text and "Sparks Electric" in text and text.count("No certificate on file yet.") == 2
    assert "A certificate isn't proof the policy is active" in text
    assert 'id="print"' in text and "onclick" not in text
    assert client.get("/report", auth=("owner", "wrong")).status_code == 401


def eml(sender, *attachments):
    from email.message import EmailMessage
    msg = EmailMessage()
    msg["From"], msg["To"], msg["Subject"] = sender, "me@example.com", "Re: certificate"
    msg.set_content("Here you go.")
    for name, data, mime in attachments:
        msg.add_attachment(data, maintype=mime.split("/")[0], subtype=mime.split("/")[1], filename=name)
    return bytes(msg)


def test_email_intake_matches_sender_and_goes_through_the_review_form(client, tmp_path):
    raw = eml("ABC Office <ABC@example.com>", ("coi.png", PNG, "image/png"))
    review = client.post("/intake/eml", files={"file": ("reply.eml", raw, "message/rfc822")})
    assert review.status_code == 200
    assert "From an email by abc@example.com for ABC Plumbing LLC." in review.text and 'value="500,000"' in review.text

    file_name = review.text.split('name="file_name" value="')[1].split('"')[0]
    token = token_of(client, "ABC Plumbing LLC")
    form = {k: str(v) for k, v in READ_FIELDS.items()} | {"file_name": file_name, "owner": "1", "auto_combined_single": "1M"}
    assert client.post(f"/u/{token}/save", data=form).status_code == 200
    assert not list((tmp_path / "uploads").iterdir())
    page = client.get(f"/vendors/{vendor_id_of(client, 'ABC Plumbing LLC')}").text
    assert "Meets requirements" in page and "read from a file in an email from abc@example.com" in page


def test_email_intake_refuses_unknown_sender_and_missing_attachment(client):
    r = client.post("/intake/eml", files={"file": ("x.eml", eml("someone@else.example", ("c.png", PNG, "image/png")), "message/rfc822")})
    assert r.status_code == 400 and "No vendor has the email address someone@else.example" in r.text
    r = client.post("/intake/eml", files={"file": ("x.eml", eml("jo@example.com", ("notes.txt", b"hello", "text/plain")), "message/rfc822")})
    assert r.status_code == 400 and "has no PDF or photo attached" in r.text
    assert client.post("/intake/eml", files={"file": ("x.eml", b"x", "message/rfc822")}, auth=("owner", "wrong")).status_code == 401


def test_read_eml_finds_attachments_inside_a_forwarded_email():
    from email.message import EmailMessage
    from app.intake import read_eml
    email_inner = EmailMessage()
    email_inner["From"] = "agent@agency.example"
    email_inner.set_content("cert attached")
    email_inner.add_attachment(b"%PDF-1.7 fake", maintype="application", subtype="pdf", filename="coi.pdf")
    outer = EmailMessage()
    outer["From"] = "Jo <jo@example.com>"
    outer.set_content("Forwarding my agent's email.")
    outer.add_attachment(email_inner)
    sender, files = read_eml(bytes(outer))
    assert sender == "jo@example.com" and files == [(b"%PDF-1.7 fake", "pdf")]


def test_ask_the_agent_for_the_certificate(client):
    from urllib.parse import unquote
    vid, token = vendor_id_of(client, "ABC Plumbing LLC"), token_of(client, "ABC Plumbing LLC")
    link = client.get(f"/vendors/{vid}").text.split('Ask the agent for the certificate')[0].rsplit('href="', 1)[1]
    assert link.startswith("mailto:?subject=Certificate%20of%20insurance")  # no agent known yet: owner adds it
    body = unquote(link.replace("&amp;", "&"))
    assert "General liability: $1M each occurrence, $2M aggregate" in body and f"/u/{token}" in body

    form = {k: str(v) for k, v in READ_FIELDS.items()} | {"producer_email": "certs@acme-agency.example"}
    client.post(f"/u/{token}/save", data=form)
    assert 'href="mailto:certs@acme-agency.example?subject=Certificate%20of%20insurance' in client.get(f"/vendors/{vid}").text

    # the agent's reply, saved as .eml, is matched to the vendor through the last certificate
    review = client.post("/intake/eml", files={"file": ("r.eml", eml("certs@acme-agency.example", ("c.png", PNG, "image/png")), "message/rfc822")})
    assert review.status_code == 200 and "for ABC Plumbing LLC" in review.text
