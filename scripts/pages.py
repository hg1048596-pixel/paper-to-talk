"""Bind page plans to actual layout parts, with native placeholders and local edits."""

from __future__ import annotations

from copy import deepcopy

from bindings import audit_matrix, include_cell_refs
from evidence import listed
from layout_guard import protect, running_fields, stamp, visible_fixed
from layout_review import speech_without_markers
from package import (
    NS,
    add,
    blank_tree,
    digest,
    new,
    notes_body,
    patch_slide,
    readxml,
    text_of,
)
from visuals import shape


def resolve_layout(options, requested, slots):
    if requested is not None:
        choices = [
            l
            for l in options
            if str(requested)
            in (
                l["name"],
                l["part"],
                l["part"].split("/")[-1],
                l["part"].split("Layout")[-1].split(".")[0],
            )
        ]
        if len(choices) != 1:
            raise ValueError("Select one layout by exact part. Unknown/ambiguous " + str(requested))
        return choices[0]

    def score(l):
        kinds = [s["type"] for s in l["slots"]]
        body = sum(k in ["obj", "body", "pic", "subTitle", "chart", "tbl"] for k in kinds)
        return (
            not any(k in ["title", "ctrTitle"] for k in kinds),
            body < slots,
            abs(body - slots),
            "vert" in l.get("type", "").lower(),
            l.get("type") != "obj",
        )

    return min(options, key=score)


def bind_layout(deck, layout):
    ph = {}
    for s in readxml(deck.data[layout["part"]]).findall("p:cSld/p:spTree/p:sp", NS):
        el = s.find("p:nvSpPr/p:nvPr/p:ph", NS)
        if el is not None:
            ph[int(el.get("idx", 0))] = el
    return ph


def overlap(a, b):
    x, y, w, h = a
    u, v, r, s = b
    return max(0, min(x + w, u + r) - max(x, u)) * max(0, min(y + h, v + s) - max(y, v))


def bounds(box, wh):
    x, y, w, h = box
    return min(w, h) > 0 and x >= -1 and y >= -1 and x + w <= wh[0] + 1 and y + h <= wh[1] + 1


def blocks_for(slide):
    if "blocks" in slide and "body" in slide:
        raise ValueError("Choose body or blocks")
    return (
        list(slide.get("blocks", []))
        if "blocks" in slide
        else [dict(text=slide["body"])]
        if "body" in slide
        else []
    )


