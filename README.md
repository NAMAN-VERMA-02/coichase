# coichase

Collect and check your vendors' certificates of insurance (COIs), without chasing them by email or keeping a spreadsheet.

A small, private web app for general contractors and property managers. It runs on your own computer.

```
  Owner                          Vendor (on their phone)
  -----                          -----------------------
  Add vendors (CSV or one by one)
        |
        |  each vendor gets a private link
        v
  /u/<link>  ------------------->  "Take a photo or choose a file"   or   "Enter manually"
                                          |                                 |
                                          v                                 |
                                   Claude reads the certificate             |
                                   (photo, screenshot or PDF)               |
                                          |                                 |
                                          v                                 v
                                   Review form, already filled  ----->  Save
                                                                            |
                                                                            v
                                         Check against the vendor's requirements and today's date
                                                                            |
        +-------------------------------------------------------------------+
        v
  Board: one card per vendor, red first          "Email a reminder" -> your email app
    red    missing / expired / limit too low / wrong name
    yellow expires within 30 days
    green  meets your requirements (per the certificate)
```

## Run it

Needs Python 3.10+. In PowerShell, from this folder:

```powershell
python -m venv .venv
```
```powershell
.venv\Scripts\pip install -r requirements.txt
```
```powershell
$env:COICHASE_OWNER_PASSWORD = "pick-a-long-password"   # required: owner pages stay closed without it
```
```powershell
$env:ANTHROPIC_API_KEY = "sk-ant-..."   # optional: without it, vendors type the details in by hand
```
```powershell
.venv\Scripts\python -m uvicorn app.main:create_app --factory --port 8000
```

Open http://127.0.0.1:8000 and sign in with any username and that password. To try it quickly, import
`examples/vendors.csv`.

Tests (no API key needed):

```powershell
.venv\Scripts\python -m pytest -q
```

## How it works

![coichase pipeline drawn as a circuit board: Vendors → Secret link → Read cert → The check → Board → Reminders](docs/pipeline.svg)


**1. Vendors.** Upload a CSV or add vendors one at a time:

```
name,email,gl_each_occurrence,gl_aggregate,auto,workers_comp,umbrella,additional_insured
ABC Plumbing LLC,office@abcplumbing.com,1M,2M,1M,yes,,yes
Sparks Electric,jo@sparks.com,"$1,000,000","$2,000,000",500k,1M,5M,
```

Blank means "not required". Amounts can be `1000000`, `$1M` or `500k`. `workers_comp` is `yes` or an
employer's-liability amount. `additional_insured`, `waiver_of_subrogation` and `primary_noncontributory` are optional
columns: `yes` (the certificate must show it in your favour) or blank. If any row has a problem, nothing is imported and every problem is listed with
its row number (bad email, unknown column, an unquoted `$1,000,000` that spills into the next columns, and so on).
An email can belong to only one vendor: adding, editing or importing a vendor with an email another vendor already
has is refused, so nobody gets the same reminder twice under two names.

**2. Links.** Each vendor gets a random 32-character link (`secrets.token_urlsafe`). Only someone with the link can
upload for that vendor. A wrong or malformed link shows a calm "link not found" page. If a link reaches the wrong
person, "Make a new link" on the vendor's page replaces it, and the old one stops working at once. The same page
lets the owner edit a vendor's name, email and required cover, or delete the vendor with their certificates.

**3. Upload or type.** On the link, the vendor either uploads a photo, screenshot (JPG, PNG, HEIC) or PDF, or taps
"Enter manually". Uploads are checked by their first bytes (not the file name), limited to 10 MB and, for PDFs,
10 pages. Whatever is read automatically lands in the same editable form, so a person always confirms it before
it's saved. **The file is deleted as soon as its details are saved**; a file whose details are never saved is
deleted after 24 hours (checked when the app starts and then every hour, `db.cleanup_uploads`). Only the typed or
confirmed details are kept. The owner can do the same from a vendor's page.

**From an email.** When a vendor emails the certificate instead, save their reply as an `.eml` file and use "Add a
certificate from an email" on the board. The sender's address is matched to the vendor with that email (case
ignored); the first PDF or photo attached, including one inside a forwarded email, goes through the same reading
and review form as an upload, and the vendor's page then says the certificate came from that email. An unknown
sender or an email with no PDF or photo is refused with a plain message. No mailbox is connected and nothing is
sent.

