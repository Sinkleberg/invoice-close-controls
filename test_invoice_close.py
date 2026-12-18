"""Semantic controls for the close, separate from the real PDF developer run."""
from copy import deepcopy
import sys
import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch

from PIL import Image, ImageDraw, ImageFont, ImageOps

from invoice_close import Invoice, by_po, controls, predictions, run_batch, table_of
from read_invoice import (Word, amount_value, choose_value, confirm_disputed_digit,
                          confirm_layout_fields, label_row, parse_page, recover_table_header, rows_of)


def read_lines(*lines):
    return [Word(text, x, top, x + max(9, len(text) * 7), top + 13)
            for top, line in zip(range(25, 25 * (len(lines) + 1), 25), lines) for x, text in line_with_x(line)]


def line_with_x(line):
    # The x coordinates intentionally exercise column geometry.
    for index, value in enumerate(line.split("|")):
        yield 40 + index * 135, value


def sample():
    document = parse_page(read_lines("Invoice: 001234", "Date: 2026-10-15", "PO: 000381",
                                    "SKU|Qty|Price|Amount", "00822|2|11.00|22.00",
                                    "00823|-1|2.01|-2.01", "Subtotal: 19.99", "Freight: 3.15", "Total: 23.14"))
    return Invoice("aaa.pdf", "example_hash", [{"page": 1, **document}])


