"""Round-trip the native exhibits made by visuals.py, using the saved OPC relationships."""

from io import BytesIO
from xml.etree import ElementTree as ET
from zipfile import BadZipFile, ZipFile

from package import NS, R, digest, q, relpath, target


def _require(valid, reason):
    if not valid:
        raise ValueError(reason)


def _part(owner, links, node, kind, attr="r:id"):
    _require(node is not None and node.get(q(attr)), f"Missing native {kind} reference")
    found = [r for r in links if r.get("Id") == node.get(q(attr))]
    _require(len(found) == 1, f"Missing or duplicate {kind} relationship")
    rel = found[0]
    _require(
        rel.get("Type") == R + "/" + kind and rel.get("TargetMode") != "External",
        f"Expected embedded {kind}",
    )
    return target(owner, rel)


def _check_workbook(raw, rows):
    with ZipFile(BytesIO(raw)) as z:
        root = ET.fromstring(z.read("_rels/.rels"))
        books = [r for r in root if r.get("Type") == R + "/officeDocument"]
        _require(len(books) == 1 and books[0].get("TargetMode") != "External", "Invalid XLSX root")
        book = target("", books[0])
        sheet = ET.fromstring(z.read(book)).find("./{*}sheets/{*}sheet[@name='Data']")
        part = _part(book, ET.fromstring(z.read(relpath(book))), sheet, "worksheet")
        cells = ET.fromstring(z.read(part)).findall("./{*}sheetData/{*}row/{*}c")
        expected = {
            chr(65 + j) + str(i): val for i, row in enumerate(rows, 1) for j, val in enumerate(row)
        }
        for cell in cells:
            addr = cell.get("r")
            _require(
                addr in expected and cell.find("{*}f") is None, f"Unexpected cell or formula at {addr}"
            )
            label = addr[0] == "A" or addr[1:] == "1"
            kind = "inlineStr" if label else "n"
            value = cell.findtext("./{*}is/{*}t" if label else "{*}v")
            _require(
                cell.get("t", "n") == kind and value == expected.pop(addr), f"XLSX mismatch at {addr}"
            )
        _require(not expected, f"Missing XLSX cells {list(expected)[:4]}")


def _chart(deck, path, shape, obj):
    part = _part(path, deck.rels(path), shape.find(".//c:chart", NS), "chart")
    _require(part == obj["chart"], "Chart relationship points to another part")
    chart = ET.fromstring(deck.data[part])
    workbook = _part(part, deck.rels(part), chart.find("c:externalData", NS), "package")
    _require(workbook == obj["workbook"], "Workbook relationship changed")
    rows = obj["rows"]
    series = chart.findall("./c:chart/c:plotArea/*/c:ser", NS)
    _require(len(series) == len(rows[0]) - 1, "Chart series count differs")
    for j, ser in enumerate(series, 1):
        col = chr(65 + j)
        for field in ("idx", "order"):
            item = ser.find("c:" + field, NS)
            _require(item is not None and item.get("val") == str(j - 1), f"Series {j} {field} changed")
        for field, formula, values in (
            ("tx", f"Data!${col}$1", [rows[0][j]]),
            ("cat", f"Data!$A$2:$A${len(rows)}", [r[0] for r in rows[1:]]),
            ("val", f"Data!${col}$2:${col}${len(rows)}", [r[j] for r in rows[1:]]),
        ):
            kind = "num" if field == "val" else "str"
            ref = ser.find(f"c:{field}/c:{kind}Ref", NS)
            _require(
                ref is not None and ref.findtext("c:f", namespaces=NS) == formula,
                f"Series {j} {field} must reference {formula}",
            )
            cache = f"c:{kind}Cache/"
            count = ref.find(cache + "c:ptCount", NS)
            actual = [
                (p.get("idx"), p.findtext("c:v", namespaces=NS))
                for p in ref.findall(cache + "c:pt", NS)
            ]
            _require(
                count is not None
                and count.get("val") == str(len(values))
                and actual == [(str(i), v) for i, v in enumerate(values)],
                f"Chart cache mismatch in series {j} {field}",
            )
    raw = deck.data[workbook]
    _check_workbook(raw, rows)
    _require(digest(raw) == obj["sha256"], "Workbook bytes changed")


def verify_objects(final, path, rec, issues):
    """Only test authored exhibits. Imported slide chart formats may legitimately vary."""
    if rec["action"] in ("keep", "patch"):
        return []
    shapes = ET.fromstring(final.data[path]).findall("./p:cSld/p:spTree/*", NS)
    results = []
    for obj in rec["objects"]:
        kind, sid = obj["kind"], obj["id"]
        if kind not in ("image", "table", "chart"):
            continue
        row = {"id": sid, "kind": kind, "ok": False}
        results.append(row)
        try:
            matches = [s for s in shapes if s.find(f"./*/p:cNvPr[@id='{sid}']", NS) is not None]
            _require(len(matches) == 1, "Missing or duplicate shape id")
            shape = matches[0]
            expected_tag = "p:pic" if kind == "image" else "p:graphicFrame"
            _require(shape.tag == q(expected_tag), f"Expected native {expected_tag}")
            if kind == "image":
                blip = shape.find("./p:blipFill/a:blip", NS)
                image = _part(path, final.rels(path), blip, "image", "r:embed")
                row["sha256"] = digest(final.data[image])
                _require(row["sha256"] == obj["sha256"], "Image bytes differ")
                crop = shape.find("./p:blipFill/a:srcRect", NS)
                _require(crop is None or not any(int(v) for v in crop.attrib.values()), "Image cropped")
            else:
                row["dimensions"] = [len(obj["rows"]), len(obj["rows"][0])]
                if kind == "chart":
                    _chart(final, path, shape, obj)
                    row["workbook_sha256"] = obj["sha256"]
                else:
                    actual = [
                        [
                            "\n".join(
                                "".join(t.text or "" for t in p.iter(q("a:t")))
                                for p in c.findall("a:txBody/a:p", NS)
                            )
                            for c in r.findall("a:tc", NS)
                        ]
                        for r in shape.findall(".//a:tbl/a:tr", NS)
                    ]
                    _require(actual == obj["rows"], "Native table cell contents or order differ")
            row["ok"] = True
        except (ValueError, KeyError, BadZipFile, ET.ParseError, OSError, RuntimeError) as exc:
            issues.append(f"p{rec['slide']} shape {sid} ({kind}): {exc}")
    return results
