"""Isolated Impress export and independent page-level inspection. Python 3.9+."""

import hashlib
import os
import posixpath
import re
import shutil
import subprocess
import sys
import unicodedata
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory
from xml.etree import ElementTree as ET
from zipfile import ZipFile

from evidence import key, tokens
from visuals import contrast_ratio


def _run(*argv, timeout=30, extra_env=None):
    proc = subprocess.run(
        [str(a) for a in argv],
        timeout=timeout,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        env=dict(os.environ, LC_ALL="C.UTF-8", **(extra_env or {})),
    )
    if proc.returncode:
        raise RuntimeError(
            f"{Path(argv[0]).name} exited {proc.returncode}: {(proc.stderr or proc.stdout)[-400:]}"
        )
    return proc.stdout.strip()


def _fold(text):
    # Compare text despite font ligatures, line wrapping and bullet substitution.
    return "".join(c for c in unicodedata.normalize("NFKC", text).casefold() if c.isalnum())


def _shape_boxes(slide):
    # Inspect saved native geometry. Rotated and grouped content needs visual review.
    for obj in slide.findall("./{*}cSld/{*}spTree/*"):
        tag = obj.tag.rsplit("}", 1)[-1]
        if tag not in ("sp", "graphicFrame", "pic"):
            continue
        trans = obj.find("./{*}spPr/{*}xfrm")
        if trans is None:
            trans = obj.find("./{*}xfrm")
        if trans is None or trans.get("rot", "0") != "0":
            continue
        pos, dim = trans.find("{*}off"), trans.find("{*}ext")
        ident = obj.find("./*/{*}cNvPr")
        if pos is None or dim is None or ident is None or ident.get("hidden") in ("1", "true"):
            continue
        x, y, w, h = [
            int(node.get(attr, "0")) / 12700
            for node, attr in [(pos, "x"), (pos, "y"), (dim, "cx"), (dim, "cy")]
        ]
        if min(w, h) <= 0:
            continue
        ph = obj.find("./*/{*}nvPr/{*}ph")
        typ = ph.get("type", "") if ph is not None else ""
        text = _fold("".join(e.text or "" for e in obj.findall(".//{*}t")))
        sizes = {int(r.get("sz")) / 100 for r in obj.findall(".//{*}rPr") if r.get("sz", "").isdigit()}
        yield dict(
            id=ident.get("id"),
            name=ident.get("name") or tag,
            kind=tag,
            ph=typ,
            text=text,
            pt=next(iter(sizes)) if len(sizes) == 1 else None,
            rect=(x, y, x + w, y + h),
        )


def _source(pptx, frames=None):
    """Read actual, ordered slide parts; ignore speaker notes and dynamic fields."""
    with ZipFile(pptx) as z:
        p = ET.fromstring(z.read("ppt/presentation.xml"))
        box = p.find("{*}sldSz")
        ratio = float(box.get("cx")) / float(box.get("cy")) if box is not None else None
        rels = ET.fromstring(z.read("ppt/_rels/presentation.xml.rels"))
        parts = {
            r.get("Id"): posixpath.normpath(posixpath.join("ppt", r.get("Target"))).lstrip("/")
            for r in rels
            if r.get("Type").endswith("/slide")
        }
        pages = []
        for s in p.findall("{*}sldIdLst/{*}sldId"):
            rid = next(v for k, v in s.items() if k.endswith("}id"))
            slide = ET.fromstring(z.read(parts[rid]))
            if frames is not None:
                frames[len(pages) + 1] = list(_shape_boxes(slide))
            paragraphs = []
            for par in slide.iterfind(".//{*}p"):
                line = "".join(t.text or "" for t in par.findall("{*}r/{*}t")).strip()
                if line:
                    paragraphs.append(line)
            pages.append(paragraphs)
        return ratio, pages


def _font_check(fonts, report):
    match = shutil.which("fc-match")
    table = report["fontconfig"] = {}
    for name in sorted(set(fonts)):
        if not name or name.startswith("+"):
            continue
        if not match:
            report["warnings"].append("fc-match unavailable. Check actual PDF fonts.")
            break
        try:
            found = _run(match, "-f", "%{family}", "--", name, timeout=3)
            table[name] = found
            if _fold(name) not in {_fold(x) for x in found.split(",")}:
                report["warnings"].append(
                    f"Fontconfig resolves {name!r} to {found!r}. Check substitution."
                )
        except Exception as exc:
            report["warnings"].append(f"Font resolution unavailable: {exc}")
            break


