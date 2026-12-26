"""Editable DrawingML content. All coordinates in points, all textual numbers retained."""

from __future__ import annotations

import math
import re
import struct
import unicodedata
from decimal import Decimal
from html import escape
from io import BytesIO

from package import BASE, NS, D, R, add, digest, new, q, rid, transform, xml, zipbytes


def matrix(rows):
    if not rows or not all(isinstance(r, list) and len(r) == len(rows[0]) and r for r in rows):
        raise ValueError("Use a rectangular table including headers")
    return [[str(v) if v is not None else "" for v in row] for row in rows]


def workbook(rows):
    # One sheet, inline strings for labels (never execute formulas).
    cols = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    if len(rows[0]) > len(cols):
        raise ValueError("Too many chart series")
    data = []
    for i, row in enumerate(rows, 1):
        cells = []
        for j, v in enumerate(row):
            ref = cols[j] + str(i)
            if j == 0 or i == 1:
                cells.append(
                    '<c r="%s" t="inlineStr"><is><t xml:space="preserve">%s</t></is></c>'
                    % (ref, escape(v))
                )
            else:
                cells.append('<c r="%s"><v>%s</v></c>' % (ref, v))
        data.append('<row r="%d">%s</row>' % (i, "".join(cells)))
    pk = D + "package/2006/relationships"
    ss = D + "spreadsheetml/2006/main"
    return zipbytes(
        {
            "[Content_Types].xml": f'<Types xmlns="{D}package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Override PartName="/xl/workbook.xml" ContentType="{BASE}spreadsheetml.sheet.main+xml"/><Override PartName="/xl/worksheets/sheet1.xml" ContentType="{BASE}spreadsheetml.worksheet+xml"/></Types>',
            "_rels/.rels": f'<Relationships xmlns="{pk}"><Relationship Id="rId1" Type="{R}/officeDocument" Target="xl/workbook.xml"/></Relationships>',
            "xl/workbook.xml": f'<workbook xmlns="{ss}" xmlns:r="{R}"><sheets><sheet name="Data" sheetId="1" r:id="rId1"/></sheets></workbook>',
            "xl/_rels/workbook.xml.rels": f'<Relationships xmlns="{pk}"><Relationship Id="rId1" Type="{R}/worksheet" Target="worksheets/sheet1.xml"/></Relationships>',
            "xl/worksheets/sheet1.xml": f'<worksheet xmlns="{ss}"><sheetData>{"".join(data)}</sheetData></worksheet>',
        }
    )


def ref(node, formula, values, num=False, fmt="General"):
    kind = "num" if num else "str"
    ptr = add(node, "c:" + kind + "Ref")
    add(ptr, "c:f").text = "Data!" + formula
    cache = add(ptr, "c:" + kind + "Cache")
    if num:
        add(cache, "c:formatCode").text = fmt
    add(cache, "c:ptCount", val=len(values))
    for i, v in enumerate(values):
        add(add(cache, "c:pt", idx=i), "c:v").text = v


