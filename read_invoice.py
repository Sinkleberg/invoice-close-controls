"""Position-aware invoice reading for the printed demo contract."""

from collections import Counter
from dataclasses import dataclass
from datetime import date
import csv
import io
import math
import os
from pathlib import Path
import re
from statistics import median
import subprocess

import numpy as np
from PIL import Image, ImageOps

LABELS = ("invoice", "date", "po", "subtotal", "freight", "total")
COLUMNS = ("sku", "qty", "price", "amount")
PDF_ID = r"[0-9]{6}"
SKU = r"[0-9]{5}"
DIGITS = r"-?[0-9]{1,7}"
MONEY = r"(-?)([0-9]{1,10})\.([0-9]{2})"
CONFIDENCE = 58
META_CONFIDENCE = 72
DPI = 250


@dataclass(frozen=True)
class Word:
    text: str
    x0: float
    top: float
    x1: float
    bottom: float
    confidence: float = 100

    @property
    def center(self):
        return (self.top + self.bottom) / 2

    @property
    def height(self):
        return self.bottom - self.top


def amount_value(value):
    match = re.fullmatch(MONEY, value)
    if not match:
        return None
    sign, digits, cents = match.groups()
    return (-1 if sign else 1) * (int(digits) * 100 + int(cents))


def text_of(words):
    return " ".join(word.text for word in words)


def confidence(words, cutoff):
    return bool(words) and min(w.confidence for w in words) >= cutoff


def box(words):
    return [round(value, 2) for value in (min(w.x0 for w in words), min(w.top for w in words),
                                         max(w.x1 for w in words), max(w.bottom for w in words))]


def rows_of(words):
    lines = []
    for word in sorted(words, key=lambda item: item.center):
        if lines:
            group = lines[-1]
            baseline = median(item.center for item in group)
            height = median(item.height for item in group)
            if abs(baseline - word.center) <= max(2, max(height, word.height) * .48):
                group.append(word)
                continue
        lines.append([word])
    return [sorted(line, key=lambda item: item.x0) for line in lines]


def pdf_words(page):
    return [Word(w["text"], w["x0"], w["top"], w["x1"], w["bottom"])
            for w in page.extract_words(x_tolerance=2, y_tolerance=3, return_chars=False)]


def deskew(image):
    gray = ImageOps.grayscale(image)
    width = 580
    preview = gray.resize((width, round(gray.height * width / gray.width)), Image.Resampling.BILINEAR)
    edges = np.abs(np.diff(np.asarray(preview, dtype=np.int16), axis=0))
    y, x = np.nonzero(edges > 22)
    if not len(y):
        return gray, 0.0
    weights = edges[y, x]
    relative_x = x - width / 2

    def score(angle):
        projected = np.rint(y - math.tan(math.radians(angle)) * relative_x).astype(int) + 50
        return float(np.square(np.bincount(projected, weights=weights)).sum())

    angle = max((quarter / 4 for quarter in range(-16, 17)), key=lambda value: (score(value), -abs(value)))
    return gray.rotate(angle, fillcolor=255, resample=Image.Resampling.BICUBIC), angle


def ocr_words(pixels, tesseract, numeric=False, psm=6):
    compressed = io.BytesIO()
    pixels.save(compressed, format="PNG")
    model = ["--psm", str(psm)]
    if numeric:
        model += ["-c", "tessedit_char_whitelist=0123456789.-"]
    process = subprocess.run([tesseract, "stdin", "stdout", "--dpi", str(DPI), "-l", "eng", *model, "tsv"],
                             input=compressed.getvalue(), capture_output=True, timeout=35, check=True,
                             env={**os.environ, "OMP_THREAD_LIMIT": "1"})
    words = []
    for row in csv.DictReader(io.StringIO(process.stdout.decode("utf8")), delimiter="\t", quoting=csv.QUOTE_NONE):
        if row["level"] != "5" or not row.get("text", "").strip():
            continue
        left, top, width, height = (int(row[key]) for key in ("left", "top", "width", "height"))
        words.append(Word(row["text"].strip(), left, top, left + width, top + height, float(row["conf"])))
    return words


