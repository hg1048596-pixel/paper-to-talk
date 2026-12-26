"""Independent comparison, source polarity and visible crop checks.

This is a conservative contradiction detector, not an entailment model.
Only declared source aliases resolve translations. Ambiguous clauses and
bitmap-only panels require visual and domain review.
"""

import re
from decimal import Decimal

from evidence import key, listed, mentions, numeric_context

_UP = r"\b(?:increas(?:e[ds]?|ing)|rais(?:e[ds]?|ing)|rose|risen?|higher|larger|grew|exceeds?|gain(?:ed|s)?)\b|增长|上升|升高|提高|高出|更高|增加|高于|高(?=\s*[\d+])"
_DOWN = r"\b(?:decreas(?:e[ds]?|ing)|lower(?:ed|s)?|reduc(?:e[ds]?|ing|tion)|fell|fall[ens]*|smaller|dropped|declined|cuts?)\b|减少|下降|降低|降幅|低于|更低|减小|低(?=\s*[\d+])"
_SIGN = re.compile(r"(?P<up>" + _UP + r")|" + _DOWN, re.IGNORECASE)
_NEG = re.compile(
    r"(?:\b(?:no|never|not|without|neither)\b|n['’]t|没[有]?|不[是会]?|无|并非|未[曾有]?|尚未)",
    re.IGNORECASE,
)
_HYP = re.compile(
    r"\b(?:if|whether|future|may|might|could|would|should|need to|plan to|propose)\b|若|如果|是否|可能|建议|拟|未来|需[要]?|计划|应当|下一步|待检|尚待|有待|[?？]",
    re.IGNORECASE,
)
_CLAUSE = re.compile(r"(?:[。！;；!\n]|\.(?=\s|$))")
_NUM = re.compile(r"[+-]?(?:\d+(?:\.\d+)?|\.\d+)(?:[eE][+-]?\d+)?%?$")


def _subjects(calc, spec, plan):
    """Use source labels or author-supplied aliases attached to ordered operands."""
    groups = [set(), set()]
    explicit = spec.get("subjects") or [[], []]
    if not isinstance(explicit, list) or len(explicit) != 2:
        raise ValueError(
            "calc.subjects must contain the two subject names/alias lists in args order"
        )
    for pos, op in enumerate(calc["operands"]):
        names = groups[pos]
        names.update(str(x).strip().lower() for x in listed(explicit[pos]))
        head = re.split(r"[-+−]?\d", op["text"], 1)[0].strip(" :：=-,，\t\n")
        if head and len(head) <= 56:
            names.add(head.lower())
            names.add(
                re.sub(
                    r"\b(short|long|fast|slow|small|high|low|new|old|strong|weak|wide|narrow|large)\b",
                    lambda m: m[0] + ("r" if m[0].endswith("e") else "er"),
                    head.lower(),
                )
            )
        arg = spec["args"][pos]
        if isinstance(arg, str) and arg.startswith("@"):
            fact = plan.get("facts", {}).get(arg[1:], {})
            for v in listed(fact.get("show")):
                if isinstance(v, str) and 1 < len(v) <= 30 and not re.search(r"\d", v):
                    names.add(v.strip().lower())
        names.discard("")
    return [sorted(g - groups[1 - i], key=lambda x: (-len(x), x)) for i, g in enumerate(groups)]


def _subject(clause, groups):
    hits = []
    for i, names in enumerate(groups):
        for value in names:
            pat = (
                (r"(?<![a-z0-9])" if re.match("[a-z0-9]", value) else "")
                + re.escape(value)
                + (r"(?![a-z0-9])" if re.search("[a-z0-9]$", value) else "")
            )
            m = re.search(pat, clause, re.IGNORECASE)
            if m:
                hits.append((m.start(), -len(value), i))
    if not hits:
        return None
    hits.sort()
    a, b, subject = hits[0]
    if len(hits) > 1 and hits[1][0] == a and hits[1][1] == b and hits[1][2] != subject:
        return None
    if re.search(
        r"(?:compared (?:to|with)|relative to|versus|than|from|与|相[较对](?:于)?|相比于)\s*(?:the\s*)?$",
        clause[:a],
        re.IGNORECASE,
    ):
        subject = 1 - subject
    return subject