def native_chart(deck, slide, links, data, uid, b):
    rows = matrix(b["chart"])
    if len(rows) < 2 or len(rows[0]) < 2 or b.get("kind", "bar") not in ("bar", "line"):
        raise ValueError("chart = header plus data rows with categories, kind bar or line")
    for row in rows[1:]:
        for num in row[1:]:
            if (
                not re.fullmatch(r"-?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?", num)
                or not Decimal(num).is_finite()
            ):
                raise ValueError(
                    "Only explicit decimal chart data. Missing values, ranges and units belong in a table: "
                    + num
                )
    xlsx = "ppt/embeddings/data%s.xlsx" % uid
    part = "ppt/charts/bound%s.xml" % uid
    deck.put(xlsx, workbook(rows), BASE + "spreadsheetml.sheet")
    cr = new("rel:Relationships")
    id1 = rid(cr, "package", part, xlsx)
    deck.data["ppt/charts/_rels/bound%s.xml.rels" % uid] = xml(cr)
    root = new("c:chartSpace")
    ch = add(root, "c:chart")
    add(ch, "c:autoTitleDeleted", val=1)
    area = add(ch, "c:plotArea")
    add(area, "c:layout")
    bar = b.get("kind", "bar") == "bar"
    chart = add(area, "c:barChart" if bar else "c:lineChart")
    if bar:
        add(chart, "c:barDir", val="col")
    add(chart, "c:grouping", val="clustered" if bar else "standard")
    add(chart, "c:varyColors", val=0)
    for j in range(1, len(rows[0])):
        letter = chr(65 + j)
        series = add(chart, "c:ser")
        add(series, "c:idx", val=j - 1)
        add(series, "c:order", val=j - 1)
        ref(add(series, "c:tx"), f"${letter}$1", [rows[0][j]])
        if bar:
            # Explicit false avoids sign inversion on some Impress imports.
            add(series, "c:invertIfNegative", val=0)
        else:
            add(add(series, "c:marker"), "c:symbol", val="circle")
        ref(add(series, "c:cat"), "$A$2:$A" + "$" + str(len(rows)), [r[0] for r in rows[1:]])
        vals = [r[j] for r in rows[1:]]
        dec = max(max(0, -Decimal(v).as_tuple().exponent) for v in vals)
        fmt = "0." + "0" * dec if 0 < dec <= 8 else "General"
        ref(add(series, "c:val"), f"${letter}$2:${letter}$" + str(len(rows)), vals, True, fmt)
        if not bar:
            add(series, "c:smooth", val=0)
    labels = b.get("labels", bar or len(rows[0]) == 2)
    if labels:
        label = add(chart, "c:dLbls")
        for k in ("showLegendKey", "showVal", "showCatName", "showSerName"):
            add(label, "c:" + k, val=int(k == "showVal"))
    for k in (101, 102):
        add(chart, "c:axId", val=k)
    for k, kind, where, other in [(101, "catAx", "b", 102), (102, "valAx", "l", 101)]:
        axis = add(area, "c:" + kind)
        add(axis, "c:axId", val=k)
        scale = add(axis, "c:scaling")
        add(scale, "c:orientation", val="minMax")
        vals = [Decimal(x) for row in rows[1:] for x in row[1:]]
        if k == 102 and bar:
            if min(vals) >= 0:
                add(scale, "c:min", val=0)
            elif max(vals) <= 0:
                add(scale, "c:max", val=0)
        add(axis, "c:delete", val=0)
        add(axis, "c:axPos", val=where)
        if k == 102:
            add(axis, "c:majorGridlines")
        add(axis, "c:tickLblPos", val="low" if k == 101 else "nextTo")
        add(axis, "c:crossAx", val=other)
        add(axis, "c:crosses", val="autoZero")
    lg = add(ch, "c:legend")
    add(lg, "c:legendPos", val="b")
    add(lg, "c:overlay", val=0)
    add(ch, "c:plotVisOnly", val=1)
    tx = add(root, "c:txPr")
    add(tx, "a:bodyPr")
    add(tx, "a:lstStyle")
    p = add(tx, "a:p")
    fontstyle(add(add(p, "a:pPr"), "a:defRPr"), b.get("pt", 14), b.get("font"))
    add(p, "a:endParaRPr")
    add(add(root, "c:externalData", **{q("r:id"): id1}), "c:autoUpdate", val=0)
    deck.put(part, xml(root), BASE + "drawingml.chart+xml")
    add(data, "c:chart", **{q("r:id"): rid(links, "chart", slide, part)})
    return dict(
        chart=part,
        workbook=xlsx,
        rows=rows,
        labels=labels,
        pt=b.get("pt", 14),
        sha256=digest(deck.data[xlsx]),
    )


def width(s):
    def glyph(c):
        if unicodedata.combining(c):
            return 0
        if unicodedata.east_asian_width(c) in "FW":
            return 1.0
        if c.isspace() or c in ".,:!|iIl'":
            return 0.30
        if c in "WMwm@":
            return 0.84
        return 0.64 if c.isupper() else 0.54

    return sum(map(glyph, s))


def text_budget(tx, box):
    """A planning estimate in points, not a substitute for inspecting rendered text."""
    height = lines = 0
    sizes = []
    for paragraph in tx.findall("a:p", NS):
        rp = paragraph.find("a:r/a:rPr", NS)
        if rp is None or not rp.get("sz"):
            return None  # inherited size, defer to the PDF
        pt = int(rp.get("sz")) / 100
        sizes.append(pt)
        before = paragraph.find("a:pPr/a:spcBef/a:spcPts", NS)
        if before is not None:
            height += int(before.get("val", "0")) / 100
        words = "".join(t.text or "" for t in paragraph.iter(q("a:t")))
        length = width(words) * pt * (1.03 if rp.get("b") == "1" else 1)
        rows = max(1, math.ceil(length / box[2]))
        height += pt * 1.22 * rows
        lines += rows
    return dict(
        estimated_lines=lines,
        estimated_height_pt=round(height, 1),
        available_height_pt=round(box[3], 1),
        sizes_pt=sorted(set(sizes)),
    )