def scan_words(page_path, tesseract, final_page):
    with Image.open(page_path) as raster:
        pixels, angle = deskew(raster)
    words = ocr_words(pixels, tesseract)
    main = parse_page(words)
    mandatory = LABELS if final_page else LABELS[:3]
    alternatives = []
    if ("table_header_unreadable" in main["issues"]
            or any(main["fields"].get(key) is None for key in mandatory)):
        threshold = pixels.point(lambda shade: 255 if shade >= 160 else 0)
        alternatives = [ocr_words(threshold, tesseract, psm=11), ocr_words(pixels, tesseract, psm=3)]
        if "table_header_unreadable" in main["issues"]:
            words = recover_table_header(words, alternatives)
    cells = scan_table_cells(pixels, words, tesseract)
    page = parse_page(words, cells)
    if alternatives:
        page = confirm_layout_fields(page, alternatives, mandatory)
    return page, angle


def separated(left, right):
    return right.x0 - left.x1 > 2.3 * max(left.height, right.height, 1)


def parse_label(words):
    raw = text_of(words)
    found = re.match(r"^(invoice|date|po|subtotal|freight|total)(?=\s|:|;|$)\s*[:;]?\s*(.*)$", raw, re.I)
    if not found:
        return None
    key, value = found.groups()
    key = key.lower()
    # A heading such as "Invoice summary" is not a labelled value.
    if not re.search(r"[:;]", raw[:len(key) + 3]) and value and not re.search(r"[0-9]", value):
        return None
    embedded = re.match(r"^[a-z]+[:;]\s*\S", words[0].text, re.I)
    tail = words if embedded else words[1:]
    tail = [word for word in tail if word.text not in {":", ";"}]
    if key in {"invoice", "po"}:
        parsed = value if re.fullmatch(PDF_ID, value) and (key != "invoice" or value.startswith("0")) else None
    elif key == "date":
        try:
            parsed = date.fromisoformat(value).isoformat() if re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value) else None
        except ValueError:
            parsed = None
    else:
        parsed = amount_value(value)
    return key, parsed if confidence(tail, META_CONFIDENCE if key in {"invoice", "date", "po"} else CONFIDENCE) else None


def label_row(line):
    complete = parse_label(line)
    if complete is not None and complete[1] is not None:
        return complete
    groups = [[line[0]]]
    for word in line[1:]:
        if separated(groups[-1][-1], word):
            groups.append([])
        groups[-1].append(word)
    matches = [parsed for group in groups if (parsed := parse_label(group)) is not None]
    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1:
        # The contract gives one labelled field per print row. Competing
        # readings in separately aligned groups cannot settle that field.
        return matches[0][0], None
    return complete


def recover_table_header(primary, alternatives):
    headers = [[line for line in rows_of(words) if table_header(line)] for words in alternatives]
    if len(headers) != 2 or any(len(candidate) != 1 for candidate in headers):
        return primary
    first, second = headers[0][0], headers[1][0]
    tolerance = median(word.height for word in first)
    if any(abs(a.x0 - b.x0) > tolerance or abs(a.center - b.center) > tolerance * .5 for a, b in zip(first, second)):
        return primary
    center = median(word.center for word in first)
    return [word for word in primary if abs(word.center - center) > tolerance * .5] + first


def confirm_layout_fields(primary, alternatives, mandatory):
    variants = [parse_page(words) for words in alternatives]
    primary["layout_rereads"] = [variant["raw_lines"] for variant in variants]
    for name in mandatory:
        if f"repeated_{name}" in primary["issues"]:
            continue
        original = primary["fields"].get(name)
        competing = [variant["fields"].get(name) if f"repeated_{name}" not in variant["issues"] else None
                     for variant in variants]
        observed = {value for value in [original, *competing] if value is not None}
        if len(observed) > 1:
            primary["fields"][name] = None
            primary["issues"].append(f"conflicting_{name}_readings")
        elif original is None and len(observed) == 1 and None not in competing:
            primary["fields"][name] = competing[0]
            if f"{name}_unreadable" in primary["issues"]:
                primary["issues"].remove(f"{name}_unreadable")
    return primary


def table_header(line):
    names = [word.text.lower().strip(":") for word in line]
    if tuple(names) == COLUMNS:
        return [(word.x0 + word.x1) / 2 for word in line]
    return None


def cell_words(line, headers):
    cells = [[] for _ in COLUMNS]
    boundaries = [(a + b) / 2 for a, b in zip(headers, headers[1:])]
    for word in line:
        column = sum((word.x0 + word.x1) / 2 > edge for edge in boundaries)
        cells[column].append(word)
    return cells


