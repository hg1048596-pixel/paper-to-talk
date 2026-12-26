"""Separate work-order evidence from author intentions. Never infer science from task labels."""

import re
from pathlib import Path
from contract import _entries, _measure
from evidence import listed
from package import digest


def rules(src, files, case, order):
    out = []

    def add(rule, value, origin):
        if not any(r["rule"] == rule and r["expected"] == value for r in out):
            out.append(dict(rule=rule, expected=value, origin=origin))

    for group, obj in (("order", order), ("case", case)):
        for path, key, value in _entries(obj):
            origin = group + "." + path
            if key in (
                "language",
                "target_language",
                "output_language",
                "presentation_language",
                "slide_language",
                "语言",
            ):
                if isinstance(value, str):
                    add("language", value, origin)
            if key in (
                "required_sources",
                "must_cite",
                "required_files",
                "required_materials",
                "mandatory_sources",
                "required_paths",
                "required_evidence",
            ):
                for target in listed(value):
                    if isinstance(target, dict):
                        target = target.get("path", target.get("file", target.get("source")))
                    if isinstance(target, str):
                        add("source", target, origin)
            if (
                key in ("full_source_coverage", "cover_all_sources", "require_all_sources")
                and value is True
            ):
                add("all_sources", True, origin)
            if key in (
                "protected_slides",
                "locked_slides",
                "unchanged_slides",
                "preserve_slides",
                "do_not_edit_slides",
            ):
                for page in listed(value):
                    if str(page).isdigit():
                        add("unchanged", int(page), origin)
            if key in ("required_text", "required_verbatim", "must_include_verbatim"):
                for text in listed(value):
                    if isinstance(text, str) and text.strip():
                        add("literal", text, origin)
            if key in ("audience", "target_audience", "mode", "task_mode") and isinstance(
                value, str
            ):
                add("audience" if "audience" in key else "mode", value, origin)
            if not isinstance(value, list):
                for kind, bound, amount in _measure(key, value):
                    if amount:
                        add(kind, [bound, amount], origin)
    # Free text is a review item even when an automatic proxy is available.
    for prefix, obj in (("order", order), ("case", case)):
        for path, key, val in _entries(obj):
            if key in (
                "instructions",
                "requirements",
                "hard_constraints",
                "constraints",
                "guidance",
            ):
                for i, text in enumerate(listed(val)):
                    if isinstance(text, str) and text.strip():
                        add("readback", text, prefix + "." + path + "[" + str(i) + "]")
    for name in files:
        if Path(name).name.lower() != "task.md":
            continue
        text = (src / name).read_text(encoding="utf-8-sig", errors="replace")
        for line in text.splitlines():
            line = line.strip()
            if not line:
                continue
            if not any(r["rule"] == "language" for r in out):
                m = re.search(
                    r"(?:请用|使用|采用|语言[：:]\s*|制作)(简体中文|繁体中文|中文|英文|英语)|(?:slides?|present(?:ation)?|deliver|write)\s+in\s+(Chinese|English)\b",
                    line,
                    re.I,
                )
                if m:
                    add("language", m[1] or m[2], name + " " + line[:150])
            if re.search(
                r"必[须引]|应引用|需引用|请引用|要求引用|must (?:also )?(?:use|cite|include)|引用附录",
                line,
                re.I,
            ) and not re.search(r"不必|无需|可以不|optional|禁止|不得", line, re.I):
                for f in files:
                    if Path(f).name in line and Path(f).suffix.lower() in (
                        ".tsv",
                        ".csv",
                        ".pdf",
                        ".txt",
                        ".xlsx",
                    ):
                        add("source", f, name + " " + line[:150])
            if re.search(
                r"必须|应当|不可|不得|严禁|保留|限制|至少|至多|强制|\b(?:shall|must|preserve|retain|only|required)\b",
                line,
                re.I,
            ):
                add("readback", line[:500], name)
    return out


