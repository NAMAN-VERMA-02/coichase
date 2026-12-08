"""Compare a certificate against a vendor's requirements and today's date."""
import re
from datetime import date

GREEN, YELLOW, RED = "green", "yellow", "red"
SOON_DAYS = 30

# code -> (plain name, [(limit field, how to say that limit)])
COVERAGES = {
    "gl": ("General liability", [
        ("each_occurrence", "General liability per occurrence"),
        ("aggregate", "General liability aggregate"),
    ]),
    "auto": ("Auto", [("combined_single", "Auto cover")]),
    "wc": ("Workers' comp", [("el_each_accident", "Workers' comp employer's liability")]),
    "umb": ("Umbrella", [("each_occurrence", "Umbrella cover")]),
}

LIMIT_FIELDS = [f"{code}_{limit}" for code, (_, limits) in COVERAGES.items() for limit, _ in limits]
CERT_FIELDS = ["insured_name"] + [
    f"{code}_{part}"
    for code, (_, limits) in COVERAGES.items()
    for part in ["insurer", "policy", "effective", "expires"] + [limit for limit, _ in limits]
]
# The ADDL INSD box on an ACORD 25. The workers' comp row has none.
ADDL_FIELDS = [f"{code}_addl_insd" for code in ("gl", "auto", "umb")]
# The SUBR WVD box: every row has one, workers' comp included.
SUBR_FIELDS = [f"{code}_subr_wvd" for code in COVERAGES]
# Primary and non-contributory has no box; it's written in the Description of Operations.
BOOL_FIELDS = ADDL_FIELDS + SUBR_FIELDS + ["primary_noncontributory"]
CERT_FIELDS += BOOL_FIELDS
# The PRODUCER box: the insurance agent who can confirm the policies are real and active.
PRODUCER_FIELDS = ["producer_name", "producer_email", "producer_phone"]
CERT_FIELDS += PRODUCER_FIELDS

NAME_NOISE = {"inc", "incorporated", "llc", "ltd", "limited", "co", "corp", "corporation",
              "company", "the", "lp", "llp", "pc", "pllc", "dba"}


def money(amount):
    if amount >= 1_000_000:
        return f"${amount / 1_000_000:g}M"
    if amount >= 1_000:
        return f"${amount / 1_000:g}k"
    return f"${amount:,}"


def nice_date(d):
    return f"{d:%b} {d.day}, {d.year}"


def normalize_name(name):
    text = re.sub(r"[.']", "", (name or "").lower())  # "L.L.C." -> "llc", "Joe's" -> "joes"
    words = re.sub(r"[^a-z0-9&]", " ", text).replace("&", " and ").split()
    return " ".join(w for w in words if w not in NAME_NOISE)


def parse_date(value):
    try:
        return date.fromisoformat(value) if value else None
    except ValueError:
        return None


def active(cert, code, today):
    effective, expires = parse_date(cert.get(f"{code}_effective")), parse_date(cert.get(f"{code}_expires"))
    return bool(expires and expires > today and not (effective and effective > today))