def looks_like_item(cells):
    sku, _, _, _ = values = [text_of(words) for words in cells]
    return bool(re.search(r"[0-9]", sku) and re.fullmatch(r"[0-9OIl|? .-]{3,9}", sku)
                or sum(bool(re.search(r"[0-9]", value)) for value in values[1:]) >= 2
                and any(re.search(r"[0-9]\.", value) for value in values[2:]))


def value_of(index, words):
    value = text_of(words)
    if index == 0:
        return value if re.fullmatch(SKU, value) else None
    value = re.sub(r"^-\s+(?=[0-9])", "-", value)
    if index == 1:
        return int(value) if re.fullmatch(DIGITS, value) else None
    return amount_value(value)


def choose_value(index, words, alternatives, zeros=()):
    observed = [(value_of(index, sample), min((word.confidence for word in sample), default=0))
                for sample in [words, *alternatives]]
    valid = [(value, conf) for value, conf in observed if value is not None]
    if index == 0 and zeros and not any(conf >= 85 and any(value[pos] != "0" for pos in zeros)
                                       for value, conf in valid):
        valid = [("".join("0" if pos in zeros else digit for pos, digit in enumerate(value)), conf)
                 for value, conf in valid]
        # A long OCR word score also penalizes its slashed zeros. Require two
        # complete digit strings to agree after confirming the actual slash glyphs.
        if len(valid) >= 2 and len({value for value, _ in valid}) == 1 and max(conf for _, conf in valid) >= 40:
            return valid[0][0]
    if not valid:
        return None
    certain = {value for value, conf in valid if conf >= 85}
    if len(certain) > 1:
        return None
    votes = Counter(value for value, conf in valid if conf >= 34)
    if certain:
        (choice,) = certain
        if any(other != choice and count >= 2 for other, count in votes.items()):
            return None
        return choice
    if not votes:
        return None
    choice, count = votes.most_common(1)[0]
    if count >= 2 and sum(votes.values()) == count and any(value == choice and conf >= 54 for value, conf in valid):
        return choice
    if len(observed) == 1 and observed[0][1] >= CONFIDENCE:
        return observed[0][0]
    return None


def slashed_zero_positions(tile):
    def has_slash(ink):
        height, width = ink.shape
        if not 0.52 < width / height < 0.88:
            return False
        remaining = set(map(tuple, np.argwhere(~ink)))
        holes = []
        while remaining:
            group = [remaining.pop()]
            for y, x in group:
                for neighbor in ((y - 1, x), (y + 1, x), (y, x - 1), (y, x + 1)):
                    if neighbor in remaining:
                        remaining.remove(neighbor)
                        group.append(neighbor)
            if (len(group) > height * width * .065
                    and all(0 < y < height - 1 and 0 < x < width - 1 for y, x in group)):
                y, x = np.asarray(group).mean(axis=0)
                holes.append((y / height, x / width, len(group)))
        if len(holes) != 2:
            return False
        first, second = sorted(holes)
        return (.29 < second[0] - first[0] < .46 and .095 < abs(second[1] - first[1]) < .26
                and min(first[2], second[2]) / max(first[2], second[2]) > .70)

    matches = []
    pixels = np.asarray(tile)
    for threshold in (135, 162):
        ink = pixels < threshold
        columns = ink.sum(axis=0) >= 2
        bounds = np.flatnonzero(np.diff(np.r_[False, columns, False]))
        runs = [(a, b) for a, b in zip(bounds[::2], bounds[1::2]) if b - a >= 3]
        if len(runs) != 5:
            return []
        recognized = []
        for index, (left, right) in enumerate(runs):
            glyph = ink[:, left:right]
            occupied = np.flatnonzero(glyph.any(axis=1))
            if len(occupied) and has_slash(glyph[occupied[0]:occupied[-1] + 1]):
                recognized.append(index)
        matches.append(set(recognized))
    return sorted(set.intersection(*matches))


def clipped_digit(tile, shape, index):
    """Find an already printed digit by separation from its adjacent ink."""
    pixels = np.asarray(tile)
    cuts = []
    for threshold in (112, 162):
        black = pixels < threshold
        bounds = np.flatnonzero(np.diff(np.r_[False, black.sum(axis=0) >= 2, False]))
        spans = [(int(left), int(right)) for left, right in zip(bounds[::2], bounds[1::2]) if right - left >= 2]
        if len(spans) != len(shape):
            return None
        left, right = spans[index]
        runs = np.flatnonzero(black[:, left:right].any(axis=1))
        if not len(runs):
            return None
        cuts.append((left, int(runs[0]), right, int(runs[-1] + 1)))
    if max(abs(a - b) for a, b in zip(*cuts)) > 3:
        return None
    left, top, right, bottom = cuts[-1]
    if bottom - top < max(10, tile.height * .62) or not .22 < (right - left) / (bottom - top) < 1.0:
        return None
    return tile.crop((left, top, right, bottom))


