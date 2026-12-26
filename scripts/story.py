"""Resolve short citations, recompute contrasts and audit the final narrative.

A fact is a named, exact source span. Its target text is specified *before*
composition. Support and interpretation still require reading the source.
"""

import re
import unicodedata
from copy import deepcopy
from decimal import ROUND_HALF_UP, Decimal, localcontext
from difflib import SequenceMatcher

from evidence import listed, literal_span, mentions, numeric_context


def normalize(text):
    return "".join(unicodedata.normalize("NFKC", text).split()).replace("−", "-")


def portion(ref, ev):
    row = ev.lookup(ref)
    text = ref.get("quote", row["text"]) if isinstance(ref, dict) else row["text"]
    return row, literal_span(row, text)


def compute(spec, refs, ev):
    # Ordered operands, no expressions, code execution or implicit unit conversions.
    operands = []
    for ref in refs:
        row, text = portion(ref, ev)
        if not numeric_context(row, text):
            raise ValueError("Truncated numeric operand " + row["id"])
        if not ev.scientific(row):
            raise ValueError("Non-scientific source for calculation " + row["id"])
        values = [s for raw, s in mentions(text) if ":" not in s]
        if len(values) != 1 or not re.fullmatch(
            r"[+-]?(?:\d+(?:\.\d+)?|\.\d+)(?:[eE][+-]?\d+)?%?", values[0]
        ):
            raise ValueError("Use an exact quote with one unambiguous number for " + row["id"])
        operands.append(
            dict(
                id=row["id"],
                source=row["path"],
                locator=row["locator"],
                text=text,
                value=values[0],
            )
        )
    if len(operands) != 2:
        raise ValueError("Each contrast takes two input references")
    a, b = [x["value"] for x in operands]
    if a.endswith("%") != b.endswith("%"):
        raise ValueError("Do not mix fractions and percentage values")
    pct = a.endswith("%")
    x, y = Decimal(a.rstrip("%")), Decimal(b.rstrip("%"))
    fn = spec["op"]
    digits = spec["digits"]
    if type(digits) is not int or not 0 <= digits <= 15:
        raise ValueError("Specify digits as an integer from 0 to 15")
    with localcontext() as ctx:
        ctx.prec = 64
        if fn == "diff" and not pct:
            z, suffix, formula = x - y, "", "a - b"
        elif fn == "pp" and pct:
            z, suffix, formula = x - y, "", "a - b (percentage points)"
        elif fn == "ratio" and y != 0:
            z, suffix, formula = x / y, "", "a / b"
        elif fn == "change_pct" and y > 0:
            z, suffix, formula = (x - y) * 100 / y, "%", "100 * (a - b) / b"
        else:
            raise ValueError("Check op, unit and baseline for " + str(spec))
        rounded = z.quantize(Decimal(1).scaleb(-digits), rounding=ROUND_HALF_UP)
        value = format(rounded, "f") + suffix
    return dict(
        op=fn,
        formula=formula,
        operands=operands,
        rounding="ROUND_HALF_UP",
        digits=digits,
        value=value,
        unrounded=str(z),
        unit=spec.get("unit"),
    )