def fresh(deck, n, page, layout, style, ev, meta, warnings, issues):
    tree_root = new("p:sld")
    tree = blank_tree(tree_root)
    add(add(tree_root, "p:clrMapOvr"), "a:masterClrMapping")
    links = new("rel:Relationships")
    w, h = deck.wh
    ph = bind_layout(deck, layout)
    slots = layout["slots"]
    slot_pts = {}
    for sp in readxml(deck.data[layout["part"]]).findall("p:cSld/p:spTree/p:sp", NS):
        tag = sp.find("p:nvSpPr/p:nvPr/p:ph", NS)
        props = sp.find("p:txBody/a:lstStyle/a:lvl1pPr/a:defRPr", NS)
        if tag is not None and props is not None and props.get("sz", "").isdigit():
            slot_pts[int(tag.get("idx", "0"))] = int(props.get("sz")) / 100
    slots_by_id = {s["idx"]: s for s in slots}
    primary = next((s for s in slots if s["type"] in ("title", "ctrTitle")), None)
    available = [
        s for s in slots if s["type"] not in ("title", "ctrTitle", "dt", "ftr", "sldNum", "hdr")
    ]
    taken = set()
    blocks = blocks_for(page)
    title = {
        "name": "Title",
        "text": page["title"],
        "bold": style.get("title_bold", bool(style.get("title_pt"))),
        "pt": style.get("title_pt"),
        **page.get("title_style", {}),
    }
    if not title["text"]:
        raise ValueError("Use a real title")
    base = dict(font=style.get("font"), pt=style.get("body_pt"), gap=style.get("gap", 10))
    ctx = (deck, "ppt/slides/slide%d.xml" % n, links, ev.image, warnings)
    details = []
    sid = 1

    def insert(block, slot, box):
        nonlocal sid
        sid += 1
        if not box or not bounds(box, deck.wh):
            raise ValueError(f"Slide {n} invalid box {box!r}. Use [x,y,w,h] in pt within {w, h}")
        if slot is not None:
            if slot in taken or slot not in ph:
                raise ValueError(f"Slide {n} duplicate or missing slot {slot}. Check inventory")
            taken.add(slot)
        start = len(warnings)
        if "table" in block:
            block = {**block, "_colors": meta.get("colors", {})}
        obj = shape(tree, sid, deepcopy(ph.get(slot)), block, box, ctx)
        warnings[start:] = [f"p{n} {obj['name']}: {w}" for w in warnings[start:]]
        obj["text"] = text_of(tree[-1])
        if slot is not None and "text" in block:
            typ = slots_by_id[slot]["type"]
            key = "titleStyle" if typ in ("title", "ctrTitle") else "bodyStyle"
            expected = meta.get("level1_pt", {}).get(key)
            obj["inherited_pt"] = slot_pts.get(slot, expected)
            obj["expected_pt"] = block.get("pt") or obj["inherited_pt"]
        refs = listed(block.get("refs", page.get("refs")))
        if "image" in block:
            refs = refs + [block["image"]]
        if "rows" in obj:
            refs = include_cell_refs(block, refs)
            audit_matrix(block, obj, refs, ev, n, issues, warnings)
        obj["sources"] = ev.cite(refs, n)
        if "chart" in block:
            obj["text"] = "\n".join("\t".join(row) for row in obj["rows"])
        obj["numbers"] = ev.check(
            obj["text"] + "\n" + block.get("claim", "") + "\n" + block.get("alt", ""),
            refs,
            page.get("derived"),
        )
        if "claim" in block:
            obj["claim"] = block["claim"]
        details.append(obj)

    fixed = list(visible_fixed(layout, meta, deck.wh))
    fields = running_fields(page.get("footer"), n, slots, fixed, issues)
    for j, raw in enumerate([title] + blocks):
        if not isinstance(raw, dict) or sum(k in raw for k in ["text", "chart", "image", "table"]) != 1:
            raise ValueError(f"Each block needs one of text, chart, table, image. Page {n} block {j}")
        is_text = "text" in raw
        b = {**base, **raw} if is_text else {"font": style.get("font"), **raw}
        if "slot" in b:
            slot = b["slot"]
            slot = int(slot) if slot is not None else None
            if slot is not None and slot not in slots_by_id:
                raise ValueError(f"p{n}: no slot {slot} in {layout['name']}")
            s = slots_by_id.get(slot)
        else:
            s = primary if not j else next((s for s in available if s["idx"] not in taken), None)
            slot = s["idx"] if s else None
        if slot is None and is_text and b.get("pt") is None:
            b["pt"] = 30 if not j else 21
        box = b.get("box") or (s and s.get("box_pt"))
        if not box:
            if not j:
                box = [0.05 * w, 0.045 * h, 0.90 * w, 0.14 * h]
            elif not available:
                bw = 0.90 * w / len(blocks)
                box = [0.05 * w + (j - 1) * bw, 0.23 * h, bw - 0.02 * w, 0.62 * h]
            else:
                raise ValueError(
                    f"p{n}: no usable slot for block {j}. Combine paragraphs, select another layout, or provide a free box."
                )
            warnings.append(f"p{n}: no slot geometry for {j}. Inspect fallback box against template.")
        if not b.get("box") and style.get("inset_fixed", True):
            box = protect(box, fixed + fields, n, b.get("name", f"block {j}"), warnings)
        if "caption" in b:
            cap = b["caption"]
            cappt = b.get("caption_pt", style.get("caption_pt", 14))
            caph = b.get("caption_h", cappt * 2.7)
            box = list(box)
            box[3] -= caph
            insert(b, slot, box)
            capbox = [box[0], box[1] + box[3] + 2, box[2], caph - 2]
            insert(
                dict(
                    text=cap,
                    name="Caption " + str(j),
                    pt=cappt,
                    font=b.get("font"),
                    refs=b.get("refs", page.get("refs")),
                    anchor="t",
                ),
                None,
                capbox,
            )
        else:
            insert(b, slot, box)
        if not is_text and not b.get("caption"):
            warnings.append(f"p{n}: check figure/table label, units and source on slide")
    for extra in page.get("extras", []):
        insert(
            {"pt": style.get("caption_pt", 14), "font": style.get("font"), **extra},
            extra.get("slot"),
            extra["box"],
        )
    for field in fields:
        idx = field["idx"]
        if idx in taken or idx not in ph or not bounds(field["box_pt"], deck.wh):
            issues.append(f"p{n}: cannot activate footer slot {idx}. Check slot, geometry and extras.")
            continue
        if field["type"] == "sldNum":
            field["value"] = str(n + int(deck.pres.get("firstSlideNum", "1")) - 1)
        taken.add(idx)
        sid += 1
        details.append(stamp(tree, sid, field, ph, n))
    for i, obj in enumerate(details):
        for other in details[:i] + fixed:
            first, second = obj["box_pt"], other["box_pt"]
            if overlap(first, second) > 20 and all(
                min(first[j] + first[j + 2], second[j] + second[j + 2]) - max(first[j], second[j]) > 0.5
                for j in (0, 1)
            ):
                if obj["kind"] == other["kind"] == "footer":
                    warnings.append(f"p{n}: template footer slots overlap. Check the rendered text.")
                else:
                    issues.append(f"p{n}: boxes overlap: {obj['name']} / {other['name']}")
        if obj["kind"] not in ("image", "footer") and not obj["sources"]:
            issues.append(f"p{n}: no sources for {obj['name']}")
    if page.get("transition"):
        if page["transition"] != "fade":
            raise ValueError("For new pages use fade or omit transition")
        add(add(tree_root, "p:transition", spd="fast"), "p:fade")
    return tree_root, links, details


