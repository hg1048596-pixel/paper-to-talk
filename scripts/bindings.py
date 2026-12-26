"""Bind a table/chart to original row labels, values, precision and units."""

import csv
import re
from collections import defaultdict
from io import StringIO
from pathlib import Path

from evidence import key, listed, mentions, numeric_context, tokens


def address(i, j):
    col = ""
    while j:
        j, digit = divmod(j - 1, 26)
        col = chr(65 + digit) + col
    return col + str(i)


def normal(x):
    return x.strip().translate(str.maketrans("−－＋％µ", "--+%μ")).replace("℃", "°C").replace("℉", "°F")


def record_values(row):
    """Never guess column positions from running text or sparse spreadsheets."""
    ext = Path(row["path"]).suffix.lower()
    text = row["text"]
    if ext in (".csv", ".tsv"):
        try:
            return next(csv.reader(StringIO(text), delimiter="\t" if ext == ".tsv" else ","))
        except (csv.Error, StopIteration):
            return []
    if row.get("kind") == "slide-table":
        return text.split("\t")
    if row.get("kind") == "raw-cells":
        values = text.split("\t")
        cols = [re.sub(r"\d+$", "", c or "") for c in row.get("cells", [])]
        if cols == [address("", j) for j in range(1, len(values) + 1)]:
            return values
    return []


def inferred_rows(refs, ev, width):
    """Use complete, uniquely identifiable records only. Excerpts do not authorize entire rows."""
    grouped = defaultdict(dict)
    by_label = defaultdict(list)
    seen = set()
    for ref in refs:
        r = ev.lookup(ref)
        if (
            r["id"] in seen
            or not ev.scientific(r)
            or isinstance(ref, dict)
            and ref.get("quote", r["text"]) != r["text"]
        ):
            continue
        seen.add(r["id"])
        base, _, k = r["locator"].rpartition("/")
        if r["path"].lower().endswith(".json") and k.isdecimal():
            grouped[(r["path"], base)][int(k)] = (r, r["text"])
        values = record_values(r)
        if len(values) == width and normal(values[0]):
            by_label[normal(values[0])].append([(r, v) for v in values])
    for cells in grouped.values():
        if set(cells) == set(range(width)) and normal(cells[0][1]):
            by_label[normal(cells[0][1])].append([cells[j] for j in range(width)])
    return by_label


def source_text(ref, ev, n):
    row = ev.lookup(ref)
    ev.cite([ref], n)
    literal = ref.get("quote", row["text"]) if isinstance(ref, dict) else row["text"]
    return row, literal


def label_pattern(label):
    pattern = re.escape(label)
    if re.match(r"[A-Za-z0-9]", label):
        pattern = r"(?<![A-Za-z0-9])" + pattern
    if re.search(r"[A-Za-z0-9]$", label):
        pattern += r"(?![A-Za-z0-9])"
    return re.compile(pattern)


def literal_check(value, exact, ref, labels, label, source, column, width):
    """When present, use an unambiguous row label, never just a matching number in a long quote."""
    alias = ref.get("source_label") if isinstance(ref, dict) else None
    label = normal(alias) if alias else label
    exact = normal(exact)
    value = normal(value)
    if label and normal(value) == label == exact:
        return True, True
    vals = record_values(source)
    matched = None
    # For a literal quote of a single cell in CSV, verify the surrounding row too.
    if vals and len(vals) == width and label and (alias or normal(vals[0]) in labels):
        matched = normal(vals[0]) == label
        if exact == normal(source["text"]):
            exact = normal(vals[column - 1])
    elif label:
        found = label_pattern(label).search(exact)
        if found and (alias or not re.fullmatch(r"[+.-]?\d+(\.\d+)?", label)):
            matched = True
            exact = exact[: found.start()] + " " + exact[found.end() :]
        elif alias or any(
            other != label
            and label_pattern(other).match(exact)
            and not re.fullmatch(r"[\d.,+-]+", other)
            for other in labels
            if other
        ):
            matched = False
    same = value == exact.strip()
    if tokens(value) and len(tokens(value)) == 1 and key(tokens(value)[0]) == key(value):
        same = [key(value)] == [number for _, number in mentions(exact)]
    return same, matched


