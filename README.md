# Invoice close controls

![Invoice, purchase order and receipt illustrations show a fictional close that cleared 15 invoices totaling 2218 dollars and 73 cents.](evidence/cover.png)

I built a review workflow that extracts invoice lines from selectable PDFs and scans, then matches the printed quantities and prices to purchase orders and receipts. It keeps the source file and page beside each row, and routes mismatches, duplicates and unreadable values to a separate exception queue. The sample Excel close reconciles $2,218.73 across 15 cleared fictional invoices, with four held invoices excluded.

![Original PDF rows beside their corresponding workbook cells, including one recovered reading and one blank cropped amount](evidence/invoice-close-review.png)

## Five-minute check

1. Open [the Excel workbook](evidence/invoice-close.xlsx). On **Close**, check September's $807.34 and October's $1,411.39 against the $2,218.73 cleared total. The three cross-checks reconcile to the frozen CSV.
2. In **Invoice Lines**, check rows 18 and 43. Open the original [readable page](input/docs/51d22c09b503.pdf) and [cropped page](input/docs/b0e53d38aba9.pdf). The readable line shows $73.35 for SKU 01798. The cropped line for SKU 01655 still has a blank amount, and all its invoice's lines appear in **Exceptions**.
3. Check the negative invoice in **Invoices** and the later byte-identical PDF in **Exceptions**. The first credit is included once in the close. The duplicate is held. For coordinates and OCR evidence, find the same file, page and audit line in [the separate page audit](evidence/raw-pages.jsonl).

## Independent accuracy results

The grader matches each prediction to an independent file, physical page and SKU, checks the printed fields and disposition, then reconciles approved totals once per invoice. The target was at least 90% of eligible lines cleared in each layout, zero incorrect clears and every source page accounted for.

| Trial | Eligible lines correctly cleared | Exactly correct hold records | Source pages mapped | Wrong clears |
| --- | ---: | ---: | ---: | ---: |
| V1 first blind run, original batch | 42/45, including Driftglass 12/15 | 12/12 | 22/22 | 0 |
| V2 original-batch replay | 45/45 | 12/12 | 22/22 | 0 |
| V2 first blind run, Tamarack | 0/36 | 0/15 | 18/20 | 0 |
| V3 original-batch replay | 45/45 | 12/12 | 22/22 | 0 |
| V3 Tamarack replay | 30/36 | 12/15 | 20/20 | 0 |
| V3 final blind run, Balsam | 24/24 | 15/15 | 16/16 | 0 |

V1 held an otherwise eligible Driftglass invoice after OCR could not settle one digit. V2 recovered it with isolated pixel reads but missed invoice metadata on the different Tamarack layout. V3 accounted for all 58 pages across the three cohorts. Tamarack still fell below target. Two otherwise eligible invoices were held, and three correctly held lines lacked a readable printed total. The final Balsam layout was unseen when V3 was frozen.

This workbook uses the original V3 replay. Its 45 cleared lines span 15 invoices. The other 12 records remain in the four-invoice exception queue. The sample holds the entire invoice if any required line or field cannot be verified.

## Reproduce the checks

Use Python 3.11 or later with NumPy, Pillow and pdfplumber. For OCR, have local Poppler and Tesseract with the English model. The evidence used Poppler rendering, single-threaded Tesseract 5.5 and bundled Python libraries. The pipeline reads actual document pixels for raster pages and retains the OCR evidence separately.

```sh
python -B -m unittest -v
python -B grading/verify.py
python -B invoice_close.py --input input --output run-original-v3 --scratch .
python -B invoice_close.py --input validation --output run-tamarack-v3 --scratch .
python -B invoice_close.py --input challenge --output run-balsam-v3 --scratch .
python -B versions/v1/invoice_close.py --input input --output run-original-v1 --scratch .
python -B versions/v2/invoice_close.py --input validation --output run-tamarack-v2 --scratch .
```

Use a new output directory for each run. Use `--poppler` and `--tesseract` to point to local executables when needed. The grading CLI reproduces the six archived independent scores with the sealed prediction CSVs and truth files. A separate OCR rerun can vary by OCR, PDF renderer and model version. Each output includes a prediction CSV, raw page evidence and a compact summary. The reader refuses to replace an existing report, and a malformed PDF or control file does not publish a partial new report.

The workbook builder uses Node and the bundled `@oai/artifact-tool` spreadsheet runtime. The optional image capture uses bundled Playwright with Chromium.

```sh
python -B prepare_workbook.py grading/regression-a.csv evidence/raw-pages.jsonl workbook-input.json
node build_workbook.mjs workbook-input.json rebuilt-close.xlsx workbook-views
python -B render_review.py workbook-input.json evidence/raw-pages.jsonl input workbook-views review-board
node capture_review.mjs review-board/review.html rebuilt-review.png
```

## Scope

This is an offline exercise with original fictional inputs and a defined printed invoice convention. It covers signed credits, freight, repeated headers, exact duplicates, missing receipt matches and line arithmetic. Accounting data only validates what the reader extracted. It never supplies an unreadable amount. The workbook was verified by reopening it in the spreadsheet engine, inspecting the saved file and measuring a reconciliation failure after changing a cleared total in memory. Desktop Excel was not used. The workflow has no payment posting, supplier integration or support for arbitrary invoice formats.