def bind(plan, ev, issues):
    # Keep submitted plan pristine for deterministic reruns.
    out = deepcopy(plan)
    facts = plan.get("facts", {})
    refs = {}
    for name, f in facts.items():
        if not isinstance(f, dict) or "id" not in f or not name or name.startswith("@"):
            raise ValueError("Use facts.NAME={id,quote,kind} with no @ in NAME")
        row, text = portion(f, ev)
        refs["@" + name] = {"id": row["id"], "quote": text}

    def resolve(v):
        if isinstance(v, str) and v.startswith("@"):
            if v not in refs:
                raise ValueError("Undefined fact " + v)
            return refs[v].copy()
        if isinstance(v, dict) and str(v.get("id", "")).startswith("@"):
            copy = resolve(v["id"])
            copy.update({k: x for k, x in v.items() if k != "id"})
            return copy
        return v

    for field in ("required", "retain"):
        if field in out:
            out[field] = [resolve(v) for v in listed(out[field])]
    audit = []
    for n, p in enumerate(out["slides"], 1):
        for target in [
            p,
            p.get("title_style", {}),
            *p.get("blocks", []),
            *p.get("extras", []),
        ]:
            if "refs" in target:
                target["refs"] = [resolve(v) for v in listed(target["refs"])]
            for col in ("cell_refs", "unit_refs"):
                if col in target:
                    target[col] = {k: resolve(v) for k, v in target[col].items()}
            for col in ("unit_ref", "image"):
                if col in target:
                    target[col] = resolve(target[col])
        for spec in p.get("calc", []):
            pair = [resolve(r) for r in spec["args"]]
            c = compute(spec, pair, ev)
            p.setdefault("refs", []).extend(pair)
            desc = (
                c["formula"]
                + " with "
                + ", ".join(o["id"] + "=" + o["value"] for o in c["operands"])
            )
            desc += ", half up to " + str(c["digits"]) + " decimals"
            p.setdefault("derived", {})[c["value"]] = desc
            from science_guard import signed_aliases

            for token in signed_aliases(c, spec, plan, p):
                p["derived"][token] = (
                    "Signed comparison with explicit subject and direction: " + desc
                )
                c.setdefault("alternates", []).append(token)
            c["slide"] = n
            audit.append(c)
    return out, audit


def _visible(rec):
    return "\n".join(
        [rec["rendered_text"]]
        + [ob["text"] for ob in rec["objects"] if ob["kind"] == "chart" and ob.get("labels")]
    )


def presented(needle, text):
    # A number within another number or a changed sign is not a valid hit.
    if not needle.strip():
        return False
    if normalize(needle) not in normalize(text):
        # Word-initial capital when an English noun moves to sentence start.
        # Keep case-sensitive symbols, mixed-case identifiers and units exact.
        if not re.fullmatch(r"[a-z]{5,}", needle) or not re.search(
            r"(?:^|[.!?]\s+|\n)" + re.escape(needle.capitalize()) + r"\b", text
        ):
            return False
    available = {v for _, v in mentions(text)}
    return all(v in available for _, v in mentions(needle))


