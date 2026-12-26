"""Reading leads and original-page previews. No generated lead is evidence in its own right."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import struct
import subprocess
from pathlib import Path

# Keep the spelling, prefix and panel of the source. 'Table' or 'Fig.' without a
# number cannot anchor a claim. A reference in prose is not necessarily a caption.
LABEL = re.compile(
    r"(?:(?<![a-z0-9])(?:(?:supplementary|supplemental|suppl\.?|extended\s+data)\s+)?"
    r"(?:fig(?:ure)?s?|tab(?:le)?s?|eq(?:uation)?s?)\.?"
    r"|(?:补充|扩展数据|附)?(?:图|表|公式|式))"
    r"[\s~\u00a0]*(?:[(（](?:[a-z]{0,2}\d+(?:[.-]\d+)*[a-z]?)[)）]|"
    r"(?:[a-z]{0,2}\d+(?:[.-]\d+)*[a-z]?|[IVXLCDM]{1,7}))"
    r"(?:[ \t]?[(（][a-z][)）])?(?![a-z0-9])",
    re.IGNORECASE,
)
HEADING = re.compile(
    r"^(?:#{1,6}\s+|\\(?:sub)*section\*?\{|(?:\d+(?:\.\d+)*\.?\s+|[一二三四五六七八九十]+、)?"
    r"(?:abstract|introduction|background|methods?|materials and methods|results?|discussion|"
    r"conclusions?|limitations?|references|appendix|supplementary material|"
    r"摘要|引言|研究背景|实验方法|材料与方法|方法|结果|讨论|结论|局限性|参考文献|附录)(?:\s*(?:[:：]|$)|\s+and\s+))",
    re.IGNORECASE,
)
CUES = {
    "question": r"\b(?:aims?|objectives?|hypothes[ie]s|research question|we ask|we investigate)\b|目的|旨在|研究问题|假设",
    "method": r"\b(?:methods?|protocol|study design|randomi[sz]ed|participants|measured|sample size|baseline)\b|方法|流程|实验设计|样本|对照组|基线",
    "result": r"\b(?:results?|findings?|we (?:found|observed|show)|increased|decreased|compared with|confidence interval|conclusions?)\b|结果|发现|观察到|置信区间|结论",
    "limit": r"\b(?:limitations?|caveats?|cannot|uncertain\w*|not significant|no evidence|underpowered|bias|future work)\b|局限|限制|尚未|不能|不确定|未达显著|偏倚",
    "schematic": r"\b(?:schematic\w*|cartoon|illustration|conceptual|simulated)\b|示意|模拟|概念图",
    "prior": r"\b(?:previous studies|prior work|adapted from|reproduced from|et al\.)|前人|已有研究|改绘自|引自|转载",
}
CUES = {k: re.compile(v, re.IGNORECASE) for k, v in CUES.items()}
FIELDS = {
    "question": {"research_question", "question", "aim", "objective", "hypothesis", "研究问题", "目的"},
    "method": {"method", "methods", "design", "protocol", "methodology", "方法", "实验设计"},
    "result": {"result", "results", "finding", "findings", "conclusion", "conclusions", "结果", "结论"},
    "limit": {
        "limits",
        "limitation",
        "limitations",
        "uncertainty",
        "caveat",
        "caveats",
        "局限",
        "限制",
    },
    "caption?": {"caption", "figure_caption", "table_caption", "legend", "图注", "表注"},
}


def labels(text):
    """Literal reference candidates, in reading order (not resolved identities)."""
    return [m.group(0) for m in LABEL.finditer(text)]


def leads(path, locator, code, text):
    # Do not infer that a field name or an instruction constitutes a scientific fact.
    if re.fullmatch(
        r"(?:(?:slide[-_])?work[-_]?order|task|instructions?|output[-_]contract|rubric|"
        r"execution[-_]contract|resources|(?:target[-_])?template)\.[a-z0-9]+",
        Path(path).name.lower(),
    ) or re.search(
        r"/(?:output_contract|workorder|presentation_constraints)(?:/|$)", locator, re.IGNORECASE
    ):
        return
    if len(text) < 2:
        return
    field = (
        re.sub(r"/\d+$", "", locator).rsplit("/", 1)[-1].casefold() if locator.startswith("#/") else ""
    )
    for line in re.finditer(r"[^\r\n]+", text):
        s = line.group().strip()
        if not s:
            continue
        base = line.start() + line.group().find(s)
        # Include enough context on each side without flooding the model with entire sections.
        marks = [(m.start(), "label") for m in LABEL.finditer(s)]
        if line.start() == 0 and len(s) >= 5 and not re.fullmatch(r"[-+.0-9%eE ]+", s):
            marks.extend((0, key + "-field") for key, names in FIELDS.items() if field in names)
        if HEADING.search(s):
            marks.append((0, "section"))
        elif len(s) <= 120 and re.match(r"^\d+(?:\.\d+)+\.?\s+[A-Z\u4e00-\u9fff]", s):
            marks.append((0, "section?"))
        if LABEL.match(s) or re.match(r"^\\caption\*?\{", s):
            marks.append((0, "caption?"))
        for key, pat in CUES.items():
            marks.extend((m.start(), key) for m in pat.finditer(s))
        start, tags = 0, []
        for pos, tag in sorted(marks) + [(len(s) + 300, "")]:
            if pos >= start + 180 and tags:
                quote = s[start : start + 260]
                yield dict(
                    id=code,
                    path=path,
                    locator=locator,
                    offset=base + start,
                    tags=tags,
                    labels=labels(quote),
                    quote=quote,
                )
                tags = []
            if not tags:
                start = max(0, pos - 64)
            if tag not in tags:
                tags.append(tag)


def pymupdf():
    try:
        import pymupdf as fitz
    except ImportError:
        import fitz
    return fitz


def pdf_pages(path):
    """Return one record for each physical page. Keep original line breaks and empty pages."""
    errors = []
    try:
        fitz = pymupdf()
        with fitz.open(str(path)) as doc:
            if doc.needs_pass:
                raise PermissionError(
                    "encrypted PDF requires a password. Request an accessible original"
                )
            return [page.get_text("text", sort=True) for page in doc], "PyMuPDF"
    except PermissionError:
        raise
    except Exception as exc:
        errors.append(str(exc))
    if shutil.which("pdftotext"):
        run = subprocess.run(
            ["pdftotext", "-layout", "-enc", "UTF-8", str(path), "-"],
            capture_output=True,
            check=False,
            timeout=60,
        )
        if not run.returncode:
            pages = run.stdout.decode().split("\f")
            return pages[:-1] if not pages[-1].strip() else pages, "pdftotext"
        errors.append(run.stderr.decode(errors="replace")[:300])
    try:
        from pypdf import PdfReader

        doc = PdfReader(path)
        if doc.is_encrypted and not doc.decrypt(""):
            raise PermissionError("encrypted PDF requires a password. Request an accessible original")
        return [page.extract_text() or "" for page in doc.pages], "pypdf"
    except PermissionError:
        raise
    except Exception as exc:
        errors.append(str(exc))
    raise RuntimeError("PDF extraction failed (PyMuPDF, pdftotext or pypdf). " + " / ".join(errors))


def rect(bounds):
    return [round(v, 3) for v in bounds]


def _preview(path, n, png, detail, dpi):
    try:
        fitz = pymupdf()
    except ImportError:
        fitz = None
    if fitz is None:
        if not shutil.which("pdftoppm"):
            raise RuntimeError("Preview requires PyMuPDF or pdftoppm")
        select = ["-f", str(n), "-l", str(n)]
        scale = ["-scale-to", "2400"]
        if shutil.which("pdfinfo"):
            result = subprocess.run(
                ["pdfinfo", *select, "-box", str(path)],
                timeout=15,
                check=False,
                env={**os.environ, "LC_ALL": "C"},
                capture_output=True,
            )
            prefix = rf"(?m)^Page(?:\s+{n})?\s+"
            info = result.stdout.decode(errors="replace")
            box = re.search(prefix + r"CropBox:\s+([0-9.+ \t-]+)$", info)
            rot = re.search(prefix + r"rot:\s+(-?\d+)", info)
            if box and rot:
                x0, y0, x1, y1 = map(float, box[1].split())
                size = [x1 - x0, y1 - y0]
                rotation = int(rot[1]) % 360
                if min(size) > 0:
                    use_dpi = min(dpi, 4500 * 72 / max(size))
                    scale = ["-r", str(use_dpi)]
                    detail.update(
                        rotation=rotation,
                        size_pt=size[::-1] if rotation % 180 else size,
                        pixels_per_pt=use_dpi / 72,
                    )
        run = subprocess.run(
            ["pdftoppm", "-png", "-singlefile", "-cropbox", *scale, *select, str(path)],
            capture_output=True,
            check=False,
            timeout=35,
        )
        data = run.stdout
        if run.returncode or not data.startswith(b"\x89PNG"):
            raise RuntimeError("PDF preview failed: " + run.stderr.decode(errors="replace")[:300])
        png.write_bytes(data)
        detail.update(
            engine="pdftoppm",
            size_px=list(struct.unpack(">II", data[16:24])),
            note="No glyph coordinates. Confirm page rotation and crop box before cropping.",
        )
        return
    with fitz.open(str(path)) as doc:
        page = doc[n - 1]
        rotation = page.rotation
        if rotation:
            detail["note"] = "Rotated sheet. This preview is upright, check coordinates before reuse."
        detail.update(
            engine="PyMuPDF",
            rotation=rotation,
            size_pt=rect(page.rect)[2:],
            units="points from top left of displayed crop box, x0 y0 x1 y1",
        )
        matrix = page.rotation_matrix

        def upright(box):
            return rect(fitz.Rect(box) * matrix)

        # Do not embed image streams in JSON. A raster can be only part of a panel.
        detail["embedded_image_rects"] = [upright(x["bbox"]) for x in page.get_image_info()]
        rows = []
        for block in page.get_text("dict", flags=0).get("blocks", []):
            for line in block.get("lines", []):
                value = "".join(span["text"] for span in line["spans"])
                rows.append(dict(text=value, box=upright(line["bbox"]), labels=labels(value)))
        detail["lines"] = rows
        factor = min(dpi / 72, 4500 / max(page.rect.width, page.rect.height))
        pix = page.get_pixmap(matrix=fitz.Matrix(factor, factor), alpha=False)
        pix.save(str(png))
        detail.update(size_px=[pix.width, pix.height], pixels_per_pt=factor)


def preview(source, work, identifier, ocr=None):
    """Inspect an indexed page, keeping OCR separate from all evidence and build inputs."""
    work, source = work.resolve(), source.resolve()
    if source == work or source in work.parents:
        raise ValueError("Use work outside input")
    with (work / "evidence.jsonl").open(encoding="utf-8") as f:
        row = next(
            (r for r in map(json.loads, f) if identifier in (r["id"], r["path"] + "::" + r["locator"])),
            None,
        )
    if not row or row.get("kind") != "pdf" or not re.fullmatch(r"E[a-f0-9]{10}", row["id"]):
        raise ValueError("Specify an indexed PDF page ID, or relative/path.pdf::p.1")
    info = json.loads((work / "inventory.json").read_text(encoding="utf-8"))
    expected = info["files"][row["path"]]["sha256"]
    path = (source / row["path"]).resolve()
    if source not in path.parents or not path.is_file():
        raise ValueError("Missing original PDF. Use the same --input and --work as for indexing")
    with path.open("rb") as file:
        sha = hashlib.sha256()
        for block in iter(lambda: file.read(1048576), b""):
            sha.update(block)
        if sha.hexdigest() != expected:
            raise ValueError("PDF changed after indexing. Re-index the current inputs")
    n = int(row["locator"][2:])
    name = "page-" + row["id"]
    png, dest = work / (name + ".png"), work / (name + ".json")
    detail = {k: row[k] for k in ("id", "path", "locator")}
    detail.update(sha256=expected, preview=str(png), coordinates=str(dest))
    _preview(path, n, png, detail, 216 if ocr else 144)
    if ocr:
        try:
            if not re.fullmatch(r"[a-zA-Z0-9_+]+", ocr):
                raise ValueError("Choose an installed Tesseract language, e.g. eng or chi_sim+eng")
            cmd = ["tesseract", str(png), "stdout", "-l", ocr]
            output = subprocess.run(cmd, capture_output=True, text=True, timeout=45, check=False)
            if output.returncode:
                raise RuntimeError(output.stderr[:300])
            detail.update(ocr_language=ocr, unverified_ocr=output.stdout)
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
            detail["ocr_error"] = str(exc)
    dest.write_text(json.dumps(detail, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return {k: v for k, v in detail.items() if k not in ("lines", "unverified_ocr")}