def build_pages(deck, template, source, plan, ev, issues, warnings, source_meta=None):
    slides = plan["slides"]
    deck.reset(note_source=source if any(p.get("keep") or "patch" in p for p in slides) else None)
    remap = {}
    for n, p in enumerate(slides, 1):
        for j in listed(p.get("from")):
            if not source or not isinstance(j, int) or not 1 <= j <= len(source.slides):
                raise ValueError("Invalid original slide " + str(j))
            remap.setdefault(source.slides[j - 1], "ppt/slides/slide%d.xml" % n)
    master = {m["part"]: m for m in template["masters"]}
    result = []
    for n, p in enumerate(slides, 1):
        origins = listed(p.get("from"))
        original_notes = [notes_body(source, source.slides[j - 1]) for j in origins]
        style = {**plan.get("style", {}), **p.get("style", {})}
        refs = listed(p.get("refs"))
        action = (
            "patch" if "patch" in p else "keep" if p.get("keep") else "reflow" if origins else "new"
        )
        changes = []
        raw = None
        if action in ("patch", "keep"):
            if p.get("transition"):
                issues.append(f"p{n}: kept the source transition for a local edit. Check the original.")
            if len(origins) != 1 or blocks_for(p) or p.get("extras"):
                raise ValueError(f"p{n}: patch/keep needs exactly one from and no new blocks")
            old = source.slides[origins[0] - 1]
            old_layout = source.linked(old, "slideLayout")
            if deck.wh != source.wh:
                raise ValueError(
                    f"p{n}: canvas changed. Reflow into target slots instead of copying at original coordinates."
                )
            layout = resolve_layout(template["layouts"], p.get("layout", old_layout), 0)
            if source.data[old_layout] != deck.data[layout["part"]]:
                warnings.append(f"p{n}: different source layout. Check inherited geometry or reflow.")
            root, changes = patch_slide(source, origins[0], p.get("patch", {}))
            links = deck.import_dependencies(source, old, n, remap)
            if action == "keep":
                raw = source.data[old]
            if p.get("title", "") and p["title"] not in text_of(root):
                issues.append(
                    f"p{n}: edit title not present in native slide. Use patch for actual changes."
                )
            objects = []
            for s in root.find("./p:cSld/p:spTree", NS).iter():
                if s.tag.split("}")[-1] not in ("sp", "pic", "graphicFrame", "cxnSp", "contentPart"):
                    continue
                node = s.find("./*/p:cNvPr", NS)
                if node is None:
                    continue
                sid = int(node.get("id"))
                data = source_meta["slides"][origins[0] - 1]["shapes"]
                linked = [
                    ev.by_id[k]
                    for sh in data
                    if sh["id"] == sid
                    for k in sh.get("evidence", [])
                    if ev.by_id[k].get("kind") in ("chart-cache", "image")
                ]
                provenance = [row["id"] for row in linked]
                visible = "\n".join(
                    [text_of(s)] + [row["text"] for row in linked if row["kind"] == "chart-cache"]
                )
                # Native slide/date fields are layout metadata. Keep adjacent text
                # and every value in the actual speaker script subject to review.
                checked_shape = deepcopy(s) if s.find(".//a:fld", NS) is not None else s
                for fld in checked_shape.findall(".//a:fld", NS):
                    field_type = fld.get("type", "").lower()
                    if field_type == "slidenum" or field_type.startswith("datetime"):
                        for cached in fld.findall("a:t", NS):
                            cached.text = ""
                scientific_text = "\n".join(
                    [text_of(checked_shape)]
                    + [row["text"] for row in linked if row["kind"] == "chart-cache"]
                )
                objects.append(
                    dict(
                        id=sid,
                        name=node.get("name"),
                        text=visible,
                        kind=s.tag.split("}")[-1],
                        sources=ev.cite(refs + provenance, n),
                        numbers=ev.check(scientific_text, refs, p.get("derived")),
                        embedded_sha256=[
                            digest((ev.work / row["asset"]).read_bytes())
                            for row in linked
                            if row.get("asset")
                        ],
                    )
                )
        else:
            layout = resolve_layout(template["layouts"], p.get("layout"), len(blocks_for(p)))
            new_page = {"footer": plan.get("footer"), **p}
            root, links, objects = fresh(
                deck, n, new_page, layout, style, ev, master.get(layout["master"], {}), warnings, issues
            )
        sources = ev.cite(refs, n)
        for obj in objects:
            for c in obj["sources"]:
                if c not in sources:
                    sources.append(c)
        if not sources:
            issues.append(f"p{n}: missing evidence")
        editing = action in ("keep", "patch")
        previous = original_notes[0] if editing else ""
        script = p.get("notes", previous).replace("\r\n", "\n").replace("\r", "\n").strip()
        if not script or not p.get("role") or not p.get("title"):
            issues.append(f"p{n}: missing title, role or speaking notes")
        if origins and not p.get("reason"):
            issues.append(f"p{n}: missing change rationale")
        seconds = p.get("seconds", 0)
        if not isinstance(seconds, (int, float)) or seconds < 0:
            raise ValueError("Invalid seconds on slide " + str(n))
        if not seconds:
            warnings.append(f"p{n}: zero or missing speaking time")
        markers = list(dict.fromkeys(c["path"] + " " + c["locator"] for c in sources))
        if len(markers) > 3 or sum(map(len, markers)) > 180:
            markers = [m if len(m) <= 68 else m[:65] + "..." for m in markers[:2]] + [
                "content_map.json / p" + str(n)
            ]
        unchanged = editing and previous == script
        annotate = p.get("annotate_notes", plan.get("annotate_notes", not unchanged))
        preserve = bool(unchanged and not annotate and source.linked(old, "notesSlide"))
        notes = script
        if annotate and script:
            notes += "\n\n" + str(seconds) + " s  |  " + " · ".join(markers)
            if p.get("uncertainty"):
                notes += "\n" + " ".join(listed(p["uncertainty"]))
        deck.save_slide(
            n, root, links, layout["part"], notes, raw, (source, old, remap) if preserve else None
        )
        part = f"ppt/slides/slide{n}.xml"
        actual_notes = notes_body(deck, part)
        if actual_notes != notes.strip():
            issues.append(f"p{n}: notes differ from the expected speaker text")
        if editing and previous == script:
            script = speech_without_markers(script, seconds, markers, warnings, n)
        combined = ev.check(
            script + "\n" + p.get("claim", "") + "\n" + " ".join(listed(p.get("uncertainty"))),
            refs,
            p.get("derived"),
        )
        for obj in objects:
            for token, match in obj["numbers"].items():
                if not match["candidates"] and not match["derivation"]:
                    warnings.append(f"p{n} {obj['name']}: check unbound number {token}")
        result.append(
            dict(
                slide=n,
                role=p.get("role"),
                title=p.get("title", ""),
                claim=p.get("claim", p.get("title")),
                seconds=seconds,
                notes=script,
                original_notes=original_notes,
                actual_notes=actual_notes,
                fade=root.find("./p:transition/p:fade", NS) is not None,
                notes_preserved=preserve,
                notes_sha256=digest(deck.data[deck.linked(part, "notesSlide")]),
                layout=layout["part"],
                layout_name=layout["name"],
                master=layout["master"],
                sources=sources,
                objects=objects,
                notes_and_claim_numbers=combined,
                uncertainty=listed(p.get("uncertainty")),
                original_slides=origins,
                action=action,
                reason=p.get("reason"),
                edits=changes,
                rendered_text=text_of(root),
                part_sha256=digest(deck.data[part]),
            )
        )
    warnings.extend(deck.warnings)
    return result