def check(vendor_name, requirements, cert, today, audience="owner"):
    """Return (status, [(level, reason), ...]).

    requirements maps limit fields (e.g. "auto_combined_single") to a dollar amount,
    0 for "required but any amount", or None for "not required"; and the flags in vendors.FLAGS to truthy or None.
    Reasons at GREEN level are notes that don't change the status.
    """
    owner = audience == "owner"
    need = "you require" if owner else "we require"
    if not cert:
        return RED, [(RED, "No certificate on file yet.")]

    reasons, notes = [], []
    insured = (cert.get("insured_name") or "").strip()
    if not insured:
        reasons.append((RED, "The certificate doesn't show who is insured."))
    elif normalize_name(insured) != normalize_name(vendor_name):
        reasons.append((RED, f"The certificate is for “{insured}”, not “{vendor_name}”."))

    # Umbrella beyond what is required of it can make up a shortfall in the limits under it.
    umb_spare = 0
    if active(cert, "umb", today):
        umb_spare = max((cert.get("umb_each_occurrence") or 0) - (requirements.get("umb_each_occurrence") or 0), 0)

    shown = []
    for code, (cover, limits) in COVERAGES.items():
        required = {f: requirements.get(f"{code}_{f}") for f, _ in limits}
        if all(v is None for v in required.values()):
            continue
        parts = [cert.get(f"{code}_{p}") for p in ("insurer", "policy", "effective", "expires")]
        if not any(parts + [cert.get(f"{code}_{f}") for f, _ in limits]):
            amounts = [money(v) for v in required.values() if v]
            wanted = f" {need.capitalize()} {' / '.join(amounts)}." if amounts else ""
            reasons.append((RED, f"No {cover.lower()} cover on the certificate.{wanted}"))
            continue
        shown.append(code)
        for field, label in limits:
            wanted, have = required[field], cert.get(f"{code}_{field}")
            if not wanted:
                continue
            if not have:
                reasons.append((RED, f"{label} limit isn't shown, {need} {money(wanted)}."))
            elif have < wanted and code != "umb" and have + umb_spare >= wanted:
                notes.append((GREEN, f"{label} is {money(have)}; the umbrella makes up the rest of {money(wanted)}."))
            elif have < wanted:
                reasons.append((RED, f"{label} is {money(have)}, {need} {money(wanted)}."))

    if notes and "umb" not in shown:  # so far the only notes are umbrella top-ups
        shown.append("umb")  # relied on, so its dates matter too

    earliest_expiry = None
    for code in shown:
        cover = COVERAGES[code][0]
        effective = parse_date(cert.get(f"{code}_effective"))
        expires = parse_date(cert.get(f"{code}_expires"))
        if effective and effective > today:
            reasons.append((RED, f"{cover} cover doesn't start until {nice_date(effective)}."))
        if not expires:
            reasons.append((RED, f"{cover} cover has no expiry date."))
            continue
        days_left = (expires - today).days
        # Policies end at 12:01 AM on the expiry date, so that day already counts as expired.
        if days_left < 0:
            reasons.append((RED, f"{cover} cover expired on {nice_date(expires)}."))
        elif days_left == 0:
            reasons.append((RED, f"{cover} cover expires today ({nice_date(expires)})."))
        elif days_left <= SOON_DAYS:
            when = "tomorrow" if days_left == 1 else f"in {days_left} days"
            reasons.append((YELLOW, f"{cover} cover expires {when} ({nice_date(expires)})."))
        if earliest_expiry is None or expires < earliest_expiry:
            earliest_expiry = expires

    holder = "you" if owner else "us"
    granted = []  # what the certificate shows, which only an endorsement actually grants
    for flag, suffix, wording, box in [
        ("additional_insured", "addl_insd", f"list {holder} as additional insured", "ADDL INSD"),
        ("waiver_of_subrogation", "subr_wvd", f"show a waiver of subrogation for {holder}", "SUBR WVD"),
    ]:
        if not requirements.get(flag):
            continue
        can_show = [code for code in shown if f"{code}_{suffix}" in BOOL_FIELDS]
        missing = [code for code in can_show if not cert.get(f"{code}_{suffix}")]
        for code in missing:
            reasons.append((RED, f"{COVERAGES[code][0]} doesn't {wording} (the {box} box isn't ticked)."))
        if can_show and not missing:
            granted.append(flag.replace("_", " "))
    if requirements.get("primary_noncontributory"):
        if cert.get("primary_noncontributory"):
            granted.append("primary and non-contributory wording")
        else:
            reasons.append((RED, f"The certificate doesn't say {'their' if owner else 'your'} cover is primary and "
                                 f"non-contributory (it's usually written in the Description of Operations box)."))
    if granted:
        one = len(granted) == 1
        what = " and ".join(granted)
        notes.append((GREEN, f"{what[0].upper()}{what[1:]} {'is' if one else 'are'} shown, but only the "
                             f"endorsement{'' if one else 's'} actually grant{'s it' if one else ' them'}: "
                             + (("ask for a copy." if one else "ask for copies.") if owner
                                else ("please send us a copy too." if one else "please send us copies too."))))

    if cert.get("partly_read"):  # the file was only partly read, so a person has to compare it
        who = "Check this one by hand" if owner else "We'll check this one by hand"
        reasons.insert(0, (YELLOW, f"{who}: {'; '.join(cert['partly_read'])}."))

    reds = [r for r in reasons if r[0] == RED]
    yellows = [r for r in reasons if r[0] == YELLOW]
    if reds:
        return RED, reds + yellows + notes
    if yellows:
        return YELLOW, yellows + notes
    if earliest_expiry:
        return GREEN, [(GREEN, f"All required cover is in place until {nice_date(earliest_expiry)}.")] + notes
    return GREEN, [(GREEN, "Certificate is on file. No cover is required for this vendor.")] + notes