**4. Reading the certificate.** `app/extract.py` sends the file to Claude (`claude-sonnet-5-5`) with a JSON schema
for the fields: insured name, and for each of general liability, auto, workers' comp and umbrella: insurer, policy
number, start and end dates, limits, and whether the row's "ADDL INSD" and "SUBR WVD" boxes are marked; whether the
Description of Operations says the cover is primary and non-contributory; plus the agent in the "PRODUCER" box (name, email, phone). Photos are straightened (EXIF), shrunk to 2000 px and sent as JPEG; HEIC is
converted first. PDFs are sent as documents by default, so Claude sees the page itself. `COICHASE_PDF_MODE=text`
sends pdfplumber's text instead (cheaper). The default is "document" because one of the public samples (s15) is a
scan with a hidden OCR text layer that reads policy `7040309380` as `7U4U3U9380`: having text doesn't mean the
text is right. Boxes holding placeholders ("Policy Number", "TBD", "xx/xx/xx") are left empty instead of being
copied. Without an API key the app still works; vendors type the details in.

**5. The check** (`app/checks.py`) compares the latest certificate with the vendor's requirements and today's date:

| Status | When | Example reason |
|---|---|---|
| 🔴 Action needed | no certificate; required cover missing; limit below the requirement (even with the umbrella) or not shown; expired; expires today; not started yet; no expiry date; insured name doesn't match or is missing; additional insured, waiver of subrogation or primary and non-contributory required but not shown | "Auto cover is $500k, you require $1M." |
| 🟡 Expiring soon | expires in 1 to 30 days | "General liability cover expires in 21 days (Dec 28, 2026)." |
| 🟡 Check this one by hand | the uploaded file was only partly read (nothing else red) | "Check this one by hand: part of the file couldn't be read (bottom half blurry)." |
| 🟢 Meets requirements | everything required is in place for more than 30 days | "All required cover is in place until Mar 1, 2027." |

Choices worth knowing:
- **Expiry day counts as expired.** Policies usually end at 12:01 AM on the expiry date, so on that day the vendor is red, not yellow.
- **Name matching** ignores case, punctuation and words like Inc, LLC, Co, Corp, The, and treats `&` as "and". "ABC Plumbing, Inc." matches "ABC Plumbing LLC". "ABC Roofing" does not.
- **The umbrella can make up a short limit.** $1M general liability plus a $1M umbrella meets a $2M requirement, the way
  contractors usually buy cover. Only the part of the umbrella above what you require of the umbrella itself counts,
  only while it's in force, and only on top of a limit that is shown. When it's relied on, its dates are checked too,
  and the reasons say so ("...the umbrella makes up the rest of $2M."). The certificate doesn't show which policies the
  umbrella sits over, so this assumes it covers the ones it's used for; and its each-occurrence limit is also used
  against the general liability aggregate.