def _strings(obj):
    if isinstance(obj, str):
        yield obj
    elif type(obj) in (int, float):
        yield str(obj)
    elif isinstance(obj, list):
        for v in obj:
            yield from _strings(v)
    elif isinstance(obj, dict):
        for k, v in obj.items():
            if k not in (
                "refs",
                "derived",
                "calc",
                "image",
                "sources",
                "source",
                "locator",
                "claim_id",
                "page",
                "slide",
                "id",
                "case_id",
                "path",
                "seconds",
            ):
                yield from _strings(v)


def signed_aliases(calc, spec, plan, page):
    # A - B and B - A have opposite signs for additive contrasts only.
    # No inverse-percentage shortcut. Require a named subject in the same clause.
    if calc["op"] not in ("diff", "pp") or Decimal(calc["value"]) == 0:
        return []
    labels = _subjects(calc, spec, plan)
    neg = format(Decimal(calc["value"]).copy_negate(), "f")
    for item in _strings(page):
        for clause in _CLAUSE.split(item):
            for raw, num in mentions(clause):
                if num != neg:
                    continue
                subject = _subject(clause, labels)
                sign = _SIGN.search(clause)
                # “X decreased by 3” describes a signed delta of -3.
                if subject == 0 and not neg.startswith("-") and sign and not sign["up"]:
                    yield raw
                elif subject == 1 and (
                    neg.startswith("-")
                    or sign
                    or re.search(r"(?:change|diff|差值|变化|减去)", clause, re.IGNORECASE)
                ):
                    yield raw


def _direction(clause, contrasts, tag, issues, warnings, checked):
    if not clause or _HYP.search(clause):
        return
    nums = {v for _, v in mentions(clause) if _NUM.fullmatch(v)}
    signs = list(_SIGN.finditer(clause))
    if len(signs) > 1 and len({bool(m["up"]) for m in signs}) > 1:
        if nums:
            warnings.append(
                f"{tag}: separate multiple directions and check group order against source."
            )
        return
    for c in contrasts:
        value = c["value"]
        if c["op"] == "ratio":
            continue
        magnitude = value.lstrip("+-")
        signed = [v for v in nums if v.lstrip("+-") == magnitude]
        if (nums and not signed) or (not signed and len(contrasts) > 1):
            continue
        subject = _subject(clause, c["subjects"])
        if subject is None:
            if signed and signs:
                warnings.append(
                    f"{tag}: verify {value} direction manually. Supply calc.subjects in operand order."
                )
            continue
        expected = Decimal(c["unrounded"]) * (-1 if subject else 1)
        if signs and not _NEG.search(clause[: signs[0].start()][-16:]):
            sign = 1 if signs[0]["up"] else -1
        elif signed and len(signed) == 1 and signed[0][0] in "+-" and not signs:
            sign = 1 if signed[0][0] == "+" else -1
        else:
            continue
        if not expected:
            continue
        checked.append(
            dict(
                where=tag,
                subject=subject,
                expected="up" if expected > 0 else "down",
                clause=clause[:130],
            )
        )
        if sign * expected < 0:
            if not signed and not any(m.lower() in clause.lower() for m in c["metric"]):
                warnings.append(
                    f"{tag}: {clause[:70]!r} may refer to another metric. Check direction and set calc.metric."
                )
                continue
            a, b = c["operands"]
            issues.append(
                f"{tag}: reversed effect for {clause[:90]!r}. Source {a['text'][:64]!r} versus {b['text'][:64]!r}. Check subject and comparator."
            )


