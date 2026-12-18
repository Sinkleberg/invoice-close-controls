"""Reconcile printed invoice line items to independent PO and receipt controls."""

import argparse
from collections import Counter, defaultdict
import csv
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import re
import shutil
import tempfile

from read_invoice import DIGITS, PDF_ID, SKU, parse_document

PREDICTION_FIELDS = ("file", "page", "invoice", "date", "po", "sku", "qty", "unit_cents",
                     "amount_cents", "freight_cents", "total_cents", "status", "reason")
MAX_PDF_BYTES = 40 * 1024 * 1024
FILE_NAME = re.compile(r"[a-z0-9][a-z0-9_-]*\.pdf")


@dataclass
class Invoice:
    file: str
    digest: str
    pages: list
    duplicate_of: str | None = None


def table_of(path, expected_fields):
    keyed = {}
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle, strict=True)
        if reader.fieldnames is None or tuple(reader.fieldnames) != expected_fields:
            raise ValueError(f"Unexpected columns in {path.name}")
        for raw in reader:
            if None in raw or None in raw.values():
                raise ValueError(f"Invalid column count in {path.name}:{reader.line_num}")
            po, sku = raw["po"], raw["sku"]
            if not re.fullmatch(PDF_ID, po) or not re.fullmatch(SKU, sku):
                raise ValueError(f"Malformed PO/SKU in {path.name}:{reader.line_num}")
            key = (po, sku)
            if key in keyed:
                raise ValueError(f"Repeated PO/SKU in {path.name}:{reader.line_num}")
            values = []
            for field in expected_fields[2:]:
                value = raw[field]
                valid = re.fullmatch(DIGITS, value) if field != "unit_cents" else re.fullmatch(r"[0-9]{1,12}", value)
                if not valid or (field == "unit_cents" and int(value) <= 0):
                    raise ValueError(f"Invalid {field} in {path.name}:{reader.line_num}")
                values.append(int(value))
            keyed[key] = tuple(values)
    if not keyed:
        raise ValueError(f"Empty control {path.name}")
    return keyed


def by_po(table):
    groups = defaultdict(dict)
    for (po, sku), values in table.items():
        groups[po][sku] = values
    return groups


def extras(invoices):
    memberships = defaultdict(list)
    for document in invoices:
        if document.duplicate_of:
            continue
        for key in ("invoice", "po"):
            observed = {page["fields"].get(key) for page in document.pages} - {None}
            for value in observed:
                memberships[(key, value)].append(document.file)
    found = defaultdict(set)
    for (key, _), files in memberships.items():
        if len(files) > 1:
            for name in files:
                found[name].add(f"shared_{key}")
    return found


def controls(document, orders, receipts, shared):
    reasons = set(shared)
    pages = document.pages
    for page in pages:
        reasons.update(page["issues"])
    for field in ("invoice", "date", "po"):
        seen = {page["fields"].get(field) for page in pages}
        if len(seen) > 1:
            reasons.add(f"inconsistent_{field}")
    if document.duplicate_of:
        reasons.add("exact_duplicate")
    items = [item for page in pages for item in page["items"]]
    counts = Counter(item["sku"] for item in items if item["sku"] is not None)
    if any(count > 1 for count in counts.values()):
        reasons.add("repeated_sku")
    po = pages[-1]["fields"].get("po")
    order = orders.get(po, {})
    receipt = receipts.get(po, {})
    if not order:
        reasons.add("po_not_found")
    if set(counts) != set(order):
        reasons.add("po_sku_set")
    if set(counts) != set(receipt):
        reasons.add("receipt_sku_set")
    for item in items:
        sku, qty, unit, amount = (item[field] for field in ("sku", "qty", "unit_cents", "amount_cents"))
        if None in (sku, qty, unit, amount):
            reasons.add("item_unreadable")
        if unit is not None and unit <= 0:
            reasons.add("nonpositive_unit_price")
        if None not in (qty, unit, amount) and qty * unit != amount:
            reasons.add("line_math")
        if sku in order and (qty, unit) != order[sku]:
            reasons.add("po_values")
        if sku in receipt and (qty,) != receipt[sku]:
            reasons.add("receipt_qty")
    total_keys = ("subtotal", "freight", "total")
    if any(set(page["fields"]).intersection(total_keys) for page in pages[:-1]):
        reasons.add("totals_before_last_page")
    subtotal, freight, total = (pages[-1]["fields"].get(key) for key in total_keys)
    if None in (subtotal, freight, total):
        reasons.add("totals_unreadable")
    if items and subtotal is not None and all(item["amount_cents"] is not None for item in items):
        if sum(item["amount_cents"] for item in items) != subtotal:
            reasons.add("subtotal_math")
    if None not in (subtotal, freight, total) and subtotal + freight != total:
        reasons.add("total_math")
    return reasons


