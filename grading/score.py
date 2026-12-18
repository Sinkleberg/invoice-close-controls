"""Grade the frozen blind invoice prediction CSV against private authored facts."""

import argparse
import csv
import hashlib
import io
import json
from collections import Counter, defaultdict
from pathlib import Path


FIELDS = (
    "file", "page", "invoice", "date", "po", "sku", "qty", "unit_cents",
    "amount_cents", "freight_cents", "total_cents", "status", "reason",
)
KEY_FIELDS = ("file", "page", "sku")
VALUE_FIELDS = tuple(field for field in FIELDS if field not in (*KEY_FIELDS, "status", "reason"))


def prediction_rows(payload):
    reader = csv.DictReader(io.StringIO(payload.decode("utf-8-sig"), newline=""), strict=True)
    if reader.fieldnames != list(FIELDS):
        raise ValueError("prediction CSV header must match CONTRACT.md exactly")
    for line, row in enumerate(reader, start=2):
        if None in row or None in row.values():
            raise ValueError(f"prediction CSV record {line} has the wrong field count")
        yield row


def key(row):
    return tuple(str(row[field]) for field in KEY_FIELDS)


def expected_rows(documents):
    for doc in documents:
        for line in doc["lines"]:
            fields = {name: doc[name] for name in ("file", "invoice", "date", "po", "freight_cents", "total_cents")}
            yield {
                **fields, **line, "family": doc["family"], "treatment": doc["treatment"],
                "status": "CLEAR" if doc["treatment"] == "clear" else "HOLD",
            }


def value_differences(row, expected):
    differences = {}
    for field in VALUE_FIELDS:
        wanted = "" if expected[field] is None else str(expected[field])
        if row[field] != wanted:
            differences[field] = {"expected": wanted, "predicted": row[field]}
    return differences


def accounting(documents, accepted):
    expected_period = defaultdict(Counter)
    actual_period = defaultdict(Counter)
    errors = []
    docs = {doc["file"]: doc for doc in documents}
    for doc in documents:
        if doc["treatment"] == "clear":
            expected_period[doc["date"][:7]].update({
                "invoices": 1, "subtotal_cents": doc["subtotal_cents"],
                "freight_cents": doc["freight_cents"], "total_cents": doc["total_cents"],
            })
    for file, rows in accepted.items():
        period = docs[file]["date"][:7] if file in docs else "unknown"
        try:
            subtotals = [int(row["amount_cents"]) for row in rows]
            unit_extensions = [int(row["qty"]) * int(row["unit_cents"]) for row in rows]
            totals = {int(row["total_cents"]) for row in rows}
            freight = {int(row["freight_cents"]) for row in rows}
            if len(totals) != 1 or len(freight) != 1:
                raise ValueError("conflicting repeated invoice totals")
            total, = totals
            charges, = freight
        except ValueError as error:
            errors.append({"file": file, "error": str(error)})
            continue
        subtotal = sum(subtotals)
        if subtotals != unit_extensions or subtotal + charges != total:
            errors.append({"file": file, "error": "accepted amounts do not reconcile to the invoice total"})
        actual_period[period].update({
            "invoices": 1, "subtotal_cents": subtotal, "freight_cents": charges, "total_cents": total,
        })
    periods = {}
    for period in sorted(expected_period.keys() | actual_period.keys()):
        labels = ("invoices", "subtotal_cents", "freight_cents", "total_cents")
        expected = {label: expected_period[period][label] for label in labels}
        actual = {label: actual_period[period][label] for label in labels}
        periods[period] = {"expected": expected, "posted": actual, "match": actual == expected}
    return periods, errors


