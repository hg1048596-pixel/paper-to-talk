"""Template-first OPC writer. Preserve the exact bytes of master, theme and layout parts."""

from __future__ import annotations

import posixpath as pp
import re
import xml.etree.ElementTree as ET
import zipfile
from hashlib import sha256
from io import BytesIO

D = "http://schemas.openxmlformats.org/"
P, A, R = (
    D + "presentationml/2006/main",
    D + "drawingml/2006/main",
    D + "officeDocument/2006/relationships",
)
PK, CT = D + "package/2006/relationships", D + "package/2006/content-types"
NS = dict(
    p=P,
    a=A,
    r=R,
    c=D + "drawingml/2006/chart",
    rel=PK,
    ct=CT,
    mc="http://schemas.openxmlformats.org/markup-compatibility/2006",
)
for k, v in NS.items():
    ET.register_namespace(k, v)


def q(name):
    pre, local = name.split(":")
    return "{%s}%s" % (NS[pre], local)


def new(tag, **attrs):
    return ET.Element(q(tag), {k: str(v) for k, v in attrs.items()})


def add(parent, tag, **attrs):
    el = new(tag, **attrs)
    parent.append(el)
    return el


def readxml(raw):
    # Retain namespace prefixes used in mc:Choice and mc:Ignorable declarations.
    for _, (prefix, uri) in ET.iterparse(BytesIO(raw), events=["start-ns"]):
        if prefix and prefix not in NS and not re.fullmatch("ns[0-9]+", prefix):
            ET.register_namespace(prefix, uri)
    return ET.fromstring(raw)


def xml(root):
    # Some Impress versions require OPC package roots to use the default namespace.
    if root.tag == q("rel:Relationships"):
        ET.register_namespace("", PK)
    elif root.tag == q("ct:Types"):
        ET.register_namespace("", CT)
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def digest(b):
    return sha256(b).hexdigest()


def relpath(part):
    return pp.join(pp.dirname(part), "_rels", pp.basename(part) + ".rels")


def target(part, link):
    return pp.normpath(pp.join(pp.dirname(part), link.attrib["Target"])).lstrip("/")


def rid(rels, kind, part, dest):
    key = "rId"
    i = 1
    existing = {el.get("Id") for el in rels}
    while key + str(i) in existing:
        i += 1
    key += str(i)
    add(
        rels, "rel:Relationship", Id=key, Type=R + "/" + kind, Target=pp.relpath(dest, pp.dirname(part))
    )
    return key


MAIN = "ppt/presentation.xml"
TYPES = "[Content_Types].xml"
BASE = "application/vnd.openxmlformats-officedocument."


def zipbytes(parts):
    data = BytesIO()
    with zipfile.ZipFile(data, "w", zipfile.ZIP_DEFLATED) as z:
        for name, blob in sorted(parts.items()):
            info = zipfile.ZipInfo(name, (2000, 1, 1, 0, 0, 0))
            z.writestr(info, blob, compress_type=zipfile.ZIP_DEFLATED)
    return data.getvalue()


def notes_body(deck, slide_part):
    """Read the actual presenter text, excluding the slide image, dates and running furniture."""
    part = deck.linked(slide_part, "notesSlide")
    if not part:
        return ""
    notes = readxml(deck.data[part])
    paragraphs = []
    for shape in notes.iter(q("p:sp")):
        ph = shape.find("./p:nvSpPr/p:nvPr/p:ph", NS)
        if ph is not None and ph.get("type") in {"sldImg", "sldNum", "dt", "hdr", "ftr"}:
            continue
        for para in shape.findall("./p:txBody/a:p", NS):
            paragraphs.append(
                "".join(
                    (item.text or "")
                    if item.tag == q("a:t")
                    else "\n"
                    if item.tag == q("a:br")
                    else "\t"
                    for item in para.iter()
                    if item.tag in (q("a:t"), q("a:br"), q("a:tab"))
                )
            )
    return "\n".join(paragraphs).strip()