def _marks(text):
    return {n for _, n in mentions(text) if n.startswith(("tab:", "fig:"))}


def _numbers(text):
    return {n for _, n in mentions(text) if _NUM.fullmatch(n)}


def _compatible(expected, actual):
    # A general caption can govern several subfigures. Two specific
    # and different panel letters are not interchangeable.
    return any(
        a == b
        or re.fullmatch(re.escape(a) + r"[a-z]", b)
        or re.fullmatch(re.escape(b) + r"[a-z]", a)
        for a in expected
        for b in actual
    )


def _crop(ev, obj, caption, rec, issues, warnings):
    ref = obj["image"]
    row = ev.lookup(ref)
    label = f"p{rec['slide']} crop {row['path']} {row['locator']}"
    report = dict(page=rec["slide"], id=row["id"], crop=ref["crop"], caption=caption, manual=True)
    try:
        try:
            import pymupdf as fitz
        except ImportError:
            import fitz
        with fitz.open(str(ev.source / row["path"])) as pdf:
            page = pdf[int(row["locator"][2:]) - 1]
            region = fitz.Rect(ref["crop"])
            text = page.get_text(clip=region)
            # Avoid rejecting a bitmap just because its values are not extractable.
            graphic = any(
                (fitz.Rect(img["bbox"]) & region).get_area() > 0.1 * region.get_area()
                for img in page.get_image_info()
            )
            vector = any(
                (p["rect"] & region).get_area() > 0.02 * region.get_area()
                for p in page.get_drawings()
            )
    except (ImportError, AttributeError, ValueError, OSError, RuntimeError) as exc:
        warnings.append(f"{label}: inspect original panel and caption visually ({exc}).")
        return report
    required = listed(ref.get("landmarks"))
    visible = " ".join(text.split())
    region_marks = _marks(text)
    region_numbers = _numbers(text)
    stated = _marks(caption)
    source_marks = _marks(row["text"])
    report.update(
        visible=visible[:240],
        marks=sorted(region_marks),
        graphic=graphic,
        vector=vector,
    )
    if required:
        missing = [
            s
            for s in required
            if " ".join(str(s).split()) not in visible
            or not numeric_context({"path": "", "text": visible}, " ".join(str(s).split()))
        ]
        if missing:
            (warnings if graphic or vector else issues).append(
                f"{label}: missing expected labels {missing}. Inspect the crop, its axes and legend."
            )
        report["missing"] = missing
    if stated and source_marks and not _compatible(stated, source_marks):
        warnings.append(
            f"{label}: caption {sorted(stated)} differs from indexed page {sorted(source_marks)}. Check panel."
        )
    if stated and region_marks and not _compatible(stated, region_marks):
        issues.append(
            f"{label}: wrong label inside crop {sorted(region_marks)}, expected {sorted(stated)}."
        )
    # A caption need not lie inside the rectangle. For tables, look for
    # cited data cells in the body independently of the supplied coordinates.
    anchors = set()
    for c in obj["sources"]:
        if c["id"] == row["id"] and c.get("first_span"):
            a, b = c["first_span"]
            anchors.update(_numbers(row["text"][a:b]))
    report["cited_numeric_hits"] = sorted(anchors & region_numbers)
    table = any(m.startswith("tab:") for m in stated)
    prose = bool(
        re.search(r"\b(?:[a-z]+\s+){3}[a-z]+|[\u3400-\u9fff]{12,}", visible, re.IGNORECASE)
    )
    if not (graphic or vector) and stated and not region_marks and not region_numbers and prose:
        issues.append(
            f"{label}: prose in place of an identified table or figure. Recheck region, units and caption."
        )
    elif table and anchors and not (anchors & region_numbers) and not (graphic or vector):
        (issues if not region_numbers else warnings).append(
            f"{label}: none of the cited measurements visible. Check the table body."
        )
    elif not (
        (required and not report["missing"])
        or (table and anchors and anchors.issubset(region_numbers))
    ):
        warnings.append(f"{label}: check panel, axes, units and caption against original visually.")
    else:
        report["manual"] = False
    return report


