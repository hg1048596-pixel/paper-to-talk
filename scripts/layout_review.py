"""Work-order layout constraints, preserved-note parsing and rendered release checks."""

import re
import unicodedata
from zipfile import ZipFile

from package import NS, readxml


def _fields(obj):
    if obj is True:
        return {"number": True}
    if isinstance(obj, str):
        return {"text": obj}
    return dict(obj) if isinstance(obj, dict) else {}


def _task_constraints(source):
    """Recognize direct, whole-deck commands. Ambiguous scope stays with the reader."""
    if not source:
        return {}
    task = source / "task.md"
    if task.is_symlink() or not task.is_file():
        return {}
    answer = {}
    for sentence in re.split(
        r"[。；！？\n]|(?<=\.)\s+", task.read_text(encoding="utf-8-sig").casefold()
    ):
        if re.search(
            r"except|excluding|optional|example|may |unless|not required|除|可选|例如|示例|无需|允许|建议|仅|封面|title slide|cover page|first slide|第[一二三四五六七八九十0-9]+页",
            sentence,
        ):
            continue
        if re.search(
            r"(?:不要|不得|禁止|不许|不加|不显示)(?:再|在每页|出现|插入|添加|使用|显示|加|任何|动态|自动|幻灯片)*页码|(?:do not|never) (?:display|show|add|insert|include) (?:any |dynamic |automatic )?(?:page |slide )?numbers?|no (?:dynamic |automatic )?(?:page |slide )numbers?",
            sentence,
        ):
            answer["dynamic_slide_numbers"] = False
            continue
        if re.search(
            r"do not|never |禁止|不要|不得|不许|不显示|不加",
            sentence,
        ):
            continue
        if re.search(
            r"每(?:一)?页|逐页|全部页|所有页|全稿|all (?:slides|pages)|every (?:page|slide)|each (?:slide|page)",
            sentence,
        ) and re.search(
            r"(?:动态|自动)(?:幻灯片)?页码|(?:dynamic|automatic) (?:slide |page )?number", sentence
        ):
            answer["dynamic_slide_numbers"] = True
        if re.search(
            r"继承(?:目标)?(?:模板|母版)(?:的)?字号|inherit (?:the )?(?:master|template) (?:font )?sizes",
            sentence,
        ):
            answer["inherit_template_sizes"] = True
        if re.search(
            r"至少|最小|不低于|最多|上限|minim|at least|at most|between|example|[≥≤<>]", sentence
        ):
            continue
        for label, key in (("标题|title", "title_pt"), ("正文|body", "body_pt")):
            if re.search(r"副标题|subtitle", sentence):
                continue
            match = re.search(
                r"(?:"
                + label
                + r")(?:字号|字体)?(?:采用|为|使用|须为|为准|\s+font(?: size)?|\s+(?:must be|at|of))?[\s:：=]*(\d+(?:\.\d+)?)\s*(?:pt(?![a-z])|磅)",
                sentence,
            )
            if match and 0 < float(match.group(1)) < 400:
                answer[key] = float(match.group(1))
    return answer


def apply_layout(plan, order, case, issues, warnings, source=None):
    """Resolve known work-order keys separately from the presentation author's plan."""
    required = {}
    fields = {}

    def assign(dest, key, value):
        if key in dest and dest[key] != value:
            issues.append(
                f"Input documents disagree on {key}. Compare the case and original work order."
            )
        dest[key] = value

    for raw in (_task_constraints(source), case, order):
        for group in (raw, raw.get("constraints"), raw.get("template_constraints")):
            if not isinstance(group, dict):
                continue
            for key in ("title_pt", "body_pt", "inherit_template_sizes"):
                val = group.get(key)
                if (
                    key == "inherit_template_sizes"
                    and isinstance(val, bool)
                    or key.endswith("_pt")
                    and type(val) in (int, float)
                    and 0 < val < 400
                ):
                    assign(required, key, val)
            cfg = _fields(group.get("footer"))
            if group.get("footer") is False:
                cfg["number"] = False
            if "footer_text" in group:
                cfg["text"] = group["footer_text"]
            for key in (
                "dynamic_page_numbers",
                "dynamic_slide_numbers",
                "slide_numbers",
                "page_numbers",
            ):
                if group.get(key) in ("none", "forbidden", "disabled"):
                    cfg["number"] = False
                elif isinstance(group.get(key), bool) or group.get(key) in ("dynamic", "required"):
                    cfg["number"] = group[key] is not False
            for key in ("text", "date", "number"):
                v = cfg.get(key)
                if key != "number" and isinstance(v, str) and v:
                    assign(fields, key, v)
                if key == "number" and isinstance(v, bool):
                    assign(fields, key, v)
    plan["_layout_request"] = {**required, "footer": fields}
    for n, page in enumerate(plan["slides"], 1):
        if page.get("keep") or "patch" in page:
            continue
        local = page.setdefault("style", {})
        for key in ("title_pt", "body_pt"):
            if required.get("inherit_template_sizes"):
                local[key] = None
            elif key in required:
                local[key] = required[key]
        if fields:
            inherited = _fields(page.get("footer", plan.get("footer")))
            if any(k in inherited and inherited[k] != val for k, val in fields.items()):
                warnings.append(f"p{n}: applied work-order footer in place of conflicting plan values.")
            page["footer"] = {**inherited, **fields}