def predictions(invoices, orders, receipts):
    shared = extras(invoices)
    rows = []
    for document in invoices:
        reasons = controls(document, orders, receipts, shared[document.file])
        status = "HOLD" if reasons else "CLEAR"
        money = {key + "_cents": document.pages[-1]["fields"].get(key) for key in ("freight", "total")}
        for page in document.pages:
            identity = {key: page["fields"].get(key) for key in ("invoice", "date", "po")}
            for item in page["items"] or [{}]:
                row = {"file": document.file, "page": page["page"], **identity, **money,
                       "status": status, "reason": "|".join(sorted(reasons))}
                row.update({key: item.get(key) for key in ("sku", "qty", "unit_cents", "amount_cents")})
                rows.append(row)
    return rows


def scan_inputs(docs, scratch, renderer, tesseract):
    if not docs.is_dir() or docs.is_symlink():
        raise ValueError("A local docs directory is required")
    entries = sorted(docs.iterdir(), key=lambda file: file.name)
    if not entries or len(entries) > 200:
        raise ValueError("Expected 1 to 200 source PDFs")
    seen = {}
    documents = []
    for path in entries:
        if (not FILE_NAME.fullmatch(path.name) or not path.is_file() or path.is_symlink()
                or not 0 < path.stat().st_size <= MAX_PDF_BYTES):
            raise ValueError("Unsupported document entry")
        with path.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        if digest in seen:
            original = seen[digest]
            documents.append(Invoice(path.name, digest, original.pages, original.file))
        else:
            pages = list(parse_document(path, scratch, renderer, tesseract))
            document = Invoice(path.name, digest, pages)
            seen[digest] = document
            documents.append(document)
    return documents


def output_results(folder, rows, documents):
    with (folder / "predictions.csv").open("x", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, PREDICTION_FIELDS, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
    with (folder / "raw-pages.jsonl").open("x", encoding="utf-8", newline="\n") as handle:
        for document in documents:
            for page in document.pages:
                handle.write(json.dumps({"file": document.file, "source_sha256": document.digest,
                                         "duplicate_of": document.duplicate_of, **page}, ensure_ascii=False) + "\n")
    counts = Counter(row["status"] for row in rows)
    cleared = {row["file"]: row for row in rows if row["status"] == "CLEAR"}
    stats = {"pdfs": len(documents), "pages": sum(len(document.pages) for document in documents),
             "clear_documents": len(cleared), "clear_rows": counts["CLEAR"], "hold_rows": counts["HOLD"],
             "clear_total_cents": sum(row["total_cents"] for row in cleared.values())}
    (folder / "summary.json").write_text(json.dumps(stats, indent=2) + "\n", encoding="utf-8")
    return stats


def run_batch(source, output, scratch, renderer, tesseract):
    if output.exists() or output.is_symlink():
        raise FileExistsError("Choose a fresh output directory. Existing reports are immutable.")
    if output.resolve().is_relative_to(source.resolve()):
        raise ValueError("Reports must stay outside the input folder")
    orders = by_po(table_of(source / "orders.csv", ("po", "sku", "qty", "unit_cents")))
    receipts = by_po(table_of(source / "receipts.csv", ("po", "sku", "received_qty")))
    renderer, tesseract = (shutil.which(tool) for tool in (renderer, tesseract))
    if not renderer or not tesseract:
        raise FileNotFoundError("Local Poppler and Tesseract executables are required")
    with tempfile.TemporaryDirectory(prefix="invoice-raster-", dir=scratch) as rasters:
        documents = scan_inputs(source / "docs", Path(rasters), renderer, tesseract)
    rows = predictions(documents, orders, receipts)
    with tempfile.TemporaryDirectory(prefix="invoice-pending-", dir=output.parent) as pending:
        stage = Path(pending) / "verified"
        stage.mkdir()
        stats = output_results(stage, rows, documents)
        if output.exists() or output.is_symlink():
            raise FileExistsError("A report already exists at the destination")
        stage.rename(output)
    return stats


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--scratch", type=Path, required=True)
    parser.add_argument("--poppler", default="pdftoppm")
    parser.add_argument("--tesseract", default="tesseract")
    args = parser.parse_args()
    result = run_batch(args.input, args.output, args.scratch, args.poppler, args.tesseract)
    print(json.dumps(result))


if __name__ == "__main__":
    main()