# Predicate classes are intentionally separate. A missing report is not
# evidence that a variable was unmeasured or its effect was null.
_PREDICATES = {
    "measure": r"\b(?:measur(?:e[ds]?|ing)|assess(?:ed|es)?|test(?:ed|s)?|evaluat(?:e[ds]?|ing)|record(?:ed|s)?)\b|测量|检测|测定|测试|评估|测",
    "report": r"\b(?:report(?:ed|s)?|disclos(?:e[ds]?|ing)|present(?:ed|s)?)\b|披露|报告|报导|提供",
}
_DENY_OWNER = re.compile(
    r"\b(?:authors?|researchers?|this study|we)\b[^.!?\n]{0,26}\b(?:did not|didn['’]t|never)\s+(?:run|conduct|perform|collect|obtain)\b"
    r"|(?:本文|作者|本研究|我们).{0,6}(?:没有|未)(?:进行|开展|收集|采集)(?:实验|试验|数据|测量)",
    re.IGNORECASE,
)
_PRIOR = re.compile(
    r"\b(?:measurements?|results?|data|readings?|findings?)\b.{0,28}\b(?:from|by|of)\s+(?:an?\s+|the\s+)?(?:prior|earlier|previous|other|separate|another)\s+(?:team|group|researchers?|work|study|paper|authors?)"
    r"|(?:数据|结果|读数|测量值).{0,4}(?:来自|取自|源于|出自|引自)(?:前人|他人|早期|先前|此前|其他团队|既有|前期)",
    re.IGNORECASE,
)
_OWN = re.compile(
    r"\b(?:we|our group|this study)\s+(?:found|measured|obtained|collected|demonstrated|showed)\b|(?:本研究|我们|本工作|本文)(?:发现|测得|实测|采集|证明|表明)",
    re.IGNORECASE,
)


def _polarity(text):
    """Extract narrow local denials with their original object, not raw 'not' tokens."""
    for clause in re.split(r"[,，;；。!！?\n]|\.(?=\s|$)", text):
        for concept, pat in _PREDICATES.items():
            m = re.search(pat, clause, re.IGNORECASE)
            if not m:
                continue
            before, after = clause[: m.start()], clause[m.end() :]
            if not _NEG.search(before[-19:]):
                continue
            if re.search(r"\bnot (?:only|just)\b|不仅|不只", before, re.IGNORECASE):
                continue
            if re.search(r"\b(?:was|were|are|is)\s+(?:not|never)\s*$", before, re.IGNORECASE):
                obj = re.split(r"\b(?:was|were|are|is)\b", before, flags=re.IGNORECASE)[0]
            elif not after.strip() and re.search(r"未|没有|没", before):
                obj = re.split(r"未|没有|没", before)[0]
            else:
                obj = after
            obj = re.sub(r"^(?:the|a|any|an|our)\s+", "", obj.strip(), flags=re.IGNORECASE)
            obj = re.split(
                r"\b(?:at|in|on|for|during|using|and|or|because|although)\b",
                obj,
                flags=re.IGNORECASE,
            )[0].strip(" .，。")
            if 2 <= len(obj) <= 42 and not re.search(r"\d", obj):
                yield concept, obj


def _positive(clause, obj, concept):
    if _HYP.search(clause) or _NEG.search(clause):
        return False
    expr = re.escape(obj)
    if re.search("[A-Za-z]$", obj):
        expr = r"\b" + expr + r"\b"
    verb = _PREDICATES[concept]
    # Exclude commands recommending a future measurement, general-purpose
    # infinitives and hypothetical statements.
    if re.search(
        r"\b(?:to|must|let us)\s+(?:" + verb + r")|^(?:measure|test|report)\b",
        clause,
        re.IGNORECASE,
    ):
        return False
    return bool(
        re.search(
            r"(?:" + verb + r")\s*(?:(?:the|a|an|our)\s+|了|过)?" + expr, clause, re.IGNORECASE
        )
        or re.search(
            expr + r"\s*(?:(?:was|were|is|are)\s+|(?:已|已经|有|曾被|得到|被))(?:" + verb + r")",
            clause,
            re.IGNORECASE,
        )
    )


