import pytest

from app.vendors import parse_amount, parse_vendors_csv

HEADER = "name,email,gl_each_occurrence,gl_aggregate,auto,workers_comp,umbrella\n"


def parse(text):
    return parse_vendors_csv(text.encode())


def test_good_file():
    vendors, errors = parse(HEADER + "ABC Plumbing LLC,Office@ABC.com,1M,2M,,yes,\n"
                                     "Sparks,jo@sparks.com,1000000,2000000,500k,1M,5M\n")
    assert errors == []
    assert vendors == [
        {"name": "ABC Plumbing LLC", "email": "office@abc.com", "requirements": {
            "gl_each_occurrence": 1_000_000, "gl_aggregate": 2_000_000, "auto_combined_single": None,
            "wc_el_each_accident": 0, "umb_each_occurrence": None, "additional_insured": None,
            "waiver_of_subrogation": None, "primary_noncontributory": None}},
        {"name": "Sparks", "email": "jo@sparks.com", "requirements": {
            "gl_each_occurrence": 1_000_000, "gl_aggregate": 2_000_000, "auto_combined_single": 500_000,
            "wc_el_each_accident": 1_000_000, "umb_each_occurrence": 5_000_000, "additional_insured": None,
            "waiver_of_subrogation": None, "primary_noncontributory": None}},
    ]


def test_unquoted_comma_amount_is_an_error_not_a_silent_misread():
    vendors, errors = parse(HEADER + "ABC,a@abc.com,$1,000,000,$2,000,000,1M,yes,5M\n")
    assert vendors == []
    assert errors == ['Row 2: has more values than there are columns. Write amounts like 1M, or put "$1,000,000" in quotes.']
    # Same mistake where the surplus values happen to be blank: "$1" is caught as too small.
    vendors, errors = parse(HEADER + "ABC,a@abc.com,$1,000,000,2M,,,\n")
    assert vendors == []
    assert errors[0] == "Row 2: gl_each_occurrence: “$1” looks too small (did you mean $1M?)."


def test_quoted_amounts_and_yes():
    vendors, errors = parse(HEADER + 'ABC,a@abc.com,"$1,000,000","$2,000,000",1M,yes,\n')
    assert errors == []
    assert vendors[0]["requirements"] == {
        "gl_each_occurrence": 1_000_000, "gl_aggregate": 2_000_000, "auto_combined_single": 1_000_000,
        "wc_el_each_accident": 0, "umb_each_occurrence": None, "additional_insured": None,
        "waiver_of_subrogation": None, "primary_noncontributory": None}


def test_additional_insured_column():
    vendors, errors = parse("name,email,additional_insured\nA,a@a.com,Yes\nB,b@b.com,\n")
    assert errors == []
    assert [v["requirements"]["additional_insured"] for v in vendors] == [True, None]
    assert parse("name,email,additional_insured\nA,a@a.com,maybe\n")[1] == [
        "Row 2: additional_insured: write yes, or leave it blank."]


def test_excel_bom_and_header_case():
    vendors, errors = parse_vendors_csv("﻿Name,EMAIL,Auto\nABC,a@abc.com,1M\n".encode("utf-8"))
    assert errors == []
    assert vendors[0]["requirements"]["auto_combined_single"] == 1_000_000


def test_missing_columns():
    assert parse("name,phone\nABC,555\n") == ([], ["Unknown column “phone”.", "Missing column: email."])
    assert parse("name\nABC\n") == ([], ["Missing column: email."])


def test_typo_in_column_name_is_caught():
    _, errors = parse("name,email,umbrela\nABC,a@abc.com,1M\n")
    assert errors == ["Unknown column “umbrela”."]


def test_row_errors_are_numbered_and_nothing_imported():
    vendors, errors = parse(HEADER + "ABC,a@abc.com,1M,2M,,,\n"
                                     ",b@b.com,,,,,\n"
                                     "Bad Email,not-an-email,,,,,\n"
                                     "Bad Amount,c@c.com,lots,,,,\n"
                                     "Dup,A@abc.com,,,,,\n")
    assert vendors == []
    assert errors == [
        "Row 3: name is empty.",
        "Row 4: “not-an-email” doesn't look like an email address.",
        "Row 5: gl_each_occurrence: “lots” isn't an amount (try 1000000, $1M or 500k).",
        "Row 6: a@abc.com appears twice in the file.",
    ]


def test_blank_lines_skipped_and_empty_files():
    vendors, errors = parse(HEADER + "\nABC,a@abc.com,,,,,\n,,,,,,\n")
    assert errors == [] and len(vendors) == 1
    assert parse("") == ([], ["The file is empty."])
    assert parse(HEADER) == ([], ["The file has a header row but no vendors."])


def test_latin1_file():
    vendors, errors = parse_vendors_csv("name,email\nCaf\xe9 Builders,a@cafe.com\n".encode("latin-1"))
    assert errors == [] and vendors[0]["name"] == "Café Builders"


@pytest.mark.parametrize("text, value", [
    ("1000000", 1_000_000), ("$1,000,000", 1_000_000), ("1M", 1_000_000), ("1.5m", 1_500_000),
    ("500k", 500_000), ("$ 500K", 500_000), ("", None), ("no", None), ("0", None), ("N/A", None),
])
def test_parse_amount(text, value):
    assert parse_amount(text) == value


def test_parse_amount_yes_only_where_allowed():
    assert parse_amount("yes", allow_yes=True) == 0
    with pytest.raises(ValueError):
        parse_amount("yes")
    with pytest.raises(ValueError):
        parse_amount("1M2")
    with pytest.raises(ValueError):
        parse_amount("$500")


def test_endorsement_columns():
    head = "name,email,waiver_of_subrogation,primary_noncontributory\n"
    vendors, errors = parse(head + "ABC,a@abc.com,yes,\n")
    assert errors == []
    assert vendors[0]["requirements"]["waiver_of_subrogation"] is True
    assert vendors[0]["requirements"]["primary_noncontributory"] is None
    assert parse(head + "ABC,a@abc.com,maybe,\n")[1] == ["Row 2: waiver_of_subrogation: write yes, or leave it blank."]