def contains_unit(text, unit):
    # m, mV, V, V/s and m² must not act as substitutes for one another.
    return bool(
        re.search(
            r"(?<![A-Za-zμ°/·⋅])" + re.escape(normal(unit)) + r"(?![A-Za-z0-9μ°/·⋅^⁻⁺⁰¹²³⁴⁵⁶⁷⁸⁹])",
            normal(text),
        )
    )


# Restrict inference to common unambiguous notations. Explicit refs handle other units.
_SI = r"(?:[fpnumμkMGT]?(?:Hz|Pa|eV|mol|V|A|W|J|g|m|s|L|l|K|N|F|Ω|S|T)|°[CF]|%|‰|dB|ppm|ppb)"
_IN_BRACKETS = re.compile(r"[(（\[]\s*(" + _SI + r"(?:/" + _SI + r")?)\s*[\]）)]")
_AFTER_VALUE = re.compile(
    r"(?:\d|\.)\s*(" + _SI + r"(?:/" + _SI + r")?)(?![A-Za-z0-9μ°/·⋅^⁻⁺⁰¹²³⁴⁵⁶⁷⁸⁹])"
)


def check_units(block, obj, refs, ev, n, issues, warnings, observed):
    rows = obj["rows"]
    header = " ".join(rows[0])
    caption = block.get("caption", "")
    tag = f"p{n} {obj['name']}"
    series = {address("", j): val for j, val in enumerate(rows[0], 1)}
    bound = dict(block.get("unit_refs", {}))
    candidates = []
    if block.get("unit_ref"):
        candidates = [block["unit_ref"]]
    elif not bound:
        for ref in refs:
            r = ev.lookup(ref)
            if ev.scientific(r) and r["locator"].rsplit("/", 1)[-1].lower() in (
                "单位",
                "unit",
                "units",
            ):
                candidates.append(ref)
    if candidates:
        values = [source_text(ref, ev, n) for ref in candidates]
        units = {normal(unit) for _, unit in values}
        if len(units) == 1:
            unit = units.pop()
            visible = bool(unit) and contains_unit(header + " " + caption, unit)
            obj["unit_check"] = dict(
                expected=unit,
                visible_in_header_or_caption=visible,
                sources=[r["id"] for r, _ in values],
            )
            if not all(ev.scientific(r) and contains_unit(r["text"], u) for r, u in values):
                issues.append(
                    f"{tag}: unit reference must match a complete unit in the scientific source"
                )
            if not visible:
                (
                    issues if block.get("unit_ref") or _IN_BRACKETS.search(normal(header)) else warnings
                ).append(
                    f"{tag}: source unit {unit!r} not in header or caption. Verify units or explain conversion."
                )
            elif block.get("unit_ref"):
                stated = set(_IN_BRACKETS.findall(normal(" ".join(rows[0][1:]))))
                if stated and unit not in stated and re.fullmatch(_SI, unit):
                    issues.append(
                        f"{tag}: series header {sorted(stated)} conflicts with unit_ref {unit!r}"
                    )
        elif len(units) > 1:
            warnings.append(f"{tag}: multiple units. Use unit_refs by column for an exact check.")
    for col, ref in bound.items():
        if col not in series:
            raise ValueError(f"{tag}: unit_refs uses column letters, got {col!r}")
        src, raw = source_text(ref, ev, n)
        unit = normal(raw)
        matched = (
            bool(unit)
            and ev.scientific(src)
            and contains_unit(src["text"], unit)
            and contains_unit(series[col], unit)
        )
        obj.setdefault("unit_bindings", {})[col] = dict(
            id=src["id"], expected=unit, header=series[col], matches=matched
        )
        if not matched:
            issues.append(f"{tag}: {col}1 header must display source unit {unit!r} from {src['id']}")
    for col, units in observed.items():
        stated = set(_IN_BRACKETS.findall(normal(series[col])))
        if len(units) == 1 and stated and not stated.intersection(units):
            issues.append(f"{tag}: {col}1 {sorted(stated)} differs from value excerpts {sorted(units)}")
        elif len(units) > 1:
            warnings.append(f"{tag}: check mixed source units {sorted(units)} in column {col}")


