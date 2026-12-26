"""Build a local, source-addressable index without treating metadata as scientific evidence."""

import argparse
import csv
import hashlib
import json
import posixpath
import sys
import zipfile
from pathlib import Path
from urllib.parse import unquote
from xml.etree import ElementTree as ET

from paper_index import leads, pdf_pages, preview

IMAGES = {".png", ".jpg", ".jpeg", ".tif", ".tiff", ".svg", ".webp", ".bmp", ".gif", ".emf", ".wmf"}


def compact(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def leaves(obj, emit, locator="#"):
    """JSON Pointer, with raw decoded string values and original number spelling."""
    if isinstance(obj, (dict, list)):
        for k, v in obj.items() if isinstance(obj, dict) else enumerate(obj):
            k = str(k).replace("~", "~0").replace("/", "~1")
            leaves(v, emit, locator + "/" + k)
    else:
        emit(locator, obj if isinstance(obj, str) else compact(obj))


def tag(node):
    return node.tag.rsplit("}", 1)[-1]


def attr(node, key):
    return next(
        (v for k, v in node.attrib.items() if k.rsplit("}", 1)[-1] == key and k.startswith("{")), None
    )


def text_of(node):
    # Preserve soft breaks and cell paragraphs. Joining runs alone can turn "3\n5" into "35".
    runs = {"br": "\n", "tab": "\t", "p": "\n"}
    result = "".join((e.text or "") if tag(e) == "t" else runs.get(tag(e), "") for e in node.iter())
    return result.removeprefix("\n")


def box(shape):
    xfrm = shape.find("./{*}spPr/{*}xfrm")
    if xfrm is None:
        xfrm = shape.find("./{*}xfrm")
    if xfrm is not None:
        off, ext = xfrm.find("{*}off"), xfrm.find("{*}ext")
        if off is not None and ext is not None:
            return [
                round(int(el.get(k, "0")) / 12700, 2)
                for el, k in ((off, "x"), (off, "y"), (ext, "cx"), (ext, "cy"))
            ]
    return None


def descriptor(shape, inherited=(), from_master=False):
    nv = shape.find("./*/{*}cNvPr")
    ph = shape.find("./*/{*}nvPr/{*}ph")
    out = dict(id=int(nv.get("id")), name=nv.get("name", ""), kind=tag(shape), box_pt=box(shape))
    if ph is not None:
        idx, typ = int(ph.get("idx", "0")), ph.get("type", "obj")
        # Slide -> layout by index, layout -> master by placeholder class.
        key = {"ctrTitle": "title", "subTitle": "body", "obj": "body"}.get(typ, typ)
        base = next(
            (s for s in inherited if (s["type"] == key if from_master else s["idx"] == idx)), {}
        )
        out.update(idx=idx, type=typ if from_master else ph.get("type", base.get("type", typ)))
        if not out["box_pt"]:
            out.update(box_pt=base.get("box_pt"), inherited_box=bool(base.get("box_pt")))
    if nv.get("descr"):
        out["alt"] = nv.get("descr")
    if shape.get("rot") or shape.find(".//{*}xfrm[@rot]") is not None:
        out["rotated"] = True
    return out


class Deck:
    def __init__(self, archive, work, emit, warn):
        self.zip, self.work, self.emit, self.warn = archive, work, emit, warn
        self.names = set(archive.namelist())

    def xml(self, part):
        return ET.fromstring(self.zip.read(part))

    def rels(self, part):
        folder, name = posixpath.split(part)
        location = posixpath.join(folder, "_rels", name + ".rels")
        if location not in self.names:
            return {}
        result = {}
        for rel in self.xml(location):
            if rel.get("TargetMode") == "External":
                self.warn(f"{part} external relationship {rel.get('Id')} not opened")
                continue
            t = unquote(rel.get("Target"))
            result[rel.get("Id")] = posixpath.normpath(posixpath.join(folder, t)).lstrip("/")
        return result

    def style(self, part, masters=None):
        root = self.xml(part)
        canvas = root.find("{*}cSld")
        record = dict(part=part, name=canvas.get("name", ""), slots=[], fixed=[])
        rel = list(self.rels(part).values())
        base = []
        if masters is not None:
            record.update(
                type=root.get("type", "cust"),
                show_master=root.get("showMasterSp", "1"),
                master=next((t for t in rel if t in masters), None),
            )
            base = masters.get(record["master"], {}).get("slots", [])
        else:
            theme = next((t for t in rel if t.startswith("ppt/theme/") and t in self.names), None)
            if theme:
                xml = self.xml(theme)
                palette = xml.find(".//{*}clrScheme")
                colors = (
                    {tag(v): v[0].get("lastClr", v[0].get("val")) for v in palette if len(v)}
                    if palette is not None
                    else {}
                )
                fonts = {}
                for k in ("majorFont", "minorFont"):
                    el = xml.find(".//{*}" + k)
                    if el is not None:
                        fonts[k] = {
                            x.get("script", tag(x)): x.get("typeface")
                            for x in el
                            if x.get("script") in (None, "Hans", "Hant", "Jpan", "Hang")
                            and x.get("typeface")
                        }
                record.update(theme=theme, colors=colors, fonts=fonts)
            sizes = {}
            for k in ("titleStyle", "bodyStyle", "otherStyle"):
                el = root.find("./{*}txStyles/{*}" + k + "/{*}lvl1pPr/{*}defRPr")
                if el is not None and el.get("sz"):
                    sizes[k] = int(el.get("sz")) / 100
            record["level1_pt"] = sizes
        for shape in canvas.findall("./{*}spTree/*"):
            if shape.find("./*/{*}cNvPr") is None:
                continue
            d = descriptor(shape, base, True)
            if "idx" in d:
                record["slots"].append(d)
            else:
                record["fixed"].append(dict(d, text=text_of(shape)[:160]))
        return record

    def chart(self, part, anchor):
        ids = []
        for i, series in enumerate(self.xml(part).iterfind(".//{*}ser"), 1):
            for field in series:
                if tag(field) not in ("tx", "cat", "val", "xVal", "yVal", "bubbleSize"):
                    continue
                points = list(field.iterfind(".//{*}pt"))
                values = [pt.findtext("{*}v") for pt in points] or [
                    v.text for v in field.iterfind(".//{*}v")
                ]
                if values:
                    ids.append(
                        self.emit(
                            f"{anchor}/{part}/series {i}/{tag(field)}",
                            "\t".join(v or "" for v in values),
                            kind="chart-cache",
                            indices=[pt.get("idx") for pt in points],
                        )
                    )
        if not ids:
            self.warn(f"{part} has no parsed chart data, inspect source workbook")
        return ids

    def shapes(self, tree, rel, anchor, slots, nested=False):
        found = []
        for shape in tree:
            if shape.find("./*/{*}cNvPr") is None:
                continue
            d = descriptor(shape, slots)
            if nested:
                d["group_local"] = True
            found.append(d)
            loc = f"{anchor}/shape {d['id']}"
            if tag(shape) == "grpSp":
                found.extend(self.shapes(shape, rel, loc, slots, True))
                continue
            ids = d["evidence"] = []
            body = shape.find("./{*}txBody")
            if body is not None:
                text = "\n".join(text_of(p) for p in body.findall("{*}p"))
                if text.strip():
                    ids.append(self.emit(loc, text, kind="slide-text"))
                    d["excerpt"] = text[:120]
            for i, tr in enumerate(shape.iterfind(".//{*}tbl/{*}tr"), 1):
                cells = [text_of(c) for c in tr.findall("{*}tc")]
                ids.append(self.emit(f"{loc}/row {i}", "\t".join(cells), kind="slide-table"))
            for chart in shape.iterfind(".//{*}chart"):
                part = rel.get(attr(chart, "id"))
                if part in self.names:
                    ids.extend(self.chart(part, loc))
                else:
                    self.warn(f"{loc} missing or linked chart")
            for i, blip in enumerate(shape.iterfind(".//{*}blip"), 1):
                part = rel.get(attr(blip, "embed"))
                if part not in self.names:
                    self.warn(f"{loc} unresolvable image")
                    continue
                suffix = Path(part).suffix.lower()
                if suffix not in IMAGES:
                    self.warn(f"{loc} unsupported media format {suffix}")
                    continue
                raw = self.zip.read(part)
                asset = "assets/" + hashlib.sha256(raw).hexdigest()[:20] + suffix
                (self.work / "assets").mkdir(exist_ok=True)
                (self.work / asset).write_bytes(raw)
                ids.append(
                    self.emit(f"{loc}/image {i}/{part}", d.get("alt", ""), kind="image", asset=asset)
                )
        return found

    def read(self, rec):
        pres = self.xml("ppt/presentation.xml")
        size = pres.find("{*}sldSz")
        if size is not None:
            rec["size_pt"] = [round(int(size.get(k)) / 12700, 2) for k in ("cx", "cy")]
        rel = self.rels("ppt/presentation.xml")
        # Only active masters/layouts, in the order actually used by the package.
        masters, layouts = {}, {}
        for pointer in pres.findall("./{*}sldMasterIdLst/{*}sldMasterId"):
            master = rel.get(attr(pointer, "id"))
            if master not in self.names:
                self.warn("missing master relationship or XML")
                continue
            masters[master] = self.style(master)
            links = self.rels(master)
            for node in self.xml(master).findall("./{*}sldLayoutIdLst/{*}sldLayoutId"):
                path = links.get(attr(node, "id"))
                if path not in self.names:
                    self.warn(f"{master} missing layout relationship or XML")
                    continue
                layouts[path] = self.style(path, masters)
        rec.update(masters=list(masters.values()), layouts=list(layouts.values()), slides=[])
        for number, ptr in enumerate(pres.findall("./{*}sldIdLst/{*}sldId"), 1):
            part = rel.get(attr(ptr, "id"))
            if part not in self.names:
                self.warn(f"slide {number} missing relationship or XML")
                continue
            root = self.xml(part)
            links = self.rels(part)
            layout = next((x for x in links.values() if x in layouts), None)
            if not layout:
                self.warn(f"slide {number} layout unresolved")
            slots = layouts.get(layout, {}).get("slots", [])
            shapes = self.shapes(root.find("./{*}cSld/{*}spTree"), links, f"slide {number}", slots)
            record = dict(
                number=number,
                part=part,
                layout=layout,
                shapes=shapes,
                hidden=root.get("show") in ("0", "false"),
                notes=[],
            )
            rec["slides"].append(record)
            for n in links.values():
                if n.startswith("ppt/notesSlides/") and n in self.names:
                    for j, box_ in enumerate(self.xml(n).iterfind(".//{*}sp"), 1):
                        ph = box_.find("./{*}nvSpPr/{*}nvPr/{*}ph")
                        if ph is not None and ph.get("type") in (
                            "sldImg",
                            "sldNum",
                            "ftr",
                            "dt",
                            "hdr",
                        ):
                            continue
                        txt = "\n".join(text_of(p) for p in box_.findall("./{*}txBody/{*}p"))
                        if txt.strip():
                            record["notes"].append(
                                self.emit(f"slide {number}/notes {j}", txt, kind="notes")
                            )

    def workbook(self, rec):
        """Preserve raw values and cell references, never recalculate formulas."""
        shared = []
        if "xl/sharedStrings.xml" in self.names:
            shared = [text_of(s) for s in self.xml("xl/sharedStrings.xml")]
        links = self.rels("xl/workbook.xml")
        rec["reader"] = "raw cells, no Excel formatting or formula recalculation"
        for sheet in self.xml("xl/workbook.xml").iterfind("./{*}sheets/{*}sheet"):
            name = sheet.get("name")
            part = links.get(attr(sheet, "id"))
            if part not in self.names:
                self.warn(f"{name} missing worksheet")
                continue
            formulas = 0
            for row in self.xml(part).iterfind("./{*}sheetData/{*}row"):
                refs, values = [], []
                for cell in row.findall("{*}c"):
                    value, typ = cell.findtext("{*}v"), cell.get("t")
                    if cell.find("{*}f") is not None:
                        formulas += 1
                    if typ == "inlineStr":
                        value = text_of(cell)
                    elif typ == "s" and value:
                        value = shared[int(value)]
                    if value is not None:
                        refs.append(cell.get("r"))
                        values.append(value)
                if values:
                    self.emit(
                        f"{name}!row {row.get('r')}", "\t".join(values), kind="raw-cells", cells=refs
                    )
            if formulas:
                self.warn(
                    f"{name} contains {formulas} formulas, confirm cached values or missing cells before use"
                )


def read_file(path, work, rec, emit, warn):
    suffix = path.suffix.lower()
    if suffix in {".pptx", ".potx", ".pptm", ".ppsx"}:
        with zipfile.ZipFile(path) as archive:
            Deck(archive, work, emit, warn).read(rec)
    elif suffix in {".xlsx", ".xlsm"}:
        with zipfile.ZipFile(path) as archive:
            Deck(archive, work, emit, warn).workbook(rec)
    elif suffix in IMAGES:
        emit("image", "", kind="image")
    elif suffix == ".pdf":
        pages, engine = pdf_pages(path)
        rec.update(pages=len(pages), reader=engine)
        empty = []
        for i, page in enumerate(pages, 1):
            emit(f"p.{i}", page, kind="pdf")
            if sum(c.isalnum() for c in page) < 32 or "\ufffd" in page:
                empty.append(i)
        if empty:
            rec["visual_check_pages"] = empty
            warn(
                f"sparse or damaged text on pages {empty}. Use --page PAGE_ID and inspect visually. OCR is unverified"
            )
    elif suffix == ".docx":
        with zipfile.ZipFile(path) as archive:
            doc = Deck(archive, work, emit, warn)
            root = doc.xml("word/document.xml")
            links = doc.rels("word/document.xml")
            for i, p in enumerate(root.iterfind(".//{*}p"), 1):
                if text_of(p).strip():
                    emit(f"paragraph {i}", text_of(p))
                for j, image in enumerate(p.iterfind(".//{*}blip"), 1):
                    media = links.get(attr(image, "embed"))
                    if media not in doc.names or Path(media).suffix.lower() not in IMAGES:
                        warn(f"paragraph {i} image {j} not embedded or unsupported")
                        continue
                    raw = archive.read(media)
                    asset = (
                        "assets/" + hashlib.sha256(raw).hexdigest()[:20] + Path(media).suffix.lower()
                    )
                    (work / "assets").mkdir(exist_ok=True)
                    (work / asset).write_bytes(raw)
                    emit(f"paragraph {i}/image {j}/{media}", "", kind="image", asset=asset)
            if root.find(".//{*}oMath") is not None:
                warn("verify equations in original Word file. Paragraph text loses math layout")
    elif suffix == ".json":
        leaves(json.loads(path.read_text(encoding="utf-8-sig"), parse_float=str, parse_int=str), emit)
    elif suffix in {".csv", ".tsv"}:
        lines = path.read_text(encoding="utf-8-sig").splitlines(keepends=True)
        rows = csv.reader(lines, delimiter="\t" if suffix == ".tsv" else ",")
        start = 0
        for i, _ in enumerate(rows, 1):
            emit(f"row {i}", "".join(lines[start : rows.line_num]).rstrip("\r\n"))
            start = rows.line_num
    elif suffix in {
        ".md",
        ".markdown",
        ".txt",
        ".jsonl",
        ".ndjson",
        ".tex",
        ".rst",
        ".yaml",
        ".yml",
        ".bib",
        ".html",
        ".htm",
        ".xml",
    }:
        for i, line in enumerate(path.read_text(encoding="utf-8-sig").splitlines(), 1):
            if line.strip():
                emit(f"L{i}", line)
    else:
        warn("not indexed automatically, read this file separately")


def index(source, work):
    source, work = Path(source).resolve(), Path(work).resolve()
    if not source.is_dir() or source == work or source in work.parents:
        raise ValueError("input must be a directory, with work outside it")
    work.mkdir(parents=True, exist_ok=True)
    inv = dict(files={}, warnings=[])
    with (
        (work / "evidence.jsonl").open("w", encoding="utf-8") as output,
        (work / "reading.jsonl").open("w", encoding="utf-8") as reading,
    ):
        for path in sorted(source.rglob("*")):
            key = path.relative_to(source).as_posix()
            if path.is_symlink():
                inv["warnings"].append(f"{key}: symlink skipped")
                continue
            if not path.is_file():
                continue
            rec = inv["files"][key] = dict(bytes=path.stat().st_size, rows=0)

            def emit(locator, text, key=key, rec=rec, **extra):
                code = "E" + hashlib.sha256(compact([key, locator, text]).encode()).hexdigest()[:10]
                output.write(
                    compact(dict(id=code, path=key, locator=locator, text=text, **extra)) + "\n"
                )
                rec["rows"] += 1
                if extra.get("kind") not in {"image", "raw-cells", "chart-cache"}:
                    for cue in leads(key, locator, code, text):
                        reading.write(compact(cue) + "\n")
                        rec["leads"] = rec.get("leads", 0) + 1
                return code

            def warn(message, key=key):
                inv["warnings"].append(f"{key}: {message}")

            try:
                h = hashlib.sha256()
                with path.open("rb") as stream:
                    for block in iter(lambda: stream.read(1048576), b""):
                        h.update(block)
                rec["sha256"] = h.hexdigest()
                read_file(path, work, rec, emit, warn)
            except Exception as exc:
                warn(f"incomplete extraction ({type(exc).__name__}): {exc}")
    if not inv["files"]:
        inv["warnings"].append("empty input directory")
    (work / "inventory.json").write_text(
        json.dumps(inv, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    return inv


def search(work, query, limit, reading=False):
    query = query.casefold()
    count = 0
    name = "reading.jsonl" if reading else "evidence.jsonl"
    with (work / name).open(encoding="utf-8") as rows:
        for raw in rows:
            row = json.loads(raw)
            address = row["path"] + "::" + row["locator"]
            exact = query in (row["id"].casefold(), address.casefold())
            contents = row["quote"] + " " + " ".join(row["tags"]) if reading else row["text"]
            # A complete address is unique. Avoid p.10 etc. when looking up p.1.
            if not exact and "::" in query:
                continue
            if exact or query in address.casefold() or query in contents.casefold():
                if not reading and not exact and len(row["text"]) > 640:
                    offset = max(row["text"].casefold().find(query) - 140, 0)
                    row["text"] = row["text"][offset : offset + 640]
                    row["excerpt_only"] = True
                print(compact(row))
                count += 1
                if count == limit:
                    break
    if not count:
        print("No indexed match. Inspect source files and inventory warnings.", file=sys.stderr)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--input", type=Path, default=Path("/input"))
    p.add_argument("--work", type=Path, default=Path("/app/work"))
    mode = p.add_mutually_exclusive_group()
    mode.add_argument(
        "--search", help="Search existing index by literal substring or exact ID (full row)"
    )
    mode.add_argument(
        "--find",
        help="Search reading leads: label, caption?, question, method, result, limit, section, schematic, prior or a literal string",
    )
    mode.add_argument(
        "--page",
        help="Render indexed PDF page by ID or path.pdf::p.1, save page PNG and coordinates in work",
    )
    p.add_argument(
        "--ocr",
        help="Optional Tesseract language for --page, e.g. eng or chi_sim+eng. Unverified output is preview only",
    )
    p.add_argument("--limit", type=int, default=12)
    args = p.parse_args()
    if args.ocr is not None and args.page is None:
        p.error("--ocr requires --page")
    if args.page is not None:
        try:
            print(compact(preview(args.input, args.work, args.page, args.ocr)))
        except Exception as exc:
            p.error(str(exc))
        return
    if args.search is not None or args.find is not None:
        reading = args.find is not None
        search(args.work, args.find if reading else args.search, args.limit, reading)
        return
    inventory = index(args.input, args.work)
    for key, rec in inventory["files"].items():
        print(key, rec["rows"], "records", rec.get("leads", 0), "reading leads")
        if "layouts" in rec:
            print("  size pt", rec.get("size_pt"), "slides", len(rec["slides"]))
            for layout in rec["layouts"]:
                slots = " ".join(f"{s['idx']}={s['type']}" for s in layout["slots"])
                print(" ", layout["part"], layout["name"], slots)
    for warning in inventory["warnings"]:
        print("Warning:", warning, file=sys.stderr)


if __name__ == "__main__":
    main()