def _clauses(text):
    # Preserve '?' as a cue that a question is not an assertion.
    for section in _CLAUSE.split(text):
        for clause in re.split(r"(?<=[?？])", section):
            if clause.strip():
                yield clause.strip()


def _source(ev, rec):
    for cit in rec["sources"]:
        row = ev.lookup(cit)
        if ev.scientific(row) and not cit.get("partial_number"):
            i, j = cit.get("first_span", (0, len(row["text"])))
            yield row, row["text"][i:j]


def _denials(ev, rec, plan):
    keys = set()
    for row, text in _source(ev, rec):
        for concept, obj in _polarity(text):
            keys.add((concept, obj, row["id"]))
            # Accept an authored translation of the same denial tied to
            # this exact negative fact. Do not infer translations from a domain label.
            for name in rec.get("facts", []):
                f = plan.get("facts", {}).get(name, {})
                if (
                    not f
                    or ev.lookup(f)["id"] != row["id"]
                    or not f.get("quote")
                    or obj not in f["quote"]
                ):
                    continue
                for target in listed(f.get("show")):
                    for kind, term in _polarity(target):
                        if concept == kind:
                            keys.add((kind, term, row["id"]))
    return keys


def _check_rows(tag, text, contrasts, denials, provenance, issues, warnings, checked):
    for clause in _clauses(text):
        # Prefer the named object in the assertion itself to a name in a
        # preceding explanatory clause, e.g. “subtract A from B, so A is lower”.
        if not _HYP.search(clause):
            simple_parts = re.split(r"，|,(?!\d)", clause)
            if len(simple_parts) > 1 and any(
                _SIGN.search(part)
                and any(_subject(part, c["subjects"]) is not None for c in contrasts)
                for part in simple_parts
            ):
                for part in simple_parts:
                    _direction(part, contrasts, tag, issues, warnings, checked)
            else:
                _direction(clause, contrasts, tag, issues, warnings, checked)
        if _HYP.search(clause):
            continue
        for simple in re.split(r"[,，]", clause):
            for concept, obj, code in sorted(denials):
                if _positive(simple, obj, concept):
                    issues.append(
                        f"{tag}: {code} denies {concept} of {obj!r}. Review {simple[:100]!r}."
                    )
            if provenance == "own" and (
                _DENY_OWNER.search(simple) or (_PRIOR.search(simple) and not _NEG.search(simple))
            ):
                issues.append(
                    f"{tag}: prior-team attribution conflicts with cited original results. Check {simple[:90]!r}."
                )
            if provenance == "prior" and _OWN.search(simple) and not _NEG.search(simple):
                issues.append(
                    f"{tag}: prior work presented as an original finding. Check {simple[:90]!r}."
                )


def _ownership(rec, plan, ev):
    origin = set()
    for name in rec.get("facts", []):
        f = plan.get("facts", {}).get(name, {})
        owner = str(f.get("owner", "")).lower()
        kind = str(f.get("kind", "")).lower()
        if re.search(
            r"prior|others?|previous|earlier|前人|他人|外部|其他|既往|先前", owner
        ) or kind in ("prior", "prior_work"):
            origin.add("prior")
        elif kind in (
            "result",
            "results",
            "finding",
            "measurement",
            "data",
            "结果",
            "实验结果",
        ):
            origin.add("own")
    if origin == {"own"} and not any(_PRIOR.search(t) for _, t in _source(ev, rec)):
        return "own"
    return "prior" if origin == {"prior"} else "mixed/unknown"


