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


UMB = {"umb_insurer": "Big Excess", "umb_policy": "UM1", "umb_effective": "2026-01-01",
       "umb_expires": "2027-12-07", "umb_each_occurrence": 1_000_000}


def test_umbrella_makes_up_a_short_limit():
    status, reasons = run(cert(gl_aggregate=1_000_000, **UMB))
    assert status == GREEN
    assert (GREEN, "General liability aggregate is $1M; the umbrella makes up the rest of $2M.") in reasons


def test_umbrella_too_small_or_expired_does_not_help():
    assert run(cert(gl_aggregate=500_000, **UMB))[0] == RED
    assert run(cert(gl_aggregate=1_000_000, **dict(UMB, umb_expires="2026-12-01")))[0] == RED
    assert run(cert(gl_aggregate=1_000_000, **dict(UMB, umb_effective="2027-01-01")))[0] == RED


def test_umbrella_relied_on_expiring_soon_is_yellow():
    status, reasons = run(cert(gl_aggregate=1_000_000, **dict(UMB, umb_expires="2026-12-20")))
    assert status == YELLOW
    assert (YELLOW, "Umbrella cover expires in 13 days (Dec 20, 2026).") in reasons


def test_umbrella_only_counts_above_its_own_requirement():
    reqs = dict(REQS, umb_each_occurrence=1_000_000)
    assert run(cert(gl_aggregate=1_000_000, **UMB), reqs)[0] == RED
    assert run(cert(gl_aggregate=1_000_000, **dict(UMB, umb_each_occurrence=2_000_000)), reqs)[0] == GREEN


def test_umbrella_cannot_stand_in_for_a_missing_limit():
    assert run(cert(gl_aggregate=None, **dict(UMB, umb_each_occurrence=5_000_000)))[0] == RED


def test_additional_insured_required():
    reqs = dict(REQS, additional_insured=True)
    status, reasons = run(cert(), reqs)
    assert status == RED
    assert (RED, "General liability doesn't list you as additional insured (the ADDL INSD box isn't ticked).") in reasons
    assert (RED, "Auto doesn't list you as additional insured (the ADDL INSD box isn't ticked).") in reasons

    status, reasons = run(cert(gl_addl_insd=True, auto_addl_insd=True), reqs)
    assert status == GREEN
    assert "only the endorsement actually grants it" in reasons[-1][1]


def test_additional_insured_not_asked_of_workers_comp_and_ignored_when_not_required():
    reqs = {"wc_el_each_accident": 0, "additional_insured": True}
    wc = cert(wc_insurer="State Fund", wc_policy="WC1", wc_expires="2027-06-01")
    assert run(wc, reqs)[0] == GREEN
    assert run(cert())[0] == GREEN
    assert len(run(wc, reqs)[1]) == 1  # no "additional insured is ticked" note when no row can carry it


def test_waiver_of_subrogation_required_on_every_row_including_workers_comp():
    reqs = dict(REQS, wc_el_each_accident=0, waiver_of_subrogation=True)
    wc = dict(wc_insurer="State Fund", wc_policy="WC1", wc_expires="2027-06-01")
    status, reasons = run(cert(gl_subr_wvd=True, auto_subr_wvd=True, **wc), reqs)
    assert status == RED
    assert reasons == [(RED, "Workers' comp doesn't show a waiver of subrogation for you (the SUBR WVD box isn't ticked).")]

    status, reasons = run(cert(gl_subr_wvd=True, auto_subr_wvd=True, wc_subr_wvd=True, **wc), reqs)
    assert status == GREEN
    assert reasons[-1] == (GREEN, "Waiver of subrogation is shown, but only the endorsement actually grants it: ask for a copy.")


def test_primary_noncontributory_required():
    reqs = dict(REQS, primary_noncontributory=True)
    status, reasons = check("ABC Plumbing LLC", reqs, cert(), TODAY, audience="vendor")
    assert status == RED
    assert reasons == [(RED, "The certificate doesn't say your cover is primary and non-contributory "
                             "(it's usually written in the Description of Operations box).")]
    assert run(cert(primary_noncontributory=True), reqs)[0] == GREEN


def test_all_three_endorsements_share_one_note():
    reqs = dict(REQS, additional_insured=True, waiver_of_subrogation=True, primary_noncontributory=True)
    rows = {f"{c}_{box}": True for c in ("gl", "auto") for box in ("addl_insd", "subr_wvd")}
    status, reasons = check("ABC Plumbing LLC", reqs, cert(primary_noncontributory=True, **rows), TODAY, audience="vendor")
    assert status == GREEN
    assert reasons[-1] == (GREEN, "Additional insured and waiver of subrogation and primary and non-contributory wording "
                                  "are shown, but only the endorsements actually grant them: please send us copies too.")


def test_endorsements_not_required_are_ignored():
    assert run(cert(), dict(REQS, waiver_of_subrogation=None, primary_noncontributory=None))[0] == GREEN


def test_partly_read_is_yellow_never_green_and_red_still_wins():
    status, reasons = run(cert(partly_read=["the insured name couldn't be read"]))
    assert status == YELLOW
    assert reasons[0] == (YELLOW, "Check this one by hand: the insured name couldn't be read.")
    assert run(cert(expires_in_days=-1, partly_read=["x"]))[0] == RED