def fontstyle(rp, pt, font=None, bold=False, color=None):
    if pt:
        rp.set("sz", str(round(pt * 100)))
    if bold:
        rp.set("b", "1")
    if color:
        key = "a:srgbClr" if re.fullmatch("[a-fA-F0-9]{6}", color) else "a:schemeClr"
        add(add(rp, "a:solidFill"), key, val=color)
    if font:
        for typ in ("latin", "ea", "cs"):
            add(rp, "a:" + typ, typeface=font)


def paragraphs(tx, text, options, pt):
    if not isinstance(text, list):
        text = [text]
    for j, item in enumerate(text):
        opts = {**options, **(item if isinstance(item, dict) else {})}
        value = item["text"] if isinstance(item, dict) else str(item)
        for row in value.split("\n"):
            p = add(tx, "a:p")
            pp = add(p, "a:pPr", marL=0, indent=0, algn=opts.get("align", "l"))
            if j and opts.get("gap", 0):
                add(add(pp, "a:spcBef"), "a:spcPts", val=round(opts["gap"] * 100))
            add(pp, "a:buNone")
            r = add(p, "a:r")
            rp = add(r, "a:rPr")
            fontstyle(rp, opts.get("pt", pt), opts.get("font"), opts.get("bold"), opts.get("color"))
            add(r, "a:t").text = row


def contrast_ratio(first, second):
    """Relative luminance ratio for ordinary opaque sRGB colours."""

    def luminance(rgb):
        values = [v / 255 for v in rgb]
        linear = [v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4 for v in values]
        return sum(a * b for a, b in zip(linear, (0.2126, 0.7152, 0.0722)))

    a, b = sorted((luminance(first), luminance(second)))
    return (b + 0.05) / (a + 0.05)


def table_ink(b, warnings):
    colors = b.get("_colors") or {}
    user = b.get("header_color")
    default = user or "lt1"
    try:
        bg = bytes.fromhex(colors["accent1"])
        options = {
            name: contrast_ratio(bg, bytes.fromhex(colors.get(name, name)))
            for name in dict.fromkeys([default, "lt1", "dk1", "lt2", "dk2"])
            if name in colors or re.fullmatch(r"[0-9a-fA-F]{6}", name)
        }
        if options[default] < 3:
            choice = default if user else max(options, key=options.get)
            change = f"use theme {choice}" if choice != default else "review the locked colours"
            warnings.append(
                f"Header contrast {options[default]:.2f} with {default} on accent1. {change}."
            )
            return choice
    except (ValueError, KeyError, TypeError):
        warnings.append("Inspect header contrast in the PDF. Theme RGB values unavailable.")
    return default


def table(data, box, b, warnings):
    rows = matrix(b["table"])
    weights = b.get("widths", [max(4, max(width(row[j]) for row in rows)) for j in range(len(rows[0]))])
    if len(weights) != len(rows[0]) or min(weights) <= 0:
        raise ValueError("Check column widths")
    widths = [box[2] * v / sum(weights) for v in weights]
    height = box[3] / len(rows)
    tbl = add(data, "a:tbl")
    add(tbl, "a:tblPr", firstRow=1, bandRow=0)
    grid = add(tbl, "a:tblGrid")
    for w in widths:
        add(grid, "a:gridCol", w=round(w * 12700))
    pt = b.get("pt", min(20, max(14, int(min((w - 12) / wt for w, wt in zip(widths, weights))))))
    tight = []
    header_ink = table_ink(b, warnings)
    for i, row in enumerate(rows):
        tr = add(tbl, "a:tr", h=round(height * 12700))
        for j, val in enumerate(row):
            cell = add(tr, "a:tc")
            tx = add(cell, "a:txBody")
            add(tx, "a:bodyPr")
            add(tx, "a:lstStyle")
            color = header_ink if i == 0 else "dk1"
            paragraphs(
                tx,
                val,
                dict(align="l" if j == 0 else "ctr", font=b.get("font"), color=color, bold=i == 0),
                pt,
            )
            lines = sum(
                max(1, math.ceil(width(s) * pt / max(1, widths[j] - 10))) for s in val.split("\n")
            )
            if lines * pt * 1.22 + 4 > height + 1:
                tight.append([i + 1, j + 1])
            prop = add(cell, "a:tcPr", marL=63500, marR=63500, marT=25400, marB=25400, anchor="ctr")
            fill = add(prop, "a:solidFill")
            shade = add(fill, "a:schemeClr", val="accent1" if not i or i % 2 else "lt1")
            if i % 2:
                add(shade, "a:lumMod", val=10000)
                add(shade, "a:lumOff", val=90000)
    if tight:
        warnings.append(
            f"Check {len(tight)} tight table cells (row, col): {tight[:5]}. "
            "Adjust widths, simplify labels or split at a meaningful row."
        )
    return dict(
        rows=rows,
        pt=pt,
        header_ink=header_ink,
        tight_cells=tight,
        column_widths_pt=[round(w, 1) for w in widths],
    )