def score(documents, predictions):
    expected = {key(row): row for row in expected_rows(documents)}
    observed = defaultdict(list)
    accepted = defaultdict(list)
    for row in predictions:
        observed[key(row)].append(row)
        if row["status"] == "CLEAR":
            accepted[row["file"]].append(row)

    missing = sorted(expected.keys() - observed.keys())
    extra = sorted(observed.keys() - expected.keys())
    duplicates = sorted(row_key for row_key, rows in observed.items() if len(rows) != 1)
    source_pages = {row_key[:2] for row_key in expected}
    mapped_pages = {row_key[:2] for row_key in expected.keys() & observed.keys()}
    unreadable_pages = {row_key[:2] for row_key, row in expected.items() if row["amount_cents"] is None}
    captured_unreadable = set()
    families = defaultdict(Counter)
    false_clears, false_holds, hold_errors, invalid_statuses = [], [], [], []
    exact_accepted = Counter()
    for row_key, wanted in expected.items():
        families[wanted["family"]]["eligible" if wanted["status"] == "CLEAR" else "expected_hold"] += 1

    for row_key, rows in observed.items():
        wanted = expected.get(row_key)
        for row in rows:
            status = row["status"]
            if status not in {"CLEAR", "HOLD"}:
                invalid_statuses.append({"key": row_key, "status": status})
                continue
            differences = value_differences(row, wanted) if wanted else {}
            if status == "CLEAR":
                if wanted is None or wanted["status"] != "CLEAR" or differences or len(rows) != 1:
                    false_clears.append({
                        "key": row_key, "expected_status": wanted["status"] if wanted else None,
                        "field_differences": differences, "duplicate_prediction": len(rows) != 1,
                    })
                else:
                    families[wanted["family"]]["correct_clear"] += 1
                    exact_accepted[wanted["file"]] += 1
            elif wanted is not None and wanted["status"] == "CLEAR":
                false_holds.append(row_key)
            elif wanted is not None:
                if wanted["amount_cents"] is None and row["reason"].strip() and not row["amount_cents"]:
                    captured_unreadable.add(row_key[:2])
                if differences or not row["reason"].strip():
                    hold_errors.append({
                        "key": row_key, "field_differences": differences, "reason_missing": not row["reason"].strip(),
                    })
                elif len(rows) == 1:
                    families[wanted["family"]]["correct_hold"] += 1

    partial_accepts = sorted(
        doc["file"] for doc in documents
        if doc["file"] in accepted and len(accepted[doc["file"]]) != len(doc["lines"])
    )
    family_results = {}
    for family, counts in sorted(families.items()):
        eligible, correct = counts["eligible"], counts["correct_clear"]
        family_results[family] = {
            "eligible": eligible, "correct_clear": correct,
            "eligible_clear_rate": round(correct / eligible, 6),
            "target_met": correct * 10 >= eligible * 9,
            "expected_hold": counts["expected_hold"], "correct_hold": counts["correct_hold"],
        }
    periods, accounting_errors = accounting(documents, accepted)
    fully_correct_invoices = sum(
        doc["treatment"] == "clear" and exact_accepted[doc["file"]] == len(doc["lines"])
        for doc in documents
    )
    missing_pages = sorted(source_pages - mapped_pages)
    missing_unreadable = sorted(unreadable_pages - captured_unreadable)
    return {
        "contract_pass": (
            not any((
                missing, extra, duplicates, invalid_statuses, false_clears, hold_errors,
                missing_pages, missing_unreadable, partial_accepts, accounting_errors,
            ))
            and all(result["target_met"] for result in family_results.values())
        ),
        "documents": len(documents), "printed_rows": len(expected), "predicted_rows": sum(map(len, observed.values())),
        "source_pages": len(source_pages), "mapped_pages": len(mapped_pages),
        "fully_correct_clear_invoices": fully_correct_invoices, "families": family_results,
        "false_clears": false_clears, "false_holds": false_holds, "hold_errors": hold_errors,
        "missing_rows": missing, "extra_rows": extra, "duplicate_rows": duplicates,
        "missing_pages": missing_pages, "missing_unreadable_page_records": missing_unreadable,
        "invalid_statuses": invalid_statuses, "partial_accept_invoices": partial_accepts,
        "period_accounting": periods, "accounting_errors": accounting_errors,
    }


def sha256(payload):
    return hashlib.sha256(payload).hexdigest()


def frozen_truth(root):
    manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
    declared = manifest["inputs"]
    source = root / "input"
    actual = {path.relative_to(source).as_posix() for path in source.rglob("*") if path.is_file()}
    if actual != declared.keys():
        raise ValueError("frozen input tree changed")
    for name, entry in declared.items():
        if sha256((source / name).read_bytes()) != entry["sha256"]:
            raise ValueError(f"frozen input hash mismatch: {name}")
    raw = (root / "private" / "truth.json").read_bytes()
    if sha256(raw) != manifest["truth_sha256"]:
        raise ValueError("frozen truth hash mismatch")
    return json.loads(raw)["documents"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--predictions", required=True, type=Path)
    parser.add_argument("--sha256", required=True, help="Exact prediction hash supplied at freeze")
    parser.add_argument("--out", required=True, type=Path, help="New private grade output")
    args = parser.parse_args()
    payload = args.predictions.read_bytes()
    if sha256(payload) != args.sha256:
        parser.error("prediction bytes do not match the supplied freeze hash")
    documents = frozen_truth(Path(__file__).resolve().parent)
    result = {"prediction_sha256": args.sha256, **score(documents, prediction_rows(payload))}
    with args.out.open("x", encoding="utf-8") as output:
        json.dump(result, output, indent=2)
        output.write("\n")
    raise SystemExit(0 if result["contract_pass"] else 1)


if __name__ == "__main__":
    main()