class Package:
    def __init__(self, path):
        with zipfile.ZipFile(path) as z:
            self.data = {n: z.read(n) for n in z.namelist() if not n.endswith("/")}
        self.types = readxml(self.data[TYPES])
        self.pres = readxml(self.data[MAIN])
        self.links = self.rels(MAIN)
        ix = {x.get("Id"): target(MAIN, x) for x in self.links}
        self.slides = [ix[x.get(q("r:id"))] for x in self.pres.findall("./p:sldIdLst/p:sldId", NS)]
        self.layouts = []
        for m in self.pres.findall("./p:sldMasterIdLst/p:sldMasterId", NS):
            master = ix[m.get(q("r:id"))]
            layout_map = {x.get("Id"): target(master, x) for x in self.rels(master)}
            for node in readxml(self.data[master]).findall("./p:sldLayoutIdLst/p:sldLayoutId", NS):
                part = layout_map[node.get(q("r:id"))]
                root = readxml(self.data[part])
                self.layouts.append((part, master, root.find("p:cSld", NS).get("name", "")))
        size = self.pres.find("p:sldSz", NS)
        self.wh = tuple(int(size.get(k)) / 12700 for k in ("cx", "cy"))
        self.warnings = []
        self.frozen = {
            k: digest(v)
            for k, v in self.data.items()
            if k.startswith(("ppt/slideMasters/", "ppt/slideLayouts/", "ppt/theme/"))
        }

    def rels(self, part):
        key = relpath(part)
        return readxml(self.data[key]) if key in self.data else new("rel:Relationships")

    def linked(self, part, kind):
        return next(
            (target(part, l) for l in self.rels(part) if l.get("Type", "").endswith("/" + kind)), None
        )

    def mime(self, name):
        for x in self.types:
            if x.get("PartName") == "/" + name:
                return x.get("ContentType")
        return next(
            (x.get("ContentType") for x in self.types if x.get("Extension") == name.rsplit(".", 1)[-1]),
            None,
        )

    def put(self, path, data, mime):
        self.data[path] = data
        if not mime:
            raise ValueError("Unknown content type " + path)
        if self.mime(path) != mime:
            for el in list(self.types):
                if el.get("PartName") == "/" + path:
                    self.types.remove(el)
            add(self.types, "ct:Override", PartName="/" + path, ContentType=mime)

    def reset(self, note_source=None):
        # Eliminate sample slide relationships and navigation state, retaining template resources.
        for l in list(self.links):
            if l.get("Type", "").endswith("/slide"):
                self.links.remove(l)
        for parent in [self.pres, self.pres.find("p:extLst", NS)]:
            if parent is None:
                continue
            for el in list(parent):
                if el.tag in {q("p:sldIdLst"), q("p:custShowLst")} or any(
                    t.tag.endswith("}sectionLst") for t in el.iter()
                ):
                    parent.remove(el)
        i = next(
            (i for i, n in enumerate(self.pres) if n.tag in (q("p:sldSz"), q("p:notesSz"))),
            len(self.pres),
        )
        self.lst = new("p:sldIdLst")
        self.pres.insert(i, self.lst)
        self.notes_master = self.linked(MAIN, "notesMaster")
        if not self.notes_master:
            self.notes_master = "ppt/notesMasters/notesMaster1.xml"
            original = note_source.linked(MAIN, "notesMaster") if note_source else None
            if original:
                self.put(self.notes_master, note_source.data[original], note_source.mime(original))
                r = self.import_dependencies(
                    note_source, original, 0, {}, destination=self.notes_master
                )
            else:
                r = self.new_notes_master()
            self.data[relpath(self.notes_master)] = xml(r)
            nml = new("p:notesMasterIdLst")
            self.pres.insert(1, nml)
            add(
                nml,
                "p:notesMasterId",
                **{q("r:id"): rid(self.links, "notesMaster", MAIN, self.notes_master)},
            )
        # Avoid retaining dummy deck thumbnails and document counts.
        rootrels = self.rels("")
        for link in list(rootrels):
            if link.get("Type", "").endswith(("/thumbnail", "/extended-properties")):
                rootrels.remove(link)
        self.data["_rels/.rels"] = xml(rootrels)

    def new_notes_master(self):
        master = new("p:notesMaster")
        tree = blank_tree(master)
        for j, name, box in [(2, "sldImg", (36, 30, 468, 300)), (3, "body", (36, 346, 468, 335))]:
            s = placeholder(tree, j, name)
            transform(s.find("p:spPr", NS), box)
        add(
            master,
            "p:clrMap",
            bg1="lt1",
            tx1="dk1",
            bg2="lt2",
            tx2="dk2",
            **{
                k: k
                for k in [
                    "accent1",
                    "accent2",
                    "accent3",
                    "accent4",
                    "accent5",
                    "accent6",
                    "hlink",
                    "folHlink",
                ]
            },
        )
        self.put(self.notes_master, xml(master), BASE + "presentationml.notesMaster+xml")
        r = new("rel:Relationships")
        theme = self.linked(self.layouts[0][1], "theme")
        if theme:
            rid(r, "theme", self.notes_master, theme)
        return r

    def save_slide(self, number, root, links, layout, notes, raw=None, copy_notes=None):
        part = "ppt/slides/slide%d.xml" % number
        note = "ppt/notesSlides/notesSlide%d.xml" % number
        rid(links, "slideLayout", part, layout)
        rid(links, "notesSlide", part, note)
        self.put(part, raw or xml(root), BASE + "presentationml.slide+xml")
        self.data[relpath(part)] = xml(links)
        add(self.lst, "p:sldId", id=255 + number, **{q("r:id"): rid(self.links, "slide", MAIN, part)})
        if copy_notes:
            source, old, remap = copy_notes
            original = source.linked(old, "notesSlide")
            # A duplicated slide's notes must point to this instance, not the first destination.
            nr = self.import_dependencies(
                source, original, number, {**remap, old: part}, destination=note
            )
            if not any(r.get("Type", "").endswith("/notesMaster") for r in nr):
                rid(nr, "notesMaster", note, self.notes_master)
            if not any(r.get("Type", "").endswith("/slide") and target(note, r) == part for r in nr):
                rid(nr, "slide", note, part)
            self.put(note, source.data[original], BASE + "presentationml.notesSlide+xml")
            self.data[relpath(note)] = xml(nr)
            return
        ns = new("p:notes")
        nt = blank_tree(ns)
        placeholder(nt, 2, "sldImg")
        body = add(placeholder(nt, 3, "body"), "p:txBody")
        add(body, "a:bodyPr")
        add(body, "a:lstStyle")
        for line in notes.splitlines():
            add(add(add(body, "a:p"), "a:r"), "a:t").text = line
        add(add(ns, "p:clrMapOvr"), "a:masterClrMapping")
        nr = new("rel:Relationships")
        rid(nr, "notesMaster", note, self.notes_master)
        rid(nr, "slide", note, part)
        self.put(note, xml(ns), BASE + "presentationml.notesSlide+xml")
        self.data[relpath(note)] = xml(nr)

    def import_dependencies(self, source, old, number, remap, destination=None):
        """Copy linked resources, including chart workbooks, under an isolated prefix."""
        cache = {}

        def walk(src, dst, slide=False):
            rels = source.rels(src)
            for r in list(rels):
                kind = r.get("Type", "").split("/")[-1]
                if slide and kind in ("slideLayout", "notesSlide", "comments", "tags"):
                    rels.remove(r)
                    continue
                if r.get("TargetMode") == "External":
                    self.warnings.append("External link needs review on slide %d" % number)
                    continue
                child = target(src, r)
                if kind == "notesMaster":
                    dest = self.notes_master
                elif kind == "slide":
                    if child not in remap:
                        raise ValueError("Link to unmapped slide " + child)
                    dest = remap[child]
                elif child in cache:
                    dest = cache[child]
                else:
                    dest = "ppt/import%d/" % number + child
                    cache[child] = dest
                    self.put(dest, source.data[child], source.mime(child))
                    sub = walk(child, dest)
                    if len(sub):
                        self.data[relpath(dest)] = xml(sub)
                r.set("Target", pp.relpath(dest, pp.dirname(dst)))
            return rels

        return walk(old, destination or "ppt/slides/slide%d.xml" % number, destination is None)

    def finish(self):
        self.data[MAIN] = xml(self.pres)
        self.data[relpath(MAIN)] = xml(self.links)
        # Graph closure removes all orphaned example slides/notes/media.
        keep = {TYPES}

        def visit(src):
            rp = relpath(src)
            if rp not in self.data or rp in keep:
                return
            keep.add(rp)
            for l in self.rels(src):
                if l.get("TargetMode") == "External":
                    continue
                dst = target(src, l)
                if dst not in self.data:
                    raise ValueError("Broken relationship " + src + " -> " + dst)
                if dst not in keep:
                    keep.add(dst)
                    visit(dst)

        visit("")
        for t in list(self.types):
            if t.get("PartName") and t.get("PartName").lstrip("/") not in keep:
                self.types.remove(t)
        self.data[TYPES] = xml(self.types)
        return zipbytes({k: self.data[k] for k in keep})