def confirm_disputed_digit(index, primary, samples, tile, tesseract):
    """Confirm one disputed visible digit with isolated pixel reads, never with PO data."""
    candidates = {}
    for words in [primary, *samples]:
        # Whole-cell lexical completeness is required before isolation. A
        # missing glyph cannot acquire its value from a shorter reading.
        printed = text_of(words)
        conf = min((word.confidence for word in words), default=0)
        if conf >= 52 and value_of(index, words) is not None:
            candidates[printed] = max(conf, candidates.get(printed, 0))
    if len(candidates) != 2 or min(candidates.values()) >= 85:
        return None
    a, b = candidates
    if len(a) != len(b):
        return None
    positions = [pos for pos, (left, right) in enumerate(zip(a, b)) if left != right]
    if len(positions) != 1:
        return None
    pos = positions[0]
    if not (a[pos].isascii() and a[pos].isdigit() and b[pos].isascii() and b[pos].isdigit()):
        return None
    digit = clipped_digit(tile, a, pos)
    if digit is None:
        return None
    target_size = (digit.width * 2, digit.height * 2)
    enlarged = digit.resize(target_size, Image.Resampling.LANCZOS)
    gray = ImageOps.expand(enlarged, border=23, fill=255)
    binary = ImageOps.expand(enlarged.point(lambda shade: 255 if shade >= 143 else 0), border=24, fill=255)
    attempts = [ocr_words(gray, tesseract, numeric=True, psm=10),
                ocr_words(binary, tesseract, numeric=True, psm=10)]
    characters = [text_of(words) for words in attempts]
    if characters[0] != characters[1] or not all(confidence(words, 72) for words in attempts):
        return None
    chosen = next((value for value in candidates if value[pos] == characters[0]), None)
    if chosen is None:
        return None
    return {"observed_cell": chosen, "position": pos,
            "digit": characters[0],
            "word_confidence": [round(words[0].confidence, 2) for words in attempts]}