def _summary_text(payload):
    for k, v in (payload or {}).items():
        if k in (
            "main_result",
            "main_conclusion",
            "scientific_summary",
            "method_summary",
            "key_findings",
            "conclusions",
            "key_results",
            "conclusion",
            "key_result",
            "finding",
            "scientific_claim",
        ):
            for item in _strings(v):
                yield k, item


def audit(plan, records, ev, issues, warnings, payload=None):
    """Reconstruct tests from fresh source spans, claims and the native readback."""
    from story import compute

    initial = len(issues)
    comparisons = []
    checks = []
    crops = []
    hypotheses = set()
    origin = set()
    numbers = set()
    for rec, page in zip(records, plan["slides"]):
        n = rec["slide"]
        local = []
        for spec in page.get("calc", []):
            args = []
            for a in spec["args"]:
                code = a.get("id") if isinstance(a, dict) else a
                if isinstance(code, str) and code.startswith("@"):
                    args.append(
                        {
                            **plan["facts"][code[1:]],
                            **(
                                {k: v for k, v in a.items() if k != "id"}
                                if isinstance(a, dict)
                                else {}
                            ),
                        }
                    )
                else:
                    args.append(a)
            c = compute(spec, args, ev)
            c["slide"] = n
            c["subjects"] = _subjects(c, spec, plan)
            c["metric"] = [str(m).strip() for m in listed(spec.get("metric")) if str(m).strip()]
            numbers.add(c["value"])
            numbers.update(key(v) for v in signed_aliases(c, spec, plan, page))
            local.append(c)
            comparisons.append(c)
        for row, s in _source(ev, rec):
            if numeric_context(row, s):
                numbers.update(v for _, v in mentions(s))
        owner = _ownership(rec, plan, ev)
        if owner != "mixed/unknown":
            origin.add(owner)
        denied = _denials(ev, rec, plan)
        hypotheses.update(denied)
        parts = [
            ("visible", rec["rendered_text"]),
            ("notes", rec["actual_notes"]),
            ("claim", rec["claim"]),
        ]
        for j, obj in enumerate(rec["objects"]):
            if obj.get("claim"):
                parts.append((obj["name"], obj["claim"]))
            image = obj.get("image")
            if isinstance(image, dict) and "crop" in image:
                following = rec["objects"][j + 1 : j + 2]
                caption = (
                    following[0]["text"]
                    if following and following[0].get("name", "").lower().startswith("caption")
                    else ""
                )
                crops.append(_crop(ev, obj, caption, rec, issues, warnings))
        for field, text in parts:
            if isinstance(text, str):
                _check_rows(
                    f"p{n} {field}",
                    text,
                    local,
                    denied,
                    owner,
                    issues,
                    warnings,
                    checks,
                )
    owner = next(iter(origin)) if len(origin) == 1 else "mixed/unknown"
    seen = set()
    for section in (plan, plan.get("fields"), payload):
        for name, item in _summary_text(section):
            if (name, item) in seen:
                continue
            seen.add((name, item))
            content = re.sub(r"(?i)(?:\bp(?:age)?\.?\s*\d+\b|第\s*\d+\s*[页頁])", "", item)
            for raw, num in mentions(content):
                if num not in numbers:
                    issues.append(
                        f"{name}: missing cited source or recomputed contrast for {raw!r}. Bind an exact source or correct the summary."
                    )
            _check_rows(name, item, comparisons, hypotheses, owner, issues, warnings, checks)
    issues[initial:] = list(dict.fromkeys(issues[initial:]))
    return dict(
        ordered_comparisons=comparisons,
        directed_clauses=checks,
        negative_source_predicates=sorted(hypotheses),
        crops=crops,
        summary_fields_checked=sorted({n for n, _ in seen}),
        issues=issues[initial:],
        scope="Targeted contradictions only. Independently verify context, translations, null effects and image-only panels.",
    )