def blank_tree(root):
    tree = add(add(root, "p:cSld"), "p:spTree")
    nv = add(tree, "p:nvGrpSpPr")
    add(nv, "p:cNvPr", id=1, name="")
    add(nv, "p:cNvGrpSpPr")
    add(nv, "p:nvPr")
    add(tree, "p:grpSpPr")
    return tree


def placeholder(tree, idx, kind):
    s = add(tree, "p:sp")
    nv = add(s, "p:nvSpPr")
    add(nv, "p:cNvPr", id=idx, name=kind)
    add(nv, "p:cNvSpPr")
    add(add(nv, "p:nvPr"), "p:ph", type=kind, idx=idx)
    add(s, "p:spPr")
    return s


def transform(parent, box, tag="a:xfrm"):
    x, y, w, h = (round(z * 12700) for z in box)
    t = add(parent, tag)
    add(t, "a:off", x=x, y=y)
    add(t, "a:ext", cx=w, cy=h)
    return t


def text_of(root):
    return "\n".join(
        "".join((n.text or "") for n in p.iter(q("a:t"))) for p in root.iter(q("a:p"))
    ).strip()


def replace_spans(shape, spec, sid):
    # Only consecutive ordinary text runs in one paragraph. Never cross fields,
    # manual line breaks or cells, or replace part of a link by accident.
    find, text = spec["find"], spec["text"]
    if not find or any(c in find + text for c in "\n\r"):
        raise ValueError(f"Shape {sid}: use single-line, nonempty find")
    groups = []
    for para in shape.iter(q("a:p")):
        segment = []
        for element in para:
            t = element.find("a:t", NS) if element.tag == q("a:r") else None
            if t is not None:
                segment.append(t)
            elif segment:
                groups.append(segment)
                segment = []
        if segment:
            groups.append(segment)
    matches = []
    for group in groups:
        joined = "".join(t.text or "" for t in group)
        pos = joined.find(find)
        while pos != -1:
            matches.append((group, pos))
            pos = joined.find(find, pos + 1)
    if len(matches) != 1:
        raise ValueError(f"Expected a unique match in shape {sid}, found {len(matches)}")
    group, pos = matches[0]
    right = pos + len(find)
    offset = 0
    slices = []
    for t in group:
        stop = offset + len(t.text or "")
        if stop > pos and offset < right and stop > offset:
            slices.append((t, max(0, pos - offset), min(stop, right) - offset))
        offset = stop
    if len(slices) > 1 and not spec.get("across_runs"):
        raise ValueError(f"Shape {sid}: spans several runs. Check styling before enabling across_runs")
    for i, (node, a, b) in enumerate(slices):
        node.text = node.text[:a] + (text if i == 0 else "") + node.text[b:]
    return len(slices)


