from datetime import date, timedelta

import pytest

from app.checks import GREEN, RED, YELLOW, check, money, normalize_name

TODAY = date(2026, 12, 7)
REQS = {"gl_each_occurrence": 1_000_000, "gl_aggregate": 2_000_000, "auto_combined_single": 1_000_000,
        "wc_el_each_accident": None, "umb_each_occurrence": None}


def cert(expires_in_days=365, **overrides):
    expires = (TODAY + timedelta(days=expires_in_days)).isoformat()
    data = {
        "insured_name": "ABC Plumbing LLC",
        "gl_insurer": "Valley Forge", "gl_policy": "GL1", "gl_effective": "2026-01-01", "gl_expires": expires,
        "gl_each_occurrence": 1_000_000, "gl_aggregate": 2_000_000,
        "auto_insurer": "Valley Forge", "auto_policy": "CA1", "auto_effective": "2026-01-01", "auto_expires": expires,
        "auto_combined_single": 1_000_000,
    }
    data.update(overrides)
    return data


def run(c, reqs=REQS, name="ABC Plumbing LLC"):
    return check(name, reqs, c, TODAY)


def test_all_good():
    status, reasons = run(cert())
    assert status == GREEN
    assert reasons == [(GREEN, "All required cover is in place until Dec 7, 2027.")]


@pytest.mark.parametrize("days, status", [(-1, RED), (0, RED), (1, YELLOW), (30, YELLOW), (31, GREEN)])
def test_expiry_edges(days, status):
    assert run(cert(expires_in_days=days))[0] == status


def test_reason_texts_for_dates():
    assert (RED, "General liability cover expired on Dec 6, 2026.") in run(cert(expires_in_days=-1))[1]
    assert (RED, "Auto cover expires today (Dec 7, 2026).") in run(cert(expires_in_days=0))[1]
    assert (YELLOW, "Auto cover expires in 30 days (Jan 6, 2027).") in run(cert(expires_in_days=30))[1]
    assert (YELLOW, "Auto cover expires tomorrow (Dec 8, 2026).") in run(cert(expires_in_days=1))[1]


def test_one_cover_expiring_soon_is_yellow_even_if_other_is_fine():
    status, reasons = run(cert(auto_expires=(TODAY + timedelta(days=10)).isoformat()))
    assert status == YELLOW
    assert reasons == [(YELLOW, "Auto cover expires in 10 days (Dec 17, 2026).")]


@pytest.mark.parametrize("limit, status", [(999_999, RED), (1_000_000, GREEN), (5_000_000, GREEN)])
def test_limit_below_equal_above(limit, status):
    assert run(cert(auto_combined_single=limit))[0] == status


def test_limit_below_reason_is_plain_english():
    status, reasons = run(cert(auto_combined_single=500_000))
    assert reasons == [(RED, "Auto cover is $500k, you require $1M.")]


def test_vendor_sees_we_require():
    _, reasons = check("ABC Plumbing LLC", REQS, cert(auto_combined_single=500_000), TODAY, audience="vendor")
    assert reasons == [(RED, "Auto cover is $500k, we require $1M.")]


def test_gl_aggregate_checked_separately():
    _, reasons = run(cert(gl_aggregate=1_000_000))
    assert reasons == [(RED, "General liability aggregate is $1M, you require $2M.")]


def test_limit_not_shown():
    _, reasons = run(cert(auto_combined_single=None))
    assert reasons == [(RED, "Auto cover limit isn't shown, you require $1M.")]


def test_missing_required_coverage():
    c = cert()
    for key in [k for k in c if k.startswith("auto_")]:
        c[key] = None
    status, reasons = run(c)
    assert status == RED
    assert reasons == [(RED, "No auto cover on the certificate. You require $1M.")]


def test_workers_comp_required_without_amount():
    reqs = dict(REQS, wc_el_each_accident=0)
    assert run(cert(), reqs)[1] == [(RED, "No workers' comp cover on the certificate.")]
    with_wc = cert(wc_insurer="State Fund", wc_policy="WC1", wc_expires="2027-06-01")
    assert run(with_wc, reqs)[0] == GREEN


def test_coverage_not_required_is_ignored():
    assert run(cert(umb_expires="2020-01-01", umb_each_occurrence=1))[0] == GREEN


def test_missing_expiry_date():
    assert (RED, "Auto cover has no expiry date.") in run(cert(auto_expires=None))[1]


def test_not_started_yet():
    _, reasons = run(cert(gl_effective="2027-01-01"))
    assert reasons == [(RED, "General liability cover doesn't start until Jan 1, 2027.")]


def test_no_certificate():
    assert run(None) == (RED, [(RED, "No certificate on file yet.")])


@pytest.mark.parametrize("on_cert", ["ABC Plumbing, Inc.", "abc plumbing", "The ABC Plumbing Co.", "ABC  PLUMBING LLC"])
def test_name_matches_despite_punctuation_and_suffixes(on_cert):
    assert run(cert(insured_name=on_cert))[0] == GREEN


def test_name_mismatch():
    status, reasons = run(cert(insured_name="ABC Roofing LLC"))
    assert status == RED
    assert reasons == [(RED, "The certificate is for “ABC Roofing LLC”, not “ABC Plumbing LLC”.")]


def test_name_missing():
    assert run(cert(insured_name=None))[1] == [(RED, "The certificate doesn't show who is insured.")]


def test_red_reasons_listed_before_yellow():
    _, reasons = run(cert(auto_expires=(TODAY + timedelta(days=5)).isoformat(), gl_each_occurrence=500_000))
    assert [level for level, _ in reasons] == [RED, YELLOW]


def test_helpers():
    assert money(1_000_000) == "$1M"
    assert money(1_500_000) == "$1.5M"
    assert money(500_000) == "$500k"
    assert money(750) == "$750"
    assert normalize_name("Smith & Sons, L.L.C.") == normalize_name("Smith and Sons")
