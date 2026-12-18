"""Render the public board from source PDF crops and actual workbook renders."""
import argparse
import html
import json
from pathlib import Path
import shutil
import subprocess
import tempfile

from PIL import Image
from read_invoice import deskew, DPI


def source_crop(source, evidence, row, name, out, renderer):
    lookup = evidence[row["file"], row["page"]]
    assert lookup["coordinate_space"]["unit"] == "deskewed_pixel"
    with tempfile.TemporaryDirectory(prefix="source-crop-", dir=out) as temp:
        pdf = source / "docs" / row["file"]
        page = str(row["page"])
        prefix = Path(temp) / "source"
        subprocess.run([renderer, "-f", page, "-l", page, "-singlefile", "-r", str(DPI), "-gray", "-png",
                        str(pdf), str(prefix)], check=True, capture_output=True, timeout=30)
        with Image.open(prefix.with_suffix(".png")) as bitmap:
            pixels, angle = deskew(bitmap)
            assert angle == lookup["coordinate_space"]["rotation_degrees"]
            x0, y0, x1, y1 = row["source_box"]
            region = (max(0, round(x0 - 36)), max(0, round(y0 - 37)),
                      min(pixels.width, round(x1 + 50)), min(pixels.height, round(y1 + 38)))
            pixels.crop(region).save(out / f"source-{name}.png")


def main(data_file, raw_path, source, views, out, renderer):
    out.mkdir()
    data = json.loads(data_file.read_text(encoding="utf8"))
    raw = [json.loads(text) for text in raw_path.read_text(encoding="utf8").splitlines()]
    evidence = {(row["file"], row["page"]): row for row in raw}
    cases = {
        "clear": next(row for row in data["lines"] if row["status"] == "CLEAR" and row["digit_check"]),
        "hold": next(row for row in data["lines"] if row["status"] == "HOLD" and row["amount_cents"] is None
                     and row["source_line"]),
    }
    for name, row in cases.items():
        source_crop(source, evidence, row, name, out, renderer)
        shutil.copyfile(views / f"focus-{name}.png", out / f"workbook-{name}.png")
    shutil.copyfile(views / "focus-header.png", out / "workbook-head.png")
    documents = data["invoices"]
    approved = [doc for doc in documents if doc["status"] == "CLEAR"]
    formatted_total = "$" + format(sum(doc["total_cents"] for doc in approved) / 100, ",.2f")
    approved_lines = sum(row["status"] == "CLEAR" for row in data["lines"])
    captured = []
    for key, label, message in (
        ("clear", "Cleared after a second look",
         "Two isolated OCR reads confirmed the disputed digit. The PO, receipt and printed totals also agreed."),
        ("hold", "Cropped amount held",
         "The missing digit stayed blank. The entire invoice went to the exception queue."),
    ):
        row = cases[key]
        locator = f'{row["file"]}, page {row["page"]} &middot; SKU {row["sku"]}'
        captured.append(f"""
        <article class="test {key}">
          <div class="case-title"><h2>{label}</h2><span class="status">{row['status']}</span></div>
          <div class="case-grid">
            <div><h3>Printed source row</h3>
              <div class="sample"><img src="source-{key}.png" alt="Physical source row"></div>
              <div class="file">{locator}</div></div>
            <div><h3>Saved workbook row</h3>
              <div class="cells"><img src="workbook-head.png" alt="Workbook column names">
              <img src="workbook-{key}.png" alt="Matching workbook row"></div></div>
          </div>
          <p>{html.escape(message)}</p>
        </article>""")
    board = f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Invoice close controls</title><style>
  :root {{color:#173137;background:#edf0ed;font:16px system-ui,sans-serif;font-synthesis:none}}
  * {{box-sizing:border-box}} body {{margin:0}}
  main {{max-width:1376px;margin:0 auto;padding:36px 50px}}
  header {{display:flex;justify-content:space-between;align-items:flex-end;gap:24px;margin-bottom:24px}}
  h1 {{margin:0;font-size:58px;letter-spacing:-.055em;line-height:1.02;color:#16383e}}
  .sub {{margin:9px 0 0;font-size:16px;color:#496368}}
  .period {{font-size:13px;color:#425b60;white-space:nowrap;padding:0 0 4px}}
  .metrics {{display:grid;grid-template-columns:repeat(3,1fr);gap:15px;margin:0 0 22px}}
  .metric {{padding:14px 21px;background:#153940;color:white;border-radius:10px}}
  .metric strong {{display:block;font-size:31px;letter-spacing:-.043em;line-height:1.05}}
  .metric span {{display:block;color:#d0e5e3;font-size:13px;margin-top:5px}}
  .test {{border:1px solid #c8d4d2;background:#fbfcfa;border-radius:13px;margin-bottom:14px;padding:17px 19px 14px}}
  .case-title {{display:flex;justify-content:space-between;align-items:center;gap:10px;margin-bottom:12px}}
  h2 {{margin:0;font-size:24px;line-height:1.14;letter-spacing:-.035em}}
  h3 {{font-size:12px;color:#4a6367;margin:0 0 6px}}
  .status {{font-size:11px;font-weight:760;color:#0d6557;background:#d9eee7;border-radius:5px;padding:5px 12px}}
  .hold .status {{color:#873812;background:#f9e3d4}}
  .case-grid {{display:grid;grid-template-columns:.85fr 1.15fr;gap:16px}}
  .sample,.cells {{border:1px solid #d6dfde;border-radius:6px;overflow:hidden;background:#fff}}
  img {{width:100%;height:auto;display:block}}
  .file {{font:11px ui-monospace,Consolas,monospace;color:#4e6a6b;margin:5px 0}}
  article p {{font-size:13px;color:#3c575b;margin:8px 0 1px}}
  footer {{display:flex;justify-content:space-between;gap:18px;padding:10px 1px;font-size:12px;color:#405c61}}
  @media(max-width:780px) {{main{{padding:22px}} header,footer{{display:block}} .case-grid,.metrics{{grid-template-columns:1fr}} h1{{font-size:39px}} .period{{white-space:normal;margin-top:8px}}}}
</style></head><body><main>
<header><div><h1>Invoice close controls</h1><p class="sub">Trace an extracted amount from its PDF to the Excel close.</p></div>
<div class="period">Fictional supplier invoices &middot; September and October 2026</div></header>
<section class="metrics" aria-label="Original batch results">
  <div class="metric"><strong>{len(approved)} / {len(documents)}</strong><span>Invoices cleared</span></div>
  <div class="metric"><strong>{formatted_total}</strong><span>Cleared invoice total &middot; USD</span></div>
  <div class="metric"><strong>{approved_lines} / {len(data["lines"])}</strong><span>Line records cleared</span></div>
</section>
{''.join(captured)}
<footer><span>Original cohort, frozen V3 replay. See the grading report for held-out results.</span>
<span>One invoice total per PDF. Held documents stay out of the close.</span></footer>
</main></body></html>"""
    (out / "review.html").write_text(board, encoding="utf8")
    (out / "proof-sources.json").write_text(json.dumps({
        name: {key: row[key] for key in ("file","page","sku","source_line","source_box","amount_cents","status")}
        for name,row in cases.items()
    }, indent=2) + "\n", encoding="utf8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("regrouped", type=Path)
    parser.add_argument("raw_pages", type=Path)
    parser.add_argument("batch", type=Path)
    parser.add_argument("views", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--poppler", default="pdftoppm")
    args = parser.parse_args()
    main(args.regrouped, args.raw_pages, args.batch, args.views, args.output, args.poppler)
