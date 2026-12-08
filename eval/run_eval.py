"""Field-level accuracy of the Claude extractor on public sample ACORD 25 certificates.

    python eval/run_eval.py                    # PDFs sent as documents (the app's default)
    python eval/run_eval.py --pdf-mode text    # PDFs sent as pdfplumber text
    python eval/run_eval.py --as-photo         # each page rendered to a JPEG first (the phone-photo path)

Needs ANTHROPIC_API_KEY. Writes eval/results-<mode>.json and prints a summary.
"""
import argparse
import io
import json
import os
import re
import sys
import time
from pathlib import Path

import pdfplumber

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app.checks import BOOL_FIELDS, CERT_FIELDS, LIMIT_FIELDS, PRODUCER_FIELDS, normalize_name  # noqa: E402
from app.extract import ClaudeExtractor  # noqa: E402

HERE = Path(__file__).parent
# shortcut: the ADDL INSD, SUBR WVD, primary/non-contributory and PRODUCER boxes aren't hand-labelled yet, so they aren't scored. Label them to score them.
CERT_FIELDS = [f for f in CERT_FIELDS if f not in BOOL_FIELDS + PRODUCER_FIELDS]


def same(field, expected, got):
    if expected is None or got is None:
        return expected is None and got is None
    if field in LIMIT_FIELDS or field.endswith(("_effective", "_expires")):
        return expected == got
    if field == "insured_name" or field.endswith("_insurer"):
        return normalize_name(expected) == normalize_name(got)
    return re.sub(r"[^a-z0-9]", "", expected.lower()) == re.sub(r"[^a-z0-9]", "", got.lower())


def as_photo(pdf_bytes):
    with pdfplumber.open(io.BytesIO(pdf_bytes)) as pdf:
        img = pdf.pages[0].to_image(resolution=150).original.convert("RGB")
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=85)
    return buf.getvalue(), "jpeg"


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--pdf-mode", default="document", choices=["document", "text"])
    parser.add_argument("--as-photo", action="store_true")
    args = parser.parse_args()
    if not os.environ.get("ANTHROPIC_API_KEY"):
        sys.exit("ANTHROPIC_API_KEY is not set, so the eval can't run.")

    mode = "photo" if args.as_photo else args.pdf_mode
    labels = {k: v for k, v in json.loads((HERE / "labels.json").read_text()).items() if not k.startswith("_")}
    extractor = ClaudeExtractor(pdf_mode=args.pdf_mode)
    results, totals = [], {"right": 0, "fields": 0, "filled_right": 0, "filled": 0, "invented": 0, "empty": 0}

    for name, label in labels.items():
        data = (HERE / "samples" / name).read_bytes()
        data, kind = as_photo(data) if args.as_photo else (data, "pdf")
        started = time.time()
        got = extractor.extract(data, kind)
        seconds = round(time.time() - started, 1)
        expected = {f: label["fields"].get(f) for f in CERT_FIELDS}
        wrong = {f: {"expected": expected[f], "got": got[f]} for f in CERT_FIELDS if not same(f, expected[f], got[f])}
        filled = [f for f in CERT_FIELDS if expected[f] is not None]
        empty = [f for f in CERT_FIELDS if expected[f] is None]
        totals["fields"] += len(CERT_FIELDS)
        totals["right"] += len(CERT_FIELDS) - len(wrong)
        totals["filled"] += len(filled)
        totals["filled_right"] += sum(f not in wrong for f in filled)
        totals["empty"] += len(empty)
        totals["invented"] += sum(f in wrong for f in empty)
        results.append({"file": name, "seconds": seconds, "wrong": wrong})
        print(f"{name}: {len(CERT_FIELDS) - len(wrong)}/{len(CERT_FIELDS)} right ({seconds}s)")
        for f, w in wrong.items():
            print(f"    {f}: expected {w['expected']!r}, got {w['got']!r}")

    summary = {
        "mode": mode, "model": extractor.model, "documents": len(labels),
        "all_fields": f"{totals['right']}/{totals['fields']} ({totals['right'] / totals['fields']:.1%})",
        "fields_with_a_value": f"{totals['filled_right']}/{totals['filled']} ({totals['filled_right'] / totals['filled']:.1%})",
        "values_invented_for_empty_boxes": f"{totals['invented']}/{totals['empty']}",
        "documents_fully_right": sum(not r["wrong"] for r in results),
    }
    (HERE / f"results-{mode}.json").write_text(json.dumps({"summary": summary, "documents": results}, indent=2))
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
