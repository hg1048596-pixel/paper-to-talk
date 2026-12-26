"""Protect template furniture and activate only explicitly requested running fields."""

import uuid
from copy import deepcopy

from package import add, transform


def visible_fixed(layout, master, size):
    items = list(layout.get("fixed", []))
    if str(layout.get("show_master", "1")).lower() not in ("0", "false", "off"):
        items.extend(master.get("fixed", []))
    for item in items:
        box = item.get("box_pt")
        if not box or min(box[2:]) <= 0:
            continue
        # Ignore decorative backgrounds and empty bands. Do guard small logos and text.
        picture = item.get("kind") == "pic" and box[2] * box[3] <= 0.18 * size[0] * size[1]
        if picture or str(item.get("text", "")).strip():
            yield item


def running_fields(cfg, page_no, slots, fixed, issues):
    if not cfg:
        return []
    if cfg is True:
        cfg = {"number": True}
    if isinstance(cfg, str):
        cfg = {"text": cfg}
    if not isinstance(cfg, dict):
        raise ValueError("footer expects {text, number, date} or false")
    fields = []
    for typ, key in (("dt", "date"), ("ftr", "text"), ("sldNum", "number")):
        if not cfg.get(key):
            continue
        value = str(page_no if key == "number" else cfg[key])
        if key != "number" and any(v.get("text", "").strip() == value.strip() for v in fixed):
            continue  # already supplied by the active master or layout
        opts = [s for s in slots if s["type"] == typ and s.get("box_pt")]
        if len(opts) != 1:
            issues.append(
                f"p{page_no}: requested {key} needs one {typ} placeholder with geometry. "
                "Choose another layout or use an approved explicit box."
            )
            continue
        fields.append(dict(**opts[0], value=value))
    return fields


def stamp(tree, sid, item, ph, page):
    typ, idx, box, text = item["type"], item["idx"], item["box_pt"], item["value"]
    node = add(tree, "p:sp")
    nv = add(node, "p:nvSpPr")
    add(nv, "p:cNvPr", id=sid, name=item["name"])
    add(nv, "p:cNvSpPr")
    add(nv, "p:nvPr").append(deepcopy(ph[idx]))
    transform(add(node, "p:spPr"), box)
    tx = add(node, "p:txBody")
    add(tx, "a:bodyPr")
    add(tx, "a:lstStyle")
    para = add(tx, "a:p")
    if typ == "sldNum":
        ident = str(uuid.uuid5(uuid.NAMESPACE_OID, f"number/{page}/{idx}")).upper()
        run = add(para, "a:fld", id="{" + ident + "}", type="slidenum")
    else:
        run = add(para, "a:r")
    add(run, "a:t").text = text
    return dict(
        id=sid,
        name=item["name"],
        kind="footer",
        slot=dict(ph[idx].attrib),
        field=typ,
        box_pt=box,
        text=text,
        numbers={},
        sources=[],
    )


def protect(box, reserved, n, name, warnings):
    """Only shorten auto-placed boxes near an edge, never move an explicit plan box."""
    before = list(box)
    x, y, w, h = before
    for item in reserved:
        left, top, width, height = item["box_pt"]
        right, bottom = left + width, top + height
        if min(x + w, right) - max(x, left) < 0.5 or min(y + h, bottom) - max(y, top) < 0.5:
            continue
        choices = [
            [x, y, w, top - y - 4],
            [x, bottom + 4, w, y + h - bottom - 4],
            [x, y, left - x - 4, h],
            [right + 4, y, x + w - right - 4, h],
        ]
        viable = [c for c in choices if c[2] >= before[2] * 0.75 and c[3] >= before[3] * 0.75]
        if viable:
            x, y, w, h = max(viable, key=lambda c: c[2] * c[3])
    result = [x, y, w, h]
    if before != result:
        warnings.append(
            f"p{n} {name}: inset content within its placeholder to clear fixed template "
            "elements. Verify the preview. Set style.inset_fixed=false for exact geometry."
        )
    return result
