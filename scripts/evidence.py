"""Evidence lookup, exact quote checks, numeric triage and input/slide coverage."""

from __future__ import annotations

import csv
import json
import math
import os
import re
import shutil
import struct
import subprocess
from io import StringIO
from pathlib import Path

from package import digest


def read(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def write(path, data):
    Path(path).write_text(
        json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
        encoding="utf-8",
    )


def listed(value):
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


_FOLD = str.maketrans("０１２３４５６７８９−－＋％．＜＞＝", "0123456789--+%.<>=")
_NUMBER = re.compile(
    r"(?:[<>≤≥]=?[ \t]*)?(?:[+\-±][ \t]*)?(?:(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?|\.\d+)(?:[eE][+-]?\d+)?(?:[ \t]*[%‰])?"
)
_MARKER = re.compile(
    r"(?P<type>(?<![A-Za-z])(?:fig(?:ure)?|tab(?:le)?|eq(?:uation)?)|图|表|公式|式)"
    r"\.?[ \t]*(?P<paren>[(（])?[ \t]*(?P<id>[A-Za-z]{0,2}\d+(?:[.-]\d+)*(?:[a-zA-Z]|[ \t]?[(（][a-zA-Z][)）])?"
    r"|(?-i:[IVXLCDM]{1,7}|[A-Z])|[一二三四五六七八九十百零]{1,5}(?=$|[\s，。、：；,:;.)）]|显示|所示|列出|可见))"
    r"(?![a-zA-Z0-9])(?(paren)[）)])",
    re.IGNORECASE,
)


def tokens(text):
    # Keep precision, sign, exponent, inequality, uncertainty and percentages.
    # The dot in e.g. Fig.2 is punctuation, not a decimal point.
    text = re.sub(r"(?i)\b(fig|eq|tab)\.(?=\d)", r"\1 ", text.translate(_FOLD))
    return _NUMBER.findall(text)


def key(v):
    return "".join(v.translate(_FOLD).split()).replace("≤", "<=").replace("≥", ">=")


def _spans(text):
    """Use character offsets in the original text. The translation is length preserving."""
    text = text.translate(_FOLD)
    start = 0
    for match in _MARKER.finditer(text):
        for num in _NUMBER.finditer(text, start, match.start()):
            yield num, key(num[0])
        kind = match["type"].lower()
        group = (
            "fig"
            if kind == "图" or kind.startswith("fig")
            else ("tab" if kind == "表" or kind.startswith("tab") else "eq")
        )
        code = re.sub(r"[\s()（）]", "", match["id"].lower())
        yield match, group + ":" + code
        start = match.end()
    for num in _NUMBER.finditer(text, start):
        yield num, key(num[0])


def mentions(text):
    """Distinguish a source label from a measured number, including in one sentence."""
    for match, number in _spans(text):
        yield match[0], number


def numeric_context(row, literal):
    """A substring of −0.050 is not evidence of a positive 0.05. Check both edges."""
    text = row["text"]
    if text == literal or not tokens(literal):
        return True
    if row["path"].lower().endswith(".csv"):
        cells = next(csv.reader(StringIO(text)), [])
        if any(literal in c for c in cells):
            return any(
                numeric_context({"path": "", "text": c}, literal) for c in cells if literal in c
            )
    spans = [m.span() for m, _ in _spans(text)]
    start = text.find(literal)
    while start >= 0:
        end = start + len(literal)
        if not any(a < start < b or a < end < b for a, b in spans):
            return True
        start = text.find(literal, start + 1)
    return False


def literal_span(row, quote):
    """Preserve the actual source bytes. Permit changes in existing whitespace only."""
    if isinstance(quote, str) and quote.strip():
        text = row["text"]
        if quote in text:
            return quote
        # Search collapsed text, then recover the original character positions.
        # This cannot invent spaces, merge numeric tokens or strip a minus sign.
        pieces = list(re.finditer(r"\S+", text))
        flat = " ".join(m[0] for m in pieces)
        needle = " ".join(quote.split())
        start = flat.find(needle)
        if start >= 0 and flat.find(needle, start + 1) == -1:
            cursor = 0
            for m in pieces:
                if cursor <= start < cursor + len(m[0]):
                    left = m.start() + start - cursor
                end = start + len(needle)
                if cursor < end <= cursor + len(m[0]):
                    return text[left : m.start() + end - cursor]
                cursor += len(m[0]) + 1
    raise ValueError(
        "Missing or ambiguous literal source span for " + row["id"] + ". Check raw PDF text."
    )


def crop_poppler(path, number, rect):
    """Rasterize an unrotated CropBox region at three pixels per PDF point."""
    if not all(shutil.which(name) for name in ("pdfinfo", "pdftoppm")):
        raise RuntimeError("PDF crop requires PyMuPDF or both pdfinfo and pdftoppm")

    def run(cmd):
        proc = subprocess.run(
            [*cmd, str(path.resolve())],
            capture_output=True,
            check=False,
            timeout=40,
            env={**os.environ, "LC_ALL": "C"},
        )
        if proc.returncode:
            raise ValueError(cmd[0] + " failed: " + proc.stderr.decode(errors="replace")[:300])
        return proc.stdout

    select = ["-f", str(number), "-l", str(number)]
    info = run(["pdfinfo", *select, "-box"]).decode(errors="replace")
    prefix = rf"(?m)^Page(?:\s+{number})?\s+"
    box = re.search(prefix + r"CropBox:\s+([0-9.+ \t-]+)$", info)
    rot = re.search(prefix + r"rot:\s+(-?\d+)", info)
    if not box or not rot or int(rot[1]) != 0:
        raise ValueError("Missing page bounds or rotated PDF. Inspect original orientation.")
    x0, y0, x1, y1 = map(float, box[1].split())
    a, b, c, d = rect
    if c > x1 - x0 + 0.01 or d > y1 - y0 + 0.01:
        raise ValueError("Crop extends beyond PDF page")
    x, y = math.floor(a * 3), math.floor(b * 3)
    w, h = math.ceil(c * 3) - x, math.ceil(d * 3) - y
    raw = run(
        [
            "pdftoppm",
            *select,
            "-singlefile",
            "-cropbox",
            "-png",
            "-r",
            "216",
            "-x",
            str(x),
            "-y",
            str(y),
            "-W",
            str(w),
            "-H",
            str(h),
        ]
    )
    if raw[:8] != b"\x89PNG\r\n\x1a\n" or struct.unpack(">II", raw[16:24]) != (w, h):
        raise ValueError("Unexpected PDF crop size. Verify PDF CropBox and selected region.")
    return raw


class Evidence:
    def __init__(self, source, work, inventory):
        self.source, self.work, self.inventory = source, work, inventory
        self.index = {}
        self.by_id = {}
        self.used = {}
        self.metadata = set()
        with (work / "evidence.jsonl").open(encoding="utf-8") as f:
            for line in f:
                row = json.loads(line)
                self.by_id[row["id"]] = row
                self.index[row["id"]] = row
                self.index[row["path"] + "::" + row["locator"]] = row

    def lookup(self, ref):
        identifier = ref.get("id", ref.get("ref")) if isinstance(ref, dict) else ref
        row = self.index.get(identifier)
        if not row:
            raise ValueError(
                f"Unknown evidence {identifier!r}. Search evidence.jsonl for the exact id or path::locator"
            )
        return row

    def cite(self, refs, n):
        found = []
        for ref in listed(refs):
            row = self.lookup(ref)
            txt = row["text"]
            if isinstance(ref, dict) and "quote" in ref:
                txt = literal_span(row, ref["quote"])
            record = {k: row[k] for k in ["id", "path", "locator"]}
            if isinstance(ref, dict) and "crop" in ref:
                record["crop_pt"] = ref["crop"]
            if isinstance(ref, dict) and "quote" in ref:
                if txt != ref["quote"]:
                    record["recovered_original_whitespace"] = True
                start = row["text"].index(txt)
                record["first_span"] = [start, start + len(txt)]
                record["occurrences"] = row["text"].count(txt)
                if not numeric_context(row, txt):
                    record["partial_number"] = True
            record["excerpt"] = txt[:450]
            if len(txt) > 450:
                record["truncated"] = True
            record["text_sha256"] = digest(txt.encode())
            record["file_sha256"] = self.inventory["files"][row["path"]]["sha256"]
            if record not in found:
                found.append(record)
            self.used.setdefault(row["id"], set()).add(n)
        return found

    def image(self, ref):
        row = self.lookup(ref)
        path = self.source / row["path"]
        if row.get("kind") == "image":
            raw = (self.work / row["asset"] if row.get("asset") else path).read_bytes()
            if row.get("asset") and digest(raw)[:20] not in row["asset"]:
                raise ValueError("Changed image bytes for " + row["id"])
            return raw
        if row.get("kind") != "pdf" or not isinstance(ref, dict) or "crop" not in ref:
            raise ValueError(
                "Use an indexed image, or {id: PDF page id, crop: [x0,y0,x1,y1]} in PDF points"
            )
        rect = ref["crop"]
        number = int(row["locator"][2:])
        if (
            not isinstance(rect, (list, tuple))
            or len(rect) != 4
            or not all(isinstance(v, (int, float)) and math.isfinite(v) for v in rect)
            or not (0 <= rect[0] < rect[2] and 0 <= rect[1] < rect[3])
            or (rect[2] - rect[0]) * (rect[3] - rect[1]) * 9 > 60_000_000
        ):
            raise ValueError(
                "Use a finite [x0,y0,x1,y1] PDF region within 60 megapixels at 216 dpi"
            )
        try:
            try:
                import pymupdf as fitz
            except ImportError:
                import fitz
        except ImportError:
            return crop_poppler(path, number, rect)
        with fitz.open(str(path)) as pdf:
            if pdf.needs_pass:
                raise ValueError("Encrypted PDF requires an authorized readable copy")
            page = pdf[number - 1]
            clip = fitz.Rect(rect)
            if clip.is_empty or not page.rect.contains(clip) or page.rotation:
                raise ValueError("Invalid or rotated source region, verify crop in PDF viewer")
            return page.get_pixmap(matrix=fitz.Matrix(3, 3), clip=clip, alpha=False).tobytes("png")

    def scientific(self, row):
        """A scheduling number or a template example cannot substantiate a measurement."""
        name = Path(row["path"]).name.lower()
        if (
            row["path"] in self.metadata
            or re.fullmatch(
                r"(?:(?:slide[-_])?work[-_]?order|task|instructions?|output[-_]contract|rubric|"
                r"execution[-_]contract|resources|(?:target[-_])?template)\.[a-z0-9]+",
                name,
            )
            or re.search(
                r"/(?:output_contract|workorder|presentation_constraints)(?:/|$)",
                row["locator"],
                re.IGNORECASE,
            )
        ):
            return False
        if name == "case.json":
            return bool(
                re.match(
                    r"^#/(?:materials?|data|sources?|evidence|results|paper|abstract|full_text|tables|figures)(?:/|$)",
                    row["locator"],
                    re.IGNORECASE,
                )
            )
        return row.get("kind") != "image"

    def check(self, text, refs, derived=None):
        # Local matches are candidates for review, not semantic entailment.
        matches = {}
        for ref in listed(refs):
            row = self.lookup(ref)
            if not self.scientific(row):
                continue
            raw = ref.get("quote", row["text"]) if isinstance(ref, dict) else row["text"]
            raw = literal_span(row, raw) if raw else raw
            if not numeric_context(row, raw):
                continue
            if raw == row["text"] and row["path"].lower().endswith(".csv"):
                raw = "\t".join(next(csv.reader(StringIO(raw)), []))
            for _, number in mentions(raw):
                matches.setdefault(number, set()).add(row["id"])
        if derived and any(not isinstance(v, str) or not v.strip() for v in derived.values()):
            raise ValueError("Every derivation requires a nonempty explanation")
        return {
            tok: dict(
                candidates=sorted(matches.get(number, [])),
                derivation=(derived or {}).get(tok),
            )
            for tok, number in mentions(text)
        }

    def coverage(self, plan):
        excluded = {}
        for k, reason in plan.get("omit", {}).items():
            if not reason:
                raise ValueError("Missing omission rationale for " + k)
            excluded[self.lookup(k)["id"]] = reason
        required = {self.lookup(k)["id"] for k in plan.get("required", [])}
        for name in listed(plan.get("required_paths")):
            ids = {r["id"] for r in self.by_id.values() if r["path"] == name}
            if not ids:
                raise ValueError("No evidence found in required file " + name)
            required.update(ids)
        for prefix in listed(plan.get("required_prefixes")):
            ids = {
                r["id"]
                for r in self.by_id.values()
                if (r["path"] + "::" + r["locator"]).startswith(prefix)
            }
            if not ids:
                raise ValueError("No evidence under " + prefix)
            required.update(ids)
        if excluded.keys() & self.used.keys():
            raise ValueError(
                "An evidence row is both omitted and cited: "
                + str(sorted(excluded.keys() & self.used.keys()))
            )
        result = []
        for code, rec in self.by_id.items():
            pages = sorted(self.used.get(code, []))
            result.append(
                dict(
                    id=code,
                    path=rec["path"],
                    locator=rec["locator"],
                    slides=pages,
                    required=code in required,
                    omission=excluded.get(code),
                    status="cited" if pages else "excluded" if code in excluded else "unmapped",
                )
            )
        return result


def retention(plan, records, evidence, issues):
    """Check requested verbatim material at actual slide destinations, not just the citation list."""
    report = []
    for item in plan.get("retain", []):
        row = evidence.lookup(item)
        quote = item.get("quote", row["text"])
        if not quote.strip() or quote not in row["text"]:
            raise ValueError("Check verbatim retention quote for " + row["id"])
        where = item.get("where", "slide")
        if where not in ("slide", "notes", "either"):
            raise ValueError("retain.where should be slide, notes or either")
        allowed = listed(item.get("pages"))
        hits = []
        for rec in records:
            n = rec["slide"]
            if (allowed and n not in allowed) or n not in evidence.used.get(row["id"], set()):
                continue
            # Do not count autogenerated timing and source markers as audience content.
            for field, text in (
                ("slide", rec["rendered_text"]),
                ("notes", rec["notes"]),
            ):
                if (
                    where in (field, "either")
                    and quote in text
                    and numeric_context({"path": "", "text": text}, quote)
                ):
                    hits.append(dict(slide=n, where=field))
        report.append(dict(id=row["id"], quote=quote, where=where, pages=allowed, matches=hits))
        if not hits:
            issues.append(
                f"Required original wording absent or uncited: {row['id']} {quote[:72]!r} ({where}, pages {allowed or 'any'})."
            )
    return report
