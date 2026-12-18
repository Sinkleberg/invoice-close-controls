"""Build typed report inputs from the frozen CSV and its separate page audit."""
from collections import defaultdict
import argparse
import csv
import hashlib
import json
from pathlib import Path

FIELDS = ("qty", "unit_cents", "amount_cents", "freight_cents", "total_cents")


def main(predictions, audit, output):
    lines = []
    with predictions.open(encoding="utf8", newline="") as source:
        for row in csv.DictReader(source):
            lines.append({**row, "page": int(row["page"]),
                          **{field: int(row[field]) if row[field] else None for field in FIELDS}})
    docs = defaultdict(list)
    for row in lines:
        docs[row["file"]].append(row)
    pages = {}
    for line in audit.read_text(encoding="utf8").splitlines():
        page = json.loads(line)
        key = page["file"], page["page"]
        if key in pages:
            raise ValueError("More than one audit record for a page")
        pages[key] = page

    # Link all line rows to their file and physical page, and link recognized SKUs
    # to their position in the separate page audit where possible.
    for row in lines:
        page = pages[row["file"], row["page"]]
        matches = [item for item in page["items"] if row["sku"] and row["sku"] == item["sku"]]
        (item,) = matches if len(matches) == 1 else ({},)
        row["source_line"] = item.get("line")
        row["source_box"] = item.get("box")
        row["source_method"] = page["mode"]
        source = next((line for line in page["raw_lines"] if line["line"] == row["source_line"]), {})
        row["digit_check"] = any(read.get("isolated_digit_check")
                                 for read in source.get("numeric_reread", {}).values())
        row["short_reason"] = row["reason"].replace("|", ", ").replace("_", " ")

    invoices = []
    for file, items in docs.items():
        observed_pages = sorted({row["page"] for row in items})
        first = items[0]
        final_page = pages[file, observed_pages[-1]]
        assert len({(row["status"], row["reason"], row["total_cents"], row["freight_cents"]) for row in items}) == 1
        invoices.append({"file": file, "page_count": len(observed_pages), "line_count": len(items),
                         "invoice": first["invoice"], "date": first["date"], "po": first["po"],
                         "status": first["status"], "reason": first["short_reason"],
                         "subtotal_cents": final_page["fields"].get("subtotal"),
                         "freight_cents": first["freight_cents"], "total_cents": first["total_cents"],
                         "duplicate_of": final_page["duplicate_of"]})
    assert {(row["file"], row["page"]) for row in lines} == set(pages)
    raw_digests = {"predictions_sha256": hashlib.sha256(predictions.read_bytes()).hexdigest(),
                   "page_audit_sha256": hashlib.sha256(audit.read_bytes()).hexdigest()}
    with output.open("x", encoding="utf8", newline="\n") as handle:
        json.dump({"invoices": invoices, "lines": lines, **raw_digests}, handle, indent=2)
        handle.write("\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("predictions", type=Path)
    parser.add_argument("audit", type=Path)
    parser.add_argument("output", type=Path)
    arguments = parser.parse_args()
    main(arguments.predictions, arguments.audit, arguments.output)