def scan_table_cells(pixels, words, tesseract):
    segments = []
    headers = None
    for index, line in enumerate(rows_of(words), 1):
        label = label_row(line)
        if label and label[0] in {"subtotal", "freight", "total"}:
            break
        header = table_header(line)
        if header:
            headers = header
            continue
        if headers is None:
            continue
        cells = cell_words(line, headers)
        if not looks_like_item(cells):
            continue
        _, top, _, bottom = box(line)
        margin = .28 * (bottom - top)
        glyph_height = median(word.height for word in line)
        outer = (max(0, headers[0] - 3.6 * glyph_height),
                 min(pixels.width, headers[-1] + 11 * glyph_height))
        boundaries = [outer[0], *((x + y) / 2 for x, y in zip(headers, headers[1:])), outer[1]]
        for column, (a, b) in enumerate(zip(boundaries, boundaries[1:])):
            # Re-read the full printed cell, including any part omitted by general OCR.
            region = (int(a), max(0, int(top - margin)), int(b), min(pixels.height, int(bottom + margin)))
            tile = pixels.crop(region)
            tight = ImageOps.invert(tile).point(lambda value: 255 if value > 95 else 0).getbbox()
            if tight:
                tile = tile.crop(tight)
                segments.append((index, column, tile, cells[column]))

    if not segments:
        return {}
    stride = 76
    strip = Image.new("L", (358, stride * len(segments)), 255)
    for slot, (_, _, tile, _) in enumerate(segments):
        tile.thumbnail((306, 47), Image.Resampling.LANCZOS)
        tile = tile.point(lambda value: 255 if value >= 145 else 0)
        strip.paste(tile, (26, slot * stride + (stride - tile.height) // 2))
    found = {}
    for word in ocr_words(strip, tesseract, numeric=True):
        slot = int(word.center // stride)
        if slot < len(segments):
            index, column, _, _ = segments[slot]
            found.setdefault(index, {}).setdefault(column, []).append(word)
    alternatives = {}
    for index, column, tile, primary in segments:
        reread = found.get(index, {}).get(column, [])
        variants = [reread] if reread else []
        primary_value = value_of(column, primary)
        if not (primary_value is not None and primary_value == value_of(column, reread)
                and confidence(primary, 75) and confidence(reread, 55)):
            binary = ImageOps.expand(tile.point(lambda value: 255 if value >= 145 else 0), border=14, fill=255)
            gray = ImageOps.expand(tile, border=14, fill=255)
            variants.extend([ocr_words(binary, tesseract, numeric=True, psm=7),
                             ocr_words(gray, tesseract, numeric=True, psm=8)])
        zeros = slashed_zero_positions(tile) if column == 0 else []
        confirmed = None
        if choose_value(column, primary, variants, zeros) is None:
            confirmed = confirm_disputed_digit(column, primary, variants, tile, tesseract)
        alternatives.setdefault(index, {})[column] = (variants, zeros, confirmed)
    return alternatives


def read_cells(line, headers, targeted):
    cells = cell_words(line, headers)
    if not looks_like_item(cells):
        return None
    picks = []
    for index, words in enumerate(cells):
        alternatives, zeros, confirmed = targeted.get(index, ([], [], None))
        if confirmed is None:
            value = choose_value(index, words, alternatives, zeros)
        else:
            value = value_of(index, [Word(confirmed["observed_cell"], 0, 0, 0, 0)])
        picks.append(value)
    return dict(zip(("sku", "qty", "unit_cents", "amount_cents"), picks))


def parse_page(words, numeric_cells=None):
    lines = rows_of(words)
    fields = {}
    issues = []
    items = []
    raw = []
    columns = None
    total_section = False
    for index, line in enumerate(lines, 1):
        raw.append({"line": index, "text": text_of(line), "box": box(line),
                    "word_confidence": [round(word.confidence, 2) for word in line]})
        label = label_row(line)
        if label:
            key, value = label
            if key in fields:
                issues.append(f"repeated_{key}")
            else:
                fields[key] = value
            if key in {"subtotal", "freight", "total"}:
                total_section = True
            continue
        header = table_header(line)
        if header:
            if columns:
                issues.append("repeated_table_header")
            columns = header
            continue
        if columns and not total_section:
            targeted = (numeric_cells or {}).get(index, {})
            if targeted:
                raw[-1]["numeric_reread"] = {
                    COLUMNS[column]: {"samples": [{"text": text_of(sample),
                                                  "word_confidence": [round(w.confidence, 2) for w in sample]}
                                                 for sample in variants],
                                      "slashed_zero_positions": zeros, "isolated_digit_check": confirmed}
                    for column, (variants, zeros, confirmed) in sorted(targeted.items())
                }
            item = read_cells(line, columns, targeted)
            if item is not None:
                items.append({**item, "line": index, "box": raw[-1]["box"], "text": raw[-1]["text"]})

    for key in ("invoice", "date", "po"):
        if fields.get(key) is None:
            issues.append(f"{key}_unreadable")
    if not columns:
        issues.append("table_header_unreadable")
    if not items:
        issues.append("items_unreadable")
    return {"fields": fields, "items": items, "raw_lines": raw, "issues": issues}


def parse_document(path, scratch, renderer, tesseract):
    import pdfplumber

    with pdfplumber.open(path) as pdf:
        if not 1 <= len(pdf.pages) <= 40:
            raise ValueError("Expected 1 to 40 pages per invoice")
        for page in pdf.pages:
            words = pdf_words(page)
            width, height = float(page.width), float(page.height)
            if max(width, height) > 1440 or min(width, height) < 100:
                raise ValueError("Unsupported source page dimensions")
            if len(words) >= 8:
                parsed = parse_page(words)
                mode = "selectable_text"
                coordinate_space = {"unit": "pdf_point", "width": width, "height": height}
            else:
                prefix = scratch / "page"
                subprocess.run([renderer, "-f", str(page.page_number), "-l", str(page.page_number),
                                "-singlefile", "-r", str(DPI), "-gray", "-png", str(path), str(prefix)],
                               capture_output=True, timeout=40, check=True)
                page_path = prefix.with_suffix(".png")
                parsed, angle = scan_words(page_path, tesseract, page.page_number == len(pdf.pages))
                with Image.open(page_path) as rendered:
                    width, height = rendered.size
                page_path.unlink()
                mode = "pixel_ocr"
                coordinate_space = {"unit": "deskewed_pixel", "width": width, "height": height,
                                    "dpi": DPI, "rotation_degrees": angle}
            yield {"page": page.page_number, "mode": mode, "coordinate_space": coordinate_space, **parsed}