def _comparison(n, text, titles, source, report):
    page = {"page": n, "extracted_chars": len(text.strip())}
    seen = _fold(text)
    page["extracted_numbers"] = [key(v) for v in tokens(text)]
    if n <= len(titles) and _fold(titles[n - 1]):
        title = titles[n - 1]
        required = Counter(key(v) for v in tokens(title))
        missing = required - Counter(page["extracted_numbers"])
        page["title_found"] = _fold(title) in seen and not missing
        if missing:
            report["issues"].append(
                f"p{n}: PDF title values or signs need confirmation: {list(missing)}"
            )
        if not page["title_found"]:
            report["warnings"].append(
                f"p{n}: title not contiguous in extracted PDF text. Inspect preview."
            )
    if n <= len(source) and source[n - 1]:
        lines = source[n - 1]
        wanted = _fold("".join(lines))
        if wanted:
            missing = Counter(wanted) - Counter(seen)
            coverage = 1 - sum(missing.values()) / len(wanted)
            page["text_character_coverage"] = round(coverage, 4)
            if coverage < 0.90:
                report["issues"].append(
                    f"p{n}: {coverage:.0%} text character coverage. Check clipping, order and font encoding."
                )
            elif coverage < 0.99:
                report["warnings"].append(
                    f"p{n}: some PPTX text absent from PDF extraction. Check preview."
                )
            if missing:
                page["unmatched_characters"] = "".join(missing.elements())[:100]
                page["inspect_lines"] = [line[:90] for line in lines if _fold(line) not in seen][:5]
    if "\ufffd" in text or "\x00" in text or "\u25a1" in text:
        report["warnings"].append(f"p{n}: possible missing glyph or square symbol. Inspect preview.")
    return page


def _blank_text(pix, spans, scale, pixels=None):
    # ActualText in a PDF can contain perfect Unicode for a completely blank glyph.
    # Check rendered span crops for uniform colour, including nonwhite backgrounds.
    if pixels is None:
        pixels = pix.samples
    for s in spans:
        visible_text = _fold(s["text"])
        if len(visible_text) < 2 and visible_text.isascii():
            continue
        x, y, r, b = (round(c * scale) for c in s["bbox"])
        x, y, r, b = max(x, 0), max(y, 0), min(r, pix.width), min(b, pix.height)
        if r - x < 4 or b - y < 5:
            continue
        start = pix.stride * y + pix.n * x
        row = pixels[start : start + pix.n] * (r - x)
        if all(
            pixels[i : i + len(row)] == row
            for i in range(start, start + pix.stride * (b - y), pix.stride)
        ):
            yield {"text": s["text"][:60], "font": s["font"]}