def assess(spec, rows, coverage, changes, ev, plan, mode, issues, warnings):
    """No claims about satisfying unparsed instructions. Actual content drives evidence."""
    hits = {c["id"] for rec in rows for c in rec["sources"]}
    hits_by_id = {r["id"]: set() for r in coverage}
    for r in rows:
        for c in r["sources"]:
            hits_by_id[c["id"]].add(r["slide"])
    scientific = {
        r["path"]
        for r in ev.by_id.values()
        if ev.scientific(r)
        and r["text"].strip()
        and not r["path"].lower().endswith((".pptx", ".pptm"))
    }
    cited = {c["path"] for rec in rows for c in rec["sources"]}
    lookup = {r["id"]: r for r in coverage}
    visible = "\n".join(p["rendered_text"] for p in rows)
    notes = "\n".join(p["notes"] for p in rows)
    report = []
    for task in spec:
        typ, x = task["rule"], task["expected"]
        actual = None
        passed = None
        if typ in ("slides", "seconds"):
            actual = len(rows) if typ == "slides" else sum(p["seconds"] for p in rows)
            op, value = x
            passed = {
                "exact": abs(actual - value) < 1e-6,
                "max": actual <= value,
                "min": actual >= value,
            }[op]
        elif typ in ("audience", "mode"):
            actual = plan.get(typ, mode if typ == "mode" else "")
            passed = actual == x or str(actual).casefold() == x.casefold()
        elif typ == "language":

            def seen(text, lang):
                if re.search("中文|汉语|漢語|Chinese|^zh(?:[-_].*)?$", lang, re.I):
                    return bool(re.search(r"[\u3400-\u9fff]", text))
                if re.search("英文|英语|English|^en(?:[-_].*)?$", lang, re.I):
                    return bool(re.search(r"\b[A-Za-z]{3,}\b", text))

            actual = {"slide_signal": seen(visible, x), "notes_signal": seen(notes, x)}
            if False in actual.values():
                passed = False
            elif actual["slide_signal"]:
                actual["review"] = "Language signal present. Check translations and mixed labels."
                passed = True
        elif typ == "source":
            ids = set()
            try:
                ids = {ev.lookup(x)["id"]}
            except ValueError:
                pass
            if ids:
                for k in ids:
                    lookup[k]["required"] = True
                actual = sorted(ids & hits)
                passed = bool(actual)
            else:
                paths = [p for p in ev.inventory["files"] if p == x or Path(p).name == x]
                if len(paths) == 1:
                    actual = sorted(
                        set(
                            n
                            for c in coverage
                            if c["path"] == paths[0]
                            for n in hits_by_id[c["id"]]
                        )
                    )
                    passed = bool(actual)
                elif re.search(r"\.[a-z0-9]{2,5}$|::", x, re.I):
                    actual = "Missing or ambiguous file/locator"
                    passed = False
                else:
                    warnings.append("Match named source to raw material manually: " + x)
        elif typ == "all_sources":
            missing = sorted(scientific - cited)
            actual = {"missing_files": missing, "uncited_by_file": {}}
            for c in coverage:
                if c["path"] not in scientific:
                    continue
                if not hits_by_id[c["id"]]:
                    m = actual["uncited_by_file"]
                    m[c["path"]] = m.get(c["path"], 0) + 1
                if c["path"] in missing:
                    c["required"] = True
            passed = not missing
            if actual["uncited_by_file"]:
                warnings.append(
                    "Check scope of full coverage against unmapped rows: "
                    + str(actual["uncited_by_file"])
                )
        elif typ == "unchanged":
            match = next((c for c in changes if c["original_slide"] == x), None)
            actual = bool(
                match
                and match["destination"] == [x]
                and not match["notes_diff"]
                and match["after_sha256"] == [match["before_sha256"]]
            )
            passed = actual
        elif typ == "literal":
            actual = [r["slide"] for r in rows if x in r["rendered_text"]]
            passed = bool(actual)
        if passed is False:
            issues.append(f"Input {task['origin']} requires {typ}={x}. Read back {actual}.")
        report.append(
            {
                **task,
                "actual": actual,
                "state": "review" if passed is None else ("pass" if passed else "fail"),
            }
        )
    return report


def check_paths(payload, root):
    """Check named artifact fields against the actual output. Don't treat citation paths as artifacts."""
    errors = []

    def visit(container, prefix):
        if not isinstance(container, dict):
            return
        for k, v in container.items():
            if k in ("artifacts", "outputs", "deliverables", "files") and isinstance(v, dict):
                visit(v, prefix + k + ".")
            if not isinstance(v, str):
                continue
            key = k.lower()
            if key in (
                "input_path",
                "source_path",
                "paper_path",
                "template_path",
                "original_path",
            ):
                continue
            if not (
                key.endswith(("_path", "_file"))
                or key
                in (
                    "pptx",
                    "pdf",
                    "editable_source",
                    "export_artifact",
                    "presentation",
                    "notes_file",
                    "deck",
                )
                or prefix
                and re.search(r"\.(?:md|pdf|pptx|json|png|txt)$", v, re.I)
            ):
                continue
            name = v.removeprefix("/app/output/")
            p = root / name
            if (
                Path(name).is_absolute()
                or root.resolve() not in p.resolve().parents
                or p.is_symlink()
                or not p.is_file()
                or not p.stat().st_size
            ):
                errors.append(f"Missing or unsafe output for {prefix + k}: {v}")
                continue
            suffix = p.suffix.lower()
            if ("pptx" in key or "deck" in key or key == "editable_source") and suffix != ".pptx":
                errors.append(f"Expected an editable presentation for {prefix + k}")
            if suffix in (".pdf", ".pptx"):
                target = root / ("presentation" + suffix)
                if not target.is_file() or digest(p.read_bytes()) != digest(target.read_bytes()):
                    errors.append(f"Output differs from verified presentation: {prefix + k}")

    visit(payload, "")
    return errors