class InvoiceTest(unittest.TestCase):
    def setUp(self):
        self.document = sample()
        self.orders = by_po({("000381", "00822"): (2, 1100), ("000381", "00823"): (-1, 201)})
        self.receipts = by_po({("000381", "00822"): (2,), ("000381", "00823"): (-1,)})

    def check(self, document=None):
        return controls(document or self.document, self.orders, self.receipts, set())

    def test_complete_credit_and_freight(self):
        self.assertFalse(self.check())
        self.assertEqual([row["sku"] for row in self.document.pages[0]["items"]], ["00822", "00823"])
        rows = predictions([self.document], self.orders, self.receipts)
        self.assertEqual({row["status"] for row in rows}, {"CLEAR"})
        self.assertEqual(rows[-1]["total_cents"], 2314)

    def test_swapped_amounts_preserve_subtotal_but_fail_line_check(self):
        a, b = self.document.pages[0]["items"]
        a["amount_cents"], b["amount_cents"] = b["amount_cents"], a["amount_cents"]
        self.assertEqual(self.check(), {"line_math"})

    def test_wrong_receipt_and_lost_item_hold_full_document(self):
        self.receipts["000381"]["00823"] = (1,)
        self.assertEqual(self.check(), {"receipt_qty"})
        self.document.pages[0]["items"].pop()
        self.assertEqual(self.check(), {"po_sku_set", "receipt_sku_set", "subtotal_math"})
        self.assertEqual(predictions([self.document], self.orders, self.receipts)[0]["status"], "HOLD")

    def test_checked_totals_and_cropped_amount(self):
        page = self.document.pages[0]
        page["fields"]["total"] += 1
        self.assertEqual(self.check(), {"total_math"})
        page["items"][0]["amount_cents"] = None
        self.assertEqual(self.check(), {"total_math", "item_unreadable"})
        self.assertIsNone(amount_value("22.0"))

    def test_page_attachment_and_unknown_on_unreadable_page(self):
        empty = {"page": 2, "fields": {}, "items": [], "issues": ["items_unreadable"]}
        self.document.pages.append(empty)
        result = predictions([self.document], self.orders, self.receipts)
        self.assertEqual([row["page"] for row in result], [1, 1, 2])
        self.assertEqual({row["status"] for row in result}, {"HOLD"})
        self.assertIsNone(result[-1]["total_cents"])

    def test_exact_duplicate_and_nonidentical_shared_key(self):
        duplicate = Invoice("bbb.pdf", self.document.digest, self.document.pages, self.document.file)
        rows = predictions([self.document, duplicate], self.orders, self.receipts)
        self.assertEqual([row["status"] for row in rows], ["CLEAR", "CLEAR", "HOLD", "HOLD"])
        collision = Invoice("ccc.pdf", "different", deepcopy(self.document.pages))
        rows = predictions([self.document, collision], self.orders, self.receipts)
        self.assertEqual({row["reason"] for row in rows}, {"shared_invoice|shared_po"})

    def test_invalid_table_and_existing_report_survives(self):
        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary)
            older = folder / "existing"
            older.mkdir()
            (older / "predictions.csv").write_text("known good", encoding="utf8")
            malformed = folder / "orders.csv"
            malformed.write_text("po,sku,qty,unit_cents\n000381,00822,2,1100\n000381,00822,2,1100\n", encoding="utf8")
            with self.assertRaisesRegex(ValueError, "Repeated PO/SKU"):
                table_of(malformed, ("po", "sku", "qty", "unit_cents"))
            with self.assertRaises(FileExistsError):
                run_batch(folder, older, folder, "unused", "unused")
            self.assertEqual((older / "predictions.csv").read_text(encoding="utf8"), "known good")

    def test_corrupt_pdf_does_not_publish_or_modify_prior_report(self):
        from pdfplumber.utils.exceptions import PdfminerException

        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            incoming = base / "input"
            docs = incoming / "docs"
            docs.mkdir(parents=True)
            (docs / "broken.pdf").write_bytes(b"deliberately not a PDF")
            (incoming / "orders.csv").write_text("po,sku,qty,unit_cents\n000381,00822,2,1100\n", encoding="utf8")
            (incoming / "receipts.csv").write_text("po,sku,received_qty\n000381,00822,2\n", encoding="utf8")
            previous = base / "earlier-result"
            previous.mkdir()
            report = previous / "predictions.csv"
            report.write_bytes(b"known good report")
            candidate = base / "new-result"
            with self.assertRaises(PdfminerException):
                run_batch(incoming, candidate, base, sys.executable, sys.executable)
            self.assertFalse(candidate.exists())
            self.assertEqual(report.read_bytes(), b"known good report")
            with self.assertRaises(FileExistsError):
                run_batch(incoming, previous, base, sys.executable, sys.executable)
            self.assertEqual(report.read_bytes(), b"known good report")

    def test_disagreeing_high_confidence_reads_do_not_clear(self):
        token = lambda text: [Word(text, 0, 0, 10, 10, 96)]
        self.assertIsNone(choose_value(2, token("14.66"), [token("14.86")]))
        self.assertEqual(choose_value(2, token("14.66"), [token("14.66")]), 1466)

    def test_isolated_digit_confirmation_requires_visible_complete_cell(self):
        tile = Image.new("L", (200, 50), 255)
        draw = ImageDraw.Draw(tile)
        font = ImageFont.load_default(size=44)
        for place, glyph in enumerate("73.35"):
            draw.text((8 + place * 36, 2), glyph, fill=0, font=font, anchor="lt")
        tile = tile.crop(ImageOps.invert(tile).getbbox())
        sample = lambda text, conf: [Word(text, 0, 0, 12, 16, conf)]
        reads = [sample("73.35", 78), sample("13.35", 74)]
        with patch("read_invoice.ocr_words", side_effect=[sample("7", 93), sample("7", 94)]) as separate:
            evidence = confirm_disputed_digit(3, sample("13,30", 66), reads, tile, "unused")
        self.assertEqual(evidence["observed_cell"], "73.35")
        self.assertEqual(evidence["position"], 0)
        self.assertEqual(separate.call_count, 2)
        ImageDraw.Draw(tile).rectangle((0, 0, 22, tile.height - 1), fill=255)
        with patch("read_invoice.ocr_words") as separate:
            self.assertIsNone(confirm_disputed_digit(3, sample("3.35", 66), reads, tile, "unused"))
        separate.assert_not_called()

    def test_label_row_only_reads_its_own_block(self):
        label = Word("Invoice:", 12, 20, 72, 34)
        value = Word("001811", 81, 20, 136, 34)
        title = Word("Supplier Name", 270, 20, 360, 34)
        self.assertEqual(label_row([label, value, title]), ("invoice", "001811"))
        self.assertEqual(label_row([label, title]), ("invoice", None))
        intruder = Word("001812", 142, 20, 196, 34)
        self.assertEqual(label_row([label, value, intruder]), ("invoice", None))

    def test_two_layout_reads_must_agree_and_keep_blank_unresolved(self):
        primary = parse_page(read_lines("Invoice:", "Date: 2026-10-15", "PO: 000381"))
        candidate = read_lines("Invoice: 001234")
        alternative = read_lines("Invoice: 001239")
        for readings in ([candidate, []], [candidate, alternative]):
            result = confirm_layout_fields(deepcopy(primary), readings, ("invoice",))
            self.assertIsNone(result["fields"]["invoice"])
        result = confirm_layout_fields(deepcopy(primary), [candidate, candidate], ("invoice",))
        self.assertEqual(result["fields"]["invoice"], "001234")
        self.assertNotIn("invoice_unreadable", result["issues"])

    def test_heading_recovered_only_from_matching_locations(self):
        header = read_lines("SKU|Qty|Price|Amount")
        row = read_lines("00122|1|4.49|4.49")
        row = [Word(w.text,w.x0,w.top+45,w.x1,w.bottom+45) for w in row]
        result = recover_table_header(row, [header, header])
        self.assertEqual(len(rows_of(result)), 2)
        self.assertEqual(recover_table_header(row, [header, []]), row)


if __name__ == "__main__":
    unittest.main()