def _contrast(pix, spans, scale, item, report):
    """Read flat local PDF backgrounds only. Do not assign a ratio to complex artwork."""
    if pix.n != 3:
        return
    pixels = pix.samples
    readings = []
    for span in spans:
        if not _fold(span["text"]) or not isinstance(span.get("color"), int):
            continue
        x, y, r, b = (round(c * scale) for c in span["bbox"])
        x, y, r, b = max(x, 0), max(y, 0), min(r, pix.width), min(b, pix.height)
        if r - x < 6 or b - y < 6:
            continue
        ink = (span["color"] & 0xFFFFFF).to_bytes(3, "big")
        counts = Counter()
        for v in range(y, b, max(1, (b - y) // 22)):
            for u in range(x, r, max(1, (r - x) // 48)):
                pos = v * pix.stride + u * 3
                counts[pixels[pos : pos + 3]] += 1
        if not counts:
            continue
        bg, count = counts.most_common(1)[0]
        if count < 0.55 * sum(counts.values()) or bg == ink:
            continue
        ratio = contrast_ratio(ink, bg)
        readings.append(
            dict(
                text=span["text"][:60],
                ink=ink.hex(),
                background=bg.hex(),
                ratio=round(ratio, 2),
                size_pt=round(span["size"], 1),
            )
        )
    item["contrast_samples"] = len(readings)
    if readings:
        item["lowest_contrast"] = min(readings, key=lambda v: v["ratio"])
    low = [v for v in readings if v["ratio"] < 3]
    if low:
        item["low_contrast"] = low[:6]
        sample = min(low, key=lambda v: v["ratio"])
        target = report["issues"] if sample["ratio"] < 2 else report["warnings"]
        target.append(
            f"p{item['page']}: low PDF contrast {sample['ratio']} for {sample['text']!r}. "
            "Check the crop and choose a permitted light or dark theme colour."
        )


def _compare_frames(item, spans, frames, pix, scale, report):
    n = item["page"]
    recognized = [(s, _fold(s["text"])) for s in spans]
    matched = {}
    severe = Counter()
    spill = []
    # Assign a span only when it is distinctive enough to map to a single native frame.
    for span, phrase in recognized:
        if len(phrase) < (3 if phrase.isascii() else 2) or phrase.isnumeric():
            continue
        choices = [f for f in frames if phrase in f["text"]]
        if len(choices) != 1:
            continue
        f = choices[0]
        measured = matched.setdefault(
            f["id"], {"name": f["name"], "run_pt": f["pt"], "pdf_pt": set(), "pdf_fonts": set()}
        )
        measured["pdf_pt"].add(round(span["size"], 1))
        measured["pdf_fonts"].add(span["font"])
        x, y, r, b = f["rect"]
        u, v, w, h = span["bbox"]
        # Use line centres vertically: font bounding boxes may include wide ascender margins.
        delta = max(x - u, w - r, y - (v + h) / 2, (v + h) / 2 - b)
        if f["kind"] == "sp" and len(phrase) >= 8 and delta > max(12, span["size"]):
            severe[f["id"]] += 1
        if delta > max(3, 0.25 * span["size"]) and len(spill) < 6:
            spill.append(
                dict(shape=f["id"], name=f["name"], text=span["text"][:65], excess_pt=round(delta, 1))
            )
    item["native_frames_matched"] = len(matched)
    for measurement in matched.values():
        measurement["pdf_pt"] = sorted(measurement["pdf_pt"])
        measurement["pdf_fonts"] = sorted(measurement["pdf_fonts"])
    item["matched_text_styles"] = matched
    for sid, count in severe.items():
        if count > 1:
            report["issues"].append(
                f"p{n} {matched[sid]['name']}: {count} PDF text spans extend "
                "over a font height past the frame. Shorten or reposition the text."
            )
    if spill:
        item["possible_frame_overflow"] = spill
        names = list(dict.fromkeys(x["name"] for x in spill))
        report["warnings"].append(
            f"p{n}: PDF text may extend beyond its own frame: {names}. "
            "Check frame coordinates, line breaks and neighbouring content."
        )
    samples = None
    for f in frames:
        x, y, r, b = f["rect"]
        if f["ph"] in ("dt", "ftr", "sldNum") and f["text"]:
            local = []
            for s, phrase in recognized:
                u, v, w, h = s["bbox"]
                if x - 3 <= (u + w) / 2 <= r + 3 and y - 3 <= (v + h) / 2 <= b + 3:
                    local.append(phrase)
            found = f["text"] in ("".join(local) if f["ph"] != "sldNum" else local)
            item.setdefault("running_fields", []).append(dict(shape=f["id"], type=f["ph"], found=found))
            if not found:
                report["warnings"].append(
                    f"p{n}: cannot confirm {f['ph']} slot in PDF. Check field "
                    "visibility, numbering and template footer settings."
                )
        if f["kind"] == "pic" and min(r - x, b - y) >= 20:
            # A real figure must have visible variation in its own rendered crop.
            crop = dict(text="figure", font="", bbox=[x + 1, y + 1, r - 1, b - 1])
            if samples is None:
                samples = pix.samples
            blank = bool(list(_blank_text(pix, [crop], scale, samples)))
            item.setdefault("image_crops", []).append(dict(shape=f["id"], uniform=blank))
            if blank:
                report["warnings"].append(
                    f"p{n}: picture {f['name']} is uniformly coloured in PDF. "
                    "Check source, transparency and occlusion."
                )


def _geometry(page, item, ratio, report, pix, scale, frames=()):
    n = item["page"]
    rect = page.rect
    item["size_pt"] = [round(rect.width, 2), round(rect.height, 2)]
    if ratio and abs((rect.width / rect.height) / ratio - 1) > 0.005:
        report["issues"].append(f"p{n}: PDF aspect ratio differs from slide canvas.")
    details = page.get_text("dict", flags=0)
    spans = [
        s
        for b in details["blocks"]
        for line in b.get("lines", [])
        for s in line["spans"]
        if s["text"].strip()
    ]
    item["fonts"] = sorted({s["font"] for s in spans})
    _contrast(pix, spans, scale, item, report)
    invisible = list(_blank_text(pix, spans, scale))
    if invisible:
        item["uniform_text_crops"] = invisible[:8]
        report["issues"].append(
            f"p{n}: extracted text has no visible ink. Check font support, colour or occlusion."
        )
    if spans:
        item["smallest_text_pt"] = round(min(s["size"] for s in spans), 1)
    if frames:
        _compare_frames(item, spans, frames, pix, scale, report)
    outside = []
    conflicts = []
    active = []
    for s in sorted(spans, key=lambda s: s["bbox"][1]):
        x, y, r, b = s["bbox"]
        if x < -2 or y < -2 or r > rect.width + 2 or b > rect.height + 2:
            outside.append(s["text"][:70])
        active = [t for t in active if t["bbox"][3] > y]
        for t in active:
            u, v, w, h = t["bbox"]
            dx, dy = min(w, r) - max(x, u), min(h, b) - y
            if (
                dx > 3
                and dy > 0
                and len(conflicts) < 5
                and dx * dy > 0.45 * min((r - x) * (b - y), (w - u) * (h - v))
            ):
                conflicts.append([t["text"][:45], s["text"][:45]])
        active.append(s)
    if outside:
        item["outside_text_bounds"] = outside[:5]
        report["warnings"].append(f"p{n}: text bounds outside page. Inspect PDF edges.")
    if conflicts:
        item["possible_text_collisions"] = conflicts
        report["warnings"].append(f"p{n}: possible overlapping text. Inspect indicated spans.")


def _fitz(pdf, root, report, ratio, source, titles, frames=None):
    try:
        import pymupdf as fitz
    except ImportError:
        import fitz
    with fitz.open(str(pdf)) as doc:
        report["inspector"] = "PyMuPDF"
        report["inspector_version"] = getattr(fitz, "VersionBind", None)
        report["pdf_producer"] = (doc.metadata or {}).get("producer")
        report["pdf_creator"] = (doc.metadata or {}).get("creator")
        report["pages"] = len(doc)
        for n, page in enumerate(doc, 1):
            target = f"previews/page-{n:03}.png"
            scale = 1440 / max(page.rect.width, page.rect.height)
            pix = page.get_pixmap(matrix=fitz.Matrix(scale, scale), alpha=False)
            pix.save(str(root / target))
            report["previews"].append(target)
            item = _comparison(n, page.get_text(), titles, source, report)
            report["inspection"].append(item)
            _geometry(page, item, ratio, report, pix, scale, (frames or {}).get(n, []))


def _poppler(pdf, root, tmp, report, source, titles):
    report.update(inspector="Poppler", inspection=[], previews=[])
    report["warnings"].append("No span geometry check in Poppler mode. Review the page previews.")
    if shutil.which("pdfinfo"):
        try:
            info = _run("pdfinfo", pdf)
            for label in ("Creator", "Producer"):
                match = re.search(r"(?m)^" + label + r":[ \t]*(.+)$", info)
                if match:
                    report["pdf_" + label.lower()] = match.group(1).strip()
            count = re.search(r"(?m)^Pages:\s*(\d+)", info)
            if count:
                report["pages"] = int(count.group(1))
        except Exception as exc:
            report["warnings"].append(f"Counting rasterized pages instead: {exc}")
    if shutil.which("pdftotext"):
        try:
            _run("pdftotext", "-layout", "-enc", "UTF-8", pdf, tmp / "extract.txt")
            texts = (tmp / "extract.txt").read_text(encoding="utf-8").split("\f")
            if texts and not texts[-1].strip():
                texts.pop()
            for n, text in enumerate(texts, 1):
                report["inspection"].append(_comparison(n, text, titles, source, report))
        except Exception as exc:
            report["warnings"].append(f"Cannot extract PDF text: {exc}")
    else:
        report["warnings"].append("Text comparison unavailable. Check titles and numbers in PNGs.")
    if shutil.which("pdffonts"):
        try:
            report["pdffonts"] = _run("pdffonts", pdf).splitlines()[:80]
        except Exception as exc:
            report["warnings"].append(f"Cannot inventory PDF fonts: {exc}")
    _run("pdftoppm", "-scale-to", "1440", "-png", pdf, tmp / "page", timeout=90)
    for img in sorted(tmp.glob("page-*.png"), key=lambda f: int(f.stem.split("-")[-1])):
        n = int(img.stem.split("-")[-1])
        target = f"previews/page-{n:03}.png"
        shutil.move(str(img), root / target)
        report["previews"].append(target)
    if not report["pages"]:
        report["pages"] = len(report["previews"])


def _sheet(root, report):
    from PIL import Image, ImageDraw

    pages = report["previews"]
    cols = 2 if len(pages) <= 12 else 3
    rows = (len(pages) + cols - 1) // cols
    board = Image.new("RGB", (cols * 492, rows * 306), "#e5e7eb")
    draw = ImageDraw.Draw(board)
    for i, path in enumerate(pages):
        x, y = i % cols * 492, i // cols * 306
        with Image.open(root / path) as im:
            im.thumbnail((480, 270))
            board.paste(im, (x + (492 - im.width) // 2, y + (282 - im.height) // 2))
        draw.text((x + 8, y + 284), f"{i + 1} / {len(pages)}", fill="#1f2937")
    board.save(root / "contact.png")
    report["contact"] = "contact.png"


def render(pptx, out, work, expected, titles, fonts):
    """Export into dedicated output paths. No old PDF can satisfy a failed run."""
    pptx, out, work = (Path(p).resolve() for p in (pptx, out, work))
    result = dict(
        status="failed",
        issues=[],
        warnings=[],
        pdf=None,
        pages=0,
        previews=[],
        inspection=[],
        expected=expected,
    )
    try:
        work.mkdir(parents=True, exist_ok=True)
        if (out / "previews").is_symlink():
            raise ValueError("Use a dedicated previews directory.")
        (out / "previews").mkdir(parents=True, exist_ok=True)
        pdf = out / "presentation.pdf"
        previews = [
            f for f in (out / "previews").glob("page-*.png") if re.fullmatch(r"page-\d+\.png", f.name)
        ]
        for f in [pdf, out / "contact.png", *previews]:
            f.unlink(missing_ok=True)
        if not pptx.is_file():
            raise FileNotFoundError("Missing source deck")
        office = shutil.which("soffice") or shutil.which("libreoffice")
        if not office:
            raise FileNotFoundError("Install LibreOffice Impress to render the editable PPTX.")
        result["renderer"] = Path(office).name
        _font_check(fonts, result)
        ratio, source, frames = None, [], {}
        try:
            ratio, source = _source(pptx, frames)
        except Exception as exc:
            result["warnings"].append(f"Cannot extract original slide text: {exc}")
        with TemporaryDirectory(prefix="export-", dir=work) as folder:
            tmp = Path(folder)
            profile = "-env:UserInstallation=" + (tmp / "profile").as_uri()
            extra = {}
            if sys.platform == "darwin" and not os.getenv("FONTCONFIG_FILE"):
                # Headless macOS builds may only see their bundled Latin fonts.
                conf = tmp / "fonts.conf"
                cfg = ET.Element("fontconfig")
                for d in ["/System/Library/Fonts", "/Library/Fonts", "~/Library/Fonts"]:
                    ET.SubElement(cfg, "dir").text = d
                ET.SubElement(cfg, "cachedir").text = str(tmp / "cache")
                ET.ElementTree(cfg).write(conf, encoding="utf-8")
                extra["FONTCONFIG_FILE"] = str(conf)
                result["macos_fontconfig"] = "System and user fonts in export process"
            _run(
                office,
                profile,
                "--headless",
                "--norestore",
                "--convert-to",
                "pdf:impress_pdf_Export",
                "--outdir",
                tmp,
                pptx,
                timeout=105,
                extra_env=extra,
            )
            converted = tmp / (pptx.stem + ".pdf")
            if not converted.is_file():
                raise RuntimeError("Impress did not create a PDF. Check input and import filters.")
            with converted.open("rb") as stream:
                if stream.read(5) != b"%PDF-":
                    raise RuntimeError("Impress produced invalid PDF header.")
            shutil.move(str(converted), pdf)
            result["pdf"] = pdf.name
            result["pdf_sha256"] = hashlib.sha256(pdf.read_bytes()).hexdigest()
            try:
                _fitz(pdf, out, result, ratio, source, titles, frames)
            except Exception as exc:
                result["warnings"].append(f"PyMuPDF unavailable or failed: {exc}")
                _poppler(pdf, out, tmp, result, source, titles)
        if result["pages"] != expected:
            result["issues"].append(
                f"PDF has {result['pages']} pages, expected {expected}. Check for hidden slides."
            )
        if len(result["previews"]) != result["pages"] or not result["previews"]:
            result["issues"].append("Incomplete PDF previews.")
        elif len(result["previews"]) <= 100:
            try:
                _sheet(out, result)
            except Exception as exc:
                result["warnings"].append(f"No contact sheet: {exc}")
    except Exception as exc:
        result["issues"].append(f"Export/inspection error: {exc}")
    if result["pdf"]:
        result["status"] = "partial" if result["issues"] else "ok"
    return result