def speech_without_markers(script, seconds, markers, warnings, n):
    """Omit only a self-generated metadata line verified against the cited source list."""
    speech, sep, tail = script.rpartition("\n\n")
    if sep and speech:
        line, _, after = tail.partition("\n")
        tag = re.fullmatch(r"(\d+(?:\.\d+)?) s  \|  (.+)", line)
        if tag and markers and set(tag[2].split(" · ")).issubset(set(markers)):
            if float(tag[1]) != seconds:
                warnings.append(
                    f"p{n}: previous note timing differs from the new slot. Check the original note."
                )
            # The next line may include a quantified caveat. Keep it in scientific checks.
            return (speech + "\n" + after).strip()
    return script


def _norm(s):
    return "".join(c for c in unicodedata.normalize("NFKC", s).casefold() if c.isalnum())


def _speech_check(rec, issues, warnings):
    n, cue = rec["slide"], rec["notes"]
    words = _norm(cue)
    if not words:
        return
    page_words = "".join(
        _norm(obj.get("text", "")) for obj in rec["objects"] if obj["kind"] != "footer"
    )
    copied = words in {_norm(rec["title"]), _norm(rec["rendered_text"]), page_words}
    if copied:
        dest = warnings if rec["notes_preserved"] else issues
        dest.append(
            f"p{n}: speaker notes only repeat the slide. Add a reading cue, an inference "
            "grounded in the source and a link to the next question. Respect protected notes."
        )
    count = len(re.findall(r"[\u3400-\u9fff]", cue)) / 4 + len(re.findall(r"[a-zA-Z0-9]+", cue)) / 2.2
    if rec["seconds"] >= 20 and count < rec["seconds"] * 0.22:
        warnings.append(
            f"p{n}: only about {count:.0f} s of cues in a {rec['seconds']} s slot. "
            "Rehearse and check for missing explanation. Cue cards may be shorter than scripts."
        )


def _check_style(n, req, detail, rec, issues, warnings):
    styles = detail.get("matched_text_styles", {})
    targets = {}
    for obj in rec["objects"]:
        if obj["kind"] != "text" or obj.get("slot") is None:
            continue
        typ = obj["slot"].get("type", "obj")
        if typ not in ("title", "ctrTitle", "obj", "body"):
            continue
        key = "title_pt" if typ in ("title", "ctrTitle") else "body_pt"
        expected = req.get(key)
        strict = expected is not None or req.get("inherit_template_sizes")
        if expected is None:
            expected = obj.get("inherited_pt" if strict else "expected_pt")
        if not expected:
            continue
        sid = str(obj["id"])
        actual = styles.get(sid, {}).get("pdf_pt", [])
        targets[sid] = {"expected_pt": expected, "pdf_pt": actual, "workorder": bool(strict)}
        if not actual:
            if strict:
                warnings.append(f"p{n}: inspect {obj['name']} manually. Unable to map PDF font size.")
        elif any(abs(pt - expected) > max(0.6, expected * 0.025) for pt in actual):
            (issues if strict else warnings).append(
                f"p{n}: {obj['name']} reads {actual} pt vs expected {expected} pt. "
                "Check paragraph overrides, placeholder level and PDF font substitution."
            )
    detail["size_comparison"] = targets


def check_layout(plan, records, exported, pptx, issues, warnings):
    req = plan.get("_layout_request", {})
    fields = req.get("footer", {})
    measured = {p["page"]: p for p in exported.get("inspection", [])}
    with ZipFile(pptx) as package:
        for rec in records:
            n = rec["slide"]
            _speech_check(rec, issues, warnings)
            info = measured.get(n, {})
            _check_style(n, req, info, rec, issues, warnings)
            if "number" in fields:
                slide = readxml(package.read(f"ppt/slides/slide{n}.xml"))
                numbered = any(
                    f.get("type", "").lower() == "slidenum" for f in slide.findall(".//a:fld", NS)
                )
                info["dynamic_slide_number"] = numbered
                if numbered != fields["number"]:
                    issues.append(
                        f"p{n}: native slide-number field differs from work order. "
                        "Select a slide layout with a numbered footer."
                    )
                elif numbered and exported.get("pdf"):
                    visible = [v for v in info.get("running_fields", []) if v["type"] == "sldNum"]
                    if visible and not any(v["found"] for v in visible):
                        issues.append(
                            f"p{n}: slide number not found in its PDF placeholder. "
                            "Check field visibility and numbering."
                        )
                    elif not visible:
                        warnings.append(f"p{n}: verify dynamic number visibility in the preview.")
            for typ, key in (("ftr", "text"), ("dt", "date")):
                if fields.get(key) and any(
                    v["type"] == typ and not v["found"] for v in info.get("running_fields", [])
                ):
                    issues.append(f"p{n}: requested {key} is not visible in its PDF slot.")