def audit_matrix(block, obj, refs, ev, n, issues, warnings):
    """All cell addresses include the header row and label column."""
    rows = obj["rows"]
    width = len(rows[0])
    by_label = inferred_rows(refs, ev, width)
    explicit = dict(block.get("cell_refs", {}))
    report = obj["cell_bindings"] = {}
    labels = {normal(row[0]) for row in rows[1:]}
    unverified, unlabeled = [], []
    observed = defaultdict(set)
    for i, row in enumerate(rows, 1):
        label = normal(row[0])
        source_rows = by_label.get(label, [])
        for j, value in enumerate(row, 1):
            addr = address(i, j)
            data = i > 1 and j > 1 and bool(tokens(value))
            guess = (
                source_rows[0][j - 1]
                if data and len(source_rows) == 1 and not block.get("reordered_columns")
                else None
            )
            if addr in explicit:
                ref = explicit.pop(addr)
                src, exact = source_text(ref, ev, n)
                method = "explicit"
                if data:
                    same, row_match = literal_check(value, exact, ref, labels, label, src, j, width)
                    # A JSON array cell may be cited without its first-column label.
                    # Check the original sibling if that is one of the named groups.
                    parent, _, idx = src["locator"].rpartition("/")
                    if (
                        src["path"].lower().endswith(".json")
                        and idx.isdecimal()
                        and int(idx) > 0
                        and parent.rsplit("/", 1)[-1].isdecimal()
                    ):
                        sibling = ev.index.get(src["path"] + "::" + parent + "/0")
                        if (
                            sibling
                            and normal(sibling["text"]) in labels
                            and not (isinstance(ref, dict) and ref.get("source_label"))
                        ):
                            row_match = normal(sibling["text"]) == label
                    if row_match is None:
                        unlabeled.append(addr)
                    if len(exact) <= 180 and len(tokens(value)) == 1:
                        observed[address("", j)].update(_AFTER_VALUE.findall(normal(exact)))
                    if guess and normal(guess[1]) != normal(value):
                        warnings.append(
                            f"p{n} {addr}: explicit mapping differs from inferred row. Check column order."
                        )
                else:
                    same, row_match = normal(value) == normal(exact), None
            elif guess:
                src, exact = guess
                ev.cite([src["id"]], n)
                method = "same row label and column position"
                same, row_match = normal(value) == normal(exact), True
            else:
                if data:
                    unverified.append(addr)
                continue
            passed = (
                ev.scientific(src)
                and same
                and row_match is not False
                and (method != "explicit" or numeric_context(src, exact))
            )
            report[addr] = dict(
                id=src["id"],
                row_label=row[0],
                column=rows[0][j - 1],
                value=value,
                method=method,
                matches=passed,
                source_excerpt=exact[:200],
                row_label_match=row_match,
            )
            if not passed:
                issues.append(
                    f"p{n} {obj['name']} {addr}: cell {value!r} does not match source {src['id']}. Check group, column, sign and precision."
                )
    if explicit:
        raise ValueError("Cell outside matrix: " + str(list(explicit)))
    if unverified:
        warnings.append(
            f"p{n} {obj['name']}: group-level number matches only for {unverified[:16]}. Check row and column assignments or supply cell_refs."
        )
    if unlabeled:
        warnings.append(
            f"p{n} {obj['name']}: {unlabeled[:16]} numerical match alone cannot prove group identity. Check source rows or quote group with value."
        )
    check_units(block, obj, refs, ev, n, issues, warnings, observed)


def include_cell_refs(block, refs):
    return (
        list(refs)
        + list(block.get("cell_refs", {}).values())
        + listed(block.get("unit_ref"))
        + list(block.get("unit_refs", {}).values())
    )