def image_info(raw):
    if raw.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png", struct.unpack(">II", raw[16:24])
    if raw[:2] == b"\xff\xd8":
        f = BytesIO(raw[2:])
        while f.read(1) == b"\xff":
            marker = f.read(1)
            while marker == b"\xff":
                marker = f.read(1)
            n = int.from_bytes(f.read(2), "big")
            if n < 2:
                break
            if int.from_bytes(marker, "big") in (
                192,
                193,
                194,
                195,
                197,
                198,
                199,
                201,
                202,
                203,
                205,
                206,
                207,
            ):
                h, w = struct.unpack(">HH", f.read(5)[1:])
                return "jpeg", (w, h)
            f.seek(n - 2, 1)
    raise ValueError("Use an actual PNG or JPEG. Record conversions in the evidence map.")


def shape(tree, sid, slot, b, box, ctx):
    deck, slide, links, assets, warnings = ctx
    name = b.get("name", "Content " + str(sid))
    uid = slide.rsplit("/", 1)[-1].split(".")[0] + "_" + str(sid)
    kind = next(k for k in ["image", "table", "chart", "text"] if k in b)
    tag, nv, pr = {"text": ("sp", "nvSpPr", "cNvSpPr"), "image": ("pic", "nvPicPr", "cNvPicPr")}.get(
        kind, ("graphicFrame", "nvGraphicFramePr", "cNvGraphicFramePr")
    )
    s = add(tree, "p:" + tag)
    nvnode = add(s, "p:" + nv)
    info = add(nvnode, "p:cNvPr", id=sid, name=name)
    if b.get("alt"):
        info.set("descr", b["alt"])
    props = add(nvnode, "p:" + pr)
    more = add(nvnode, "p:nvPr")
    if slot is not None:
        more.append(slot)
    detail = dict(id=sid, name=name, kind=kind, slot=slot.attrib if slot is not None else None)
    if kind == "text":
        sp = add(s, "p:spPr")
        transform(sp, box)
        tx = add(s, "p:txBody")
        bp = add(
            tx, "a:bodyPr", wrap="square", anchor=b.get("anchor", "ctr"), lIns=0, rIns=0, tIns=0, bIns=0
        )
        add(bp, "a:noAutofit")
        add(tx, "a:lstStyle")
        pt = b.get("pt")
        paragraphs(tx, b["text"], b, pt)
        if pt:
            detail["pt"] = pt
        fit = text_budget(tx, box)
        if fit:
            detail["fit_estimate"] = fit
            if fit["estimated_height_pt"] > box[3] + 2:
                warnings.append(
                    f"Approx. {fit['estimated_lines']} lines, "
                    f"{fit['estimated_height_pt']} pt in {box[3]:.1f} pt. "
                    "Shorten text or reallocate space. Check the actual PDF."
                )
    if kind == "image":
        raw = assets(b["image"])
        fmt, (w, h) = image_info(raw)
        x, y, bw, bh = box
        ratio = min(bw / w, bh / h)
        box = [x + (bw - w * ratio) / 2, y + (bh - h * ratio) / 2, w * ratio, h * ratio]
        dest = "ppt/media/figure" + digest(raw)[:20] + "." + fmt
        deck.put(dest, raw, "image/" + fmt)
        add(props, "a:picLocks", noChangeAspect=1)
        fill = add(s, "p:blipFill")
        add(fill, "a:blip", **{q("r:embed"): rid(links, "image", slide, dest)})
        add(add(fill, "a:stretch"), "a:fillRect")
        sp = add(s, "p:spPr")
        transform(sp, box)
        add(add(sp, "a:prstGeom", prst="rect"), "a:avLst")
        detail.update(image=b["image"], sha256=digest(raw), px=[w, h], crop=False)
    if kind in ["table", "chart"]:
        transform(s, box, "p:xfrm")
        data = add(add(s, "a:graphic"), "a:graphicData", uri=D + "drawingml/2006/" + kind)
        detail.update(
            table(data, box, b, warnings)
            if kind == "table"
            else native_chart(deck, slide, links, data, uid, b)
        )
    detail["box_pt"] = [round(z, 3) for z in box]
    return detail