- **Additional insured, waiver of subrogation, primary and non-contributory.** Each is a per-vendor yes/no. When
  required, the "ADDL INSD" box must be marked on every general liability, auto and umbrella row being checked (the
  workers' comp row has no such box), and the "SUBR WVD" box on every row being checked, workers' comp included.
  Primary and non-contributory has no box, so it must be stated in the Description of Operations box. Anything missing
  turns the vendor red with a reason ("Workers' comp doesn't show a waiver of subrogation for you (the SUBR WVD box
  isn't ticked)."). A marked box is still only a claim: the endorsement is what actually grants it, and even a green
  result says to ask for a copy.
- **A partly read file is never green.** If the reader says part of the page was unreadable (blurry, cut off, covered
  by a stamp), or it found no insured name or no policy end date, or the file couldn't be read at all, the review form
  says so and the saved certificate stays yellow "Check this one by hand", even after the vendor fills in the gaps.
  What was missed is kept on the server, not in the form, so it can't be dropped. The owner clears it with "I've
  checked these details against the certificate" on the vendor's page. Red reasons still win over it.
- Cover you don't require is ignored, even if it's expired, unless the umbrella is relied on.
- Vendors see the same reasons, worded "we require" instead of "you require".

**6. Board.** One card per vendor, red first, then yellow, then green. The headline gives the answer first
("2 vendors need attention."). Green is called "Meets requirements", not "Covered": a certificate is the vendor's
own claim and doesn't prove a policy is active. A vendor's page shows the agent from the certificate and an
"Ask the agent to confirm" button that opens an email to the agent listing the policy numbers and dates. The page
also says to look the agency up yourself if you don't know it, since a forged certificate can carry a fake agent.
"Ask the agent for the certificate" opens an email to the agent on the vendor's last certificate (or with an empty
To: line if there isn't one yet) asking for a certificate that shows your requirements, with the vendor's upload
link. A certificate straight from the agent is harder to fake. When the agent replies, save the reply as `.eml` and
use "Add a certificate from an email": a sender who isn't a vendor is matched through the agent email on exactly one
vendor's last certificate, and the vendor's page then shows which email the certificate came from.

**Compliance report.** "Download compliance report" on the board opens `/report`: every vendor with its status,
every reason, the day its certificate was saved, the report date, and the note that a certificate isn't proof the
policy is active. "Print or save as PDF" opens the browser's print dialog, which saves it as a PDF. It's a
print-styled HTML page rather than a server-made PDF on purpose: no PDF library (WeasyPrint needs GTK on Windows,
ReportLab means laying the page out twice), and the report looks the same on screen and on paper.

**7. Reminders.** On a vendor's page that isn't green, "Email … a reminder" opens your own email app with the
reasons and their upload link already written, so it goes from your address and you can read it first. The app
notes the day you clicked it ("You last reminded them on Dec 7, 2026."); it can't tell whether you then pressed send.
"Write reminder emails" on the board writes one email per non-green vendor into `outbox/` as `.eml` files, with the
reasons and their upload link. **It never sends email.** A vendor reminded in the last 7 days (either way) is skipped
and the board says how many were; change the gap with `COICHASE_REMIND_EVERY_DAYS`. Running it twice on the same day
writes nothing new. For a daily cron job:

```
0 8 * * *  cd /path/to/coichase && .venv/bin/python -m app.reminders
```

### Settings (environment variables)

| Variable | Default | What it does |
|---|---|---|
| `ANTHROPIC_API_KEY` | not set | Turns on automatic reading |
| `COICHASE_PDF_MODE` | `document` | `text` sends pdfplumber text for PDFs instead |
| `COICHASE_OWNER_PASSWORD` | not set | **Required.** Password for the owner pages (any username). Without it they show "set the password" and stay closed. Vendor links never need it. |
| `COICHASE_BASE_URL` | `http://127.0.0.1:8000` | Used in upload links and reminder emails |
| `COICHASE_FROM` | `insurance@your-company.example` | From address in reminder emails |
| `COICHASE_REMIND_EVERY_DAYS` | `7` | Don't write a reminder for a vendor reminded fewer than this many days ago |
| `COICHASE_DB`, `COICHASE_UPLOADS`, `COICHASE_OUTBOX` | `data/coichase.db`, `data/uploads`, `outbox` | Where things are stored |
| `COICHASE_FAKE_EXTRACTOR` | not set | Use the offline fake reader (returns nothing) for demos |

## Putting it online

The app is one Python process with a SQLite file. To let vendors reach their links:

1. **Run it behind HTTPS.** The owner password travels with every request, so never expose plain HTTP.
   The simplest option is [Caddy](https://caddyserver.com), which gets a certificate by itself:
   ```
   coi.your-company.com {
       reverse_proxy 127.0.0.1:8000
   }
   ```
   and start the app bound to localhost only: `python -m uvicorn app.main:create_app --factory --host 127.0.0.1 --port 8000`.
   The proxy must pass the original `Host` header (Caddy does by default); the cross-site check compares against it.
2. **Set** `COICHASE_OWNER_PASSWORD`, `COICHASE_BASE_URL=https://coi.your-company.com` (used in links and emails),
   `COICHASE_FROM`, and `ANTHROPIC_API_KEY`.
3. **Back up the `data/` folder** (the database; uploaded files are deleted once their details are saved, so they don't need a backup). Copying it once a day is enough;
   SQLite's own `.backup` command is safe while the app runs.
4. **Reminders:** add the cron line above. Emails land in `outbox/` for you to send; nothing is sent automatically.

What the app does to stay safe:
- Owner pages need the password and stay closed if none is set. The password is compared in constant time.
- Form posts coming from another website are refused (`Origin` check), so a page elsewhere can't use the owner's saved login.
- Every page sends `Content-Security-Policy` (no inline scripts, no framing), `X-Content-Type-Options: nosniff`,
  `Referrer-Policy: same-origin` (vendor links carry their secret in the URL, so it never goes to other sites) and `Cache-Control: no-store`.
- Requests over about 10 MB are refused before the body is read. Uploads are checked by their first bytes.
- Each vendor link can upload at most 20 files a day, because every upload is a paid Claude call.
- Claude calls time out after 2 minutes with one retry; failures are logged and the vendor gets the manual form.

Not done yet: no multi-user accounts; reminder emails are not sent automatically (you send them from your email app).

### Privacy

The board and the vendor upload page say, in one line, what happens to a file: with `ANTHROPIC_API_KEY` set, it is
sent to Anthropic under its API terms to be read (without the key it isn't sent to any outside service); this app deletes it as
soon as its details are saved, or after 24 hours (checked hourly) if they never are. The saved details (names,
policy numbers, dates, limits, the agent's contact) stay in `data/coichase.db` until you delete the vendor.
Since the file isn't kept, the owner can no longer open the original from the vendor's page; ask the vendor or the
agent for it.

## Tests

`pytest` runs 110 tests, with no network or API key:

- `tests/test_checks.py`: expiry edges (expired yesterday, expires today, tomorrow, in 30 days, in 31 days), limits below / equal / above, aggregate checked separately, limit not shown, missing coverage, workers' comp required with no amount, umbrella making up a short limit (and not when too small, expired, not started, needed for itself, or the limit isn't shown), additional insured, waiver of subrogation (workers' comp included) and primary/non-contributory required, a partly read certificate staying yellow, not-yet-started policy, name match and mismatch, reason wording.
- `tests/test_vendors_csv.py`: good files, Excel BOM, Latin-1, quoted amounts, unknown or missing columns, bad emails, bad or suspiciously small amounts, duplicates, the endorsement columns, unquoted `$1,000,000`, empty files.
- `tests/test_extract.py`: the request sent to Claude (model, schema, fallback setting, image resizing, both PDF modes) using a stub client; refusals; HEIC conversion; cleaning of the model's output; what counts as a partial read.
- `tests/test_app.py`: the whole flow through the web app with a fake reader: import, upload, review, save, check, editing a vendor, a new link, deleting, the additional-insured checkbox, bad links, wrong file types, files over 10 MB, a forged file name, reminders, owner password (wrong and unset), cross-site posts, security headers, oversized requests, the daily upload cap, a partly read upload staying yellow until the owner checks it, duplicate vendor emails refused, reminders skipped within the set days, files deleted on save and after 24 hours, the privacy line, the compliance report, `.eml` intake (vendor or agent sender, unknown sender, no attachment, forwarded email), the ask-the-agent email.

## Accuracy eval

`eval/` holds hand-checked labels for **11 public sample ACORD 25 certificates** published by US cities,
universities, agencies and insurance brokers (source URLs in `eval/labels.json`). I labelled each one by reading
the page image, including zoomed crops where text was small. That is 11 × 22 = 242 fields, 103 of which have a
value; the other 139 are blank or hold a placeholder, which tests whether the reader invents values. The
three "ADDL INSD" boxes and the agent (PRODUCER) fields are not labelled yet, so the eval doesn't score them.

```powershell
.venv\Scripts\python eval\download_samples.py
```
```powershell
.venv\Scripts\python eval\run_eval.py              # PDFs as documents (app default)
```
```powershell
.venv\Scripts\python eval\run_eval.py --pdf-mode text
```
```powershell
.venv\Scripts\python eval\run_eval.py --as-photo   # page rendered to a JPEG first, like a phone upload
```

It reports field accuracy on all fields, accuracy on fields that have a value, how many empty boxes got an
invented value, and documents that were read perfectly, and saves the details to `eval/results-<mode>.json`.

**Results: not run yet.** No `ANTHROPIC_API_KEY` was available while building this, so there are no accuracy
numbers. None are given here on purpose.

Honest limits of this eval set:
- These are *sample* certificates that organisations publish to show vendors what they want. Most are templates
  with placeholders (6 of 11 have no real insured name). Only s15 looks like a certificate a broker actually issued
  (with fictional names). Real certificates from real vendors are messier: phone photos at an angle, stamps,
  ACORD 101 attachments.
- 3 other downloaded samples were left out because they aren't filled certificates (a blank form inside a
  10-page guide, and two requirement templates showing "1M or 2M"). One more URL failed to download.
- 11 documents is small. Treat any number from it as a smoke test, not a measured accuracy.

## Files

```
app/main.py        routes: board, vendors, vendor link, upload, review, save, reminders
app/checks.py      the traffic-light check and plain-English reasons
app/vendors.py     CSV import and amount parsing ("$1M", "500k")
app/extract.py     reading certificates with Claude; offline fake for tests
app/reminders.py   .eml reminders; `python -m app.reminders` for cron
app/intake.py      reading a saved .eml: sender and attached certificate files
app/db.py          SQLite (stdlib sqlite3)
app/templates/     Jinja pages;  app/static/style.css
eval/              labels, download script, eval runner
```