def audit(plan, records, ev, calcs, issues, warnings):
    result = {
        "facts": {},
        "slides": [],
        "calculations": calcs,
        "note": "Source spans and display strings are checked mechanically. Review inference and attribution manually.",
    }
    tags = {rec["slide"]: [] for rec in records}
    for name, f in plan.get("facts", {}).items():
        src, text = portion(f, ev)
        allowed = listed(f.get("pages"))
        where = f.get("where", "slide")
        if where not in ("slide", "notes", "either"):
            raise ValueError("Expected slide, notes or either in facts." + name)
        pins = listed(f.get("show"))
        placed, cited = [], []
        for rec in records:
            n = rec["slide"]
            # Citation identity includes the actual excerpt, not just the PDF page.
            matched = any(
                c["id"] == src["id"] and c["text_sha256"] == ev_hash(text) for c in rec["sources"]
            )
            if not matched:
                continue
            cited.append(n)
            tags[n].append(name)
            if allowed and n not in allowed:
                continue
            target = {
                "slide": _visible(rec),
                "notes": rec["notes"],
                "either": _visible(rec) + "\n" + rec["notes"],
            }[where]
            if all(presented(v, target) for v in pins):
                placed.append(n)
        if not placed and f.get("required", True):
            issues.append(
                f"Fact @{name}: missing exact citation or requested {where} text {pins} on {allowed or 'any slide'}."
            )
        result["facts"][name] = dict(
            id=src["id"],
            path=src["path"],
            locator=src["locator"],
            quote=text,
            recovered_original_whitespace=f.get("quote", text) != text,
            kind=f.get("kind"),
            owner=f.get("owner"),
            required=f.get("required", True),
            show=pins,
            where=where,
            allowed_pages=allowed,
            cited=cited,
            matched=placed,
            test="citation and display" if pins else "citation only",
        )
    for calc in calcs:
        n = calc["slide"]
        rec = records[n - 1]
        target = _visible(rec) + "\n" + rec["notes"]
        forms = [calc["value"], *calc.get("alternates", [])]
        v = next(
            (x for x in forms if presented(x + " " + (calc["unit"] or ""), target)),
            forms[0],
        )
        calc["found"] = presented(v, target)
        if calc["op"] == "pp":
            calc["found"] &= bool(
                re.search(
                    re.escape(v) + r"\s*(?:个百分点|個百分點|percentage points?\b|pp\b|ppts?\b)",
                    target.replace("−", "-"),
                    re.IGNORECASE,
                )
            )
        if calc["unit"]:
            calc["found"] &= presented(v + " " + calc["unit"], target)
        if not calc["found"]:
            issues.append(
                f"p{n}: recomputed {calc['op']} {v} not found with required units. Check operands and rounding."
            )
    seen_titles = {}
    for rec in records:
        n = rec["slide"]
        title, note, text = rec["title"], rec["notes"], _visible(rec)
        rec["facts"] = tags[n]
        kinds = sorted({plan["facts"][name].get("kind", "") for name in tags[n]})
        timing = (
            len(re.findall(r"[\u3400-\u9fff]", note)) / 4
            + len(re.findall(r"[a-zA-Z0-9]+(?:[.'][a-zA-Z0-9]+)*", note)) / 2.2
        )
        if timing > 1.2 * rec["seconds"]:
            warnings.append(
                f"p{n}: rehearse or shorten the spoken text. Estimate {timing:.0f} s, slot {rec['seconds']} s."
            )
        if normalize(title) in seen_titles:
            warnings.append(
                f"p{n}: same title as p{seen_titles[normalize(title)]}. Check distinct contribution."
            )
        seen_titles[normalize(title)] = n
        overlap = SequenceMatcher(
            None, normalize(note)[:1800], normalize(text)[:1800], autojunk=False
        ).ratio()
        if note.strip() and (normalize(note) in normalize(text) or overlap > 0.82):
            warnings.append(
                f"p{n}: speaking cue duplicates the page. Add comparison, qualification or transition."
            )
        if rec["sources"] and all(not ev.scientific(ev.lookup(c)) for c in rec["sources"]):
            warnings.append(
                f"p{n}: no indexed scientific text. Review original page and any image-only evidence."
            )
        if tags[n] and set(kinds) <= {"prior", "schematic", "background", "question"}:
            if re.search(r"结果|发现|实证|观察|result|finding|observ", rec["role"], re.IGNORECASE):
                issues.append(
                    f"p{n}: a result is only linked to background, prior work or schematic facts. Check attribution."
                )
        if re.search(
            r"显著|证实|导致|证明|guarantees?|caus(?:al|e[ds])|significant(?:ly)?\b|proves?\b",
            text,
            re.IGNORECASE,
        ):
            warnings.append(
                f"p{n}: check causal or significance wording against study design, negation and statistics."
            )
        if not rec["uncertainty"] and re.search(r"结果|result|finding", rec["role"], re.IGNORECASE):
            warnings.append(
                f"p{n}: confirm precision, sample, boundary conditions and whether uncertainty was reported."
            )
        result["slides"].append(
            dict(
                slide=n,
                title=title,
                claim=rec["claim"],
                role=rec["role"],
                kinds=kinds,
                facts=tags[n],
                seconds=rec["seconds"],
                cue_seconds_estimate=round(timing, 1),
                notes_text_similarity=round(overlap, 3),
                limits=rec["uncertainty"],
                source_ids=list(dict.fromkeys(c["id"] for c in rec["sources"])),
                next_title=records[n]["title"] if n < len(records) else None,
            )
        )
    return result


def ev_hash(text):
    from hashlib import sha256

    return sha256(text.encode()).hexdigest()
