"""Read the owner's vendor list (CSV) and requirement amounts."""
import csv
import io
import re

# CSV column -> requirement field used by checks.py
COLUMNS = {
    "gl_each_occurrence": "gl_each_occurrence",
    "gl_aggregate": "gl_aggregate",
    "auto": "auto_combined_single",
    "workers_comp": "wc_el_each_accident",
    "umbrella": "umb_each_occurrence",
}
# yes/blank columns: the certificate must show these in the owner's favour
FLAGS = ["additional_insured", "waiver_of_subrogation", "primary_noncontributory"]
REQ_FIELDS = list(COLUMNS.values()) + FLAGS
EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
YES = {"yes", "y", "required", "statutory"}
NO = {"", "no", "n", "none", "n/a", "na", "0", "-"}


def parse_amount(text, allow_yes=False):
    """'$1,000,000' / '1M' / '500k' -> int dollars. Blank or 'no' -> None. 'yes' -> 0 if allowed."""
    value = (text or "").strip().lower()
    if value in NO:
        return None
    if allow_yes and value in YES:
        return 0
    match = re.fullmatch(r"\$?\s*([\d,]*\.?\d+)\s*([km]?)", value)
    if not match:
        raise ValueError(f"“{text.strip()}” isn't an amount (try 1000000, $1M or 500k)")
    number = float(match.group(1).replace(",", ""))
    number = int(number * {"": 1, "k": 1_000, "m": 1_000_000}[match.group(2)])
    if 0 < number < 1_000:
        raise ValueError(f"“{text.strip()}” looks too small (did you mean {text.strip()}M?)")
    return number or None


def parse_vendors_csv(raw: bytes):
    """Return (vendors, errors). If there are any errors, nothing should be imported."""
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("latin-1")
    reader = csv.DictReader(io.StringIO(text))
    if not reader.fieldnames:
        return [], ["The file is empty."]

    headers = [h.strip().lower() for h in reader.fieldnames]
    errors = [f"Unknown column “{h}”." for h in headers if h and h not in COLUMNS and h not in ["name", "email"] + FLAGS]
    missing = [c for c in ("name", "email") if c not in headers]
    if missing:
        errors.append(f"Missing column{'s' if len(missing) > 1 else ''}: {', '.join(missing)}.")
    if errors:
        return [], errors

    vendors, seen = [], set()
    for line, row in enumerate(reader, start=2):
        if any(v.strip() for v in row.get(None) or []):  # DictReader puts surplus values under None
            errors.append(f"Row {line}: has more values than there are columns. "
                          f"Write amounts like 1M, or put \"$1,000,000\" in quotes.")
            continue
        row = {(k or "").strip().lower(): (v or "").strip() for k, v in row.items() if k}
        if not any(row.values()):
            continue
        vendor, row_errors = parse_vendor(row)
        errors += [f"Row {line}: {e}" for e in row_errors]
        if vendor["email"] in seen:
            errors.append(f"Row {line}: {vendor['email']} appears twice in the file.")
        seen.add(vendor["email"])
        vendors.append(vendor)

    if not vendors and not errors:
        errors.append("The file has a header row but no vendors.")
    return ([] if errors else vendors), errors


def parse_vendor(row):
    """One vendor from a dict of CSV columns (also used by the add-one-vendor form)."""
    name, email = (row.get("name") or "").strip(), (row.get("email") or "").strip().lower()
    errors = []
    if not name:
        errors.append("name is empty.")
    if not EMAIL.match(email):
        errors.append(f"“{email}” doesn't look like an email address.")
    requirements = {}
    for column, field in COLUMNS.items():
        try:
            requirements[field] = parse_amount(row.get(column) or "", allow_yes=column == "workers_comp")
        except ValueError as e:
            errors.append(f"{column}: {e}.")
    for column in FLAGS:
        flag = (row.get(column) or "").strip().lower()
        requirements[column] = True if flag in YES else None
        if flag not in YES | NO:
            errors.append(f"{column}: write yes, or leave it blank.")
    return {"name": name, "email": email, "requirements": requirements}, errors