def patch_slide(source, num, replacements):
    part = source.slides[num - 1]
    root = readxml(source.data[part])
    changes = []
    for sid, change in replacements.items():
        cell = change.get("cell") if isinstance(change, dict) else None
        shape = next(
            (
                s
                for s in root.iter(q("p:graphicFrame" if cell else "p:sp"))
                if s.find(f"./*/p:cNvPr[@id='{int(sid)}']", NS) is not None
            ),
            None,
        )
        if shape is None:
            raise ValueError("shape id absent: " + str(sid))
        if cell:
            match = re.fullmatch(r"([A-Z]+)([1-9][0-9]*)", cell)
            if not match:
                raise ValueError("Use a table cell address like B2")
            col = 0
            for letter in match[1]:
                col = col * 26 + ord(letter) - 64
            rows = shape.findall(".//a:tbl/a:tr", NS)
            try:
                shape = rows[int(match[2]) - 1].findall("a:tc", NS)[col - 1]
            except IndexError:
                raise ValueError(f"Native table cell absent: {sid}/{cell}") from None
            if any(shape.get(k) in ("1", "true") for k in ("vMerge", "hMerge")):
                raise ValueError("Select the anchor cell of this merge")
        old = text_of(shape)
        if isinstance(change, dict):
            count = replace_spans(shape, change, sid)
        else:
            runs = list(shape.iter(q("a:t")))
            if not runs or "\n" in change or len(list(shape.iter(q("a:p")))) != 1:
                raise ValueError("Use find/text patch for multi-paragraph or empty shapes")
            runs[0].text = change
            for t in runs[1:]:
                t.text = ""
            count = len(runs)
        changes.append(dict(id=sid, cell=cell, runs=count, before=old, after=text_of(shape)))
    return root, changes
