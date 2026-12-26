"""Resolve input-declared files without allowing off-tree reads, and report missing outputs."""

from pathlib import Path
from contract import _object, _entries, contract_fields, validate_contract
from evidence import read


def resolve(files, name, parent=None):
    if not isinstance(name, str) or not name:
        return None
    if name in files:
        return name
    given = Path(name)
    if given.is_absolute() or ".." in given.parts or "\\" in name:
        raise ValueError("Use an input-relative path for " + name)
    if parent:
        sibling = (Path(parent).parent / given).as_posix()
        if sibling in files:
            return sibling
    matches = [k for k in files if Path(k).name.lower() == name.lower()]
    if len(matches) > 1:
        raise ValueError("Ambiguous input path. Give the full relative path for " + name)
    return matches[0] if matches else None


def context(src, files, case, plan=None):
    fields = plan or {}
    candidates = [
        case.get(k)
        for k in (
            "order",
            "workorder",
            "slide_workorder",
            "work_order",
            "order_path",
            "workorder_path",
        )
    ]
    link = next(
        (c for c in candidates if isinstance(c, str) and c.lower().endswith(".json")), None
    )
    direct = next((c for c in candidates if isinstance(c, dict)), None)
    name = fields.get("workorder") or link
    if name:
        wo = resolve(files, name)
        if not wo or (link and resolve(files, link) != wo):
            raise ValueError("Unresolved or inconsistent input work order " + str(name))
    else:
        wo = next(
            (
                p
                for p in (
                    resolve(files, s)
                    for s in (
                        "slide-workorder.json",
                        "workorder.json",
                        "work-order.json",
                        "order.json",
                    )
                )
                if p
            ),
            None,
        )
    order = read(src / wo) if wo else (direct or case)
    if not isinstance(order, dict):
        raise ValueError("Work order must be an object")

    def asset(explicit, keys, alternatives):
        pointer = next(
            (
                v
                for obj in (order, case)
                for _, k, v in _entries(obj)
                if k in keys and isinstance(v, str) and v.lower().endswith(".pptx")
            ),
            None,
        )
        if explicit or pointer:
            v = resolve(files, explicit or pointer, wo)
            if not v or (pointer and resolve(files, pointer, wo) != v):
                raise ValueError(
                    "Unresolved or conflicting " + keys[0] + " file " + str(explicit or pointer)
                )
            return v
        return next((v for v in (resolve(files, f) for f in alternatives) if v), None)

    target = asset(
        fields.get("template"),
        ("template", "template_path", "target_template"),
        ("target-template.pptx", "template.pptx"),
    )
    start = asset(
        fields.get("start"),
        ("starting_deck", "start", "source_deck", "original_deck"),
        ("starting-deck.pptx", "start.pptx", "original.pptx", "source-deck.pptx"),
    )
    return wo, order, target, start


def failure_payload(case, run_id, error):
    """Do not create empty placeholder artifacts. Make incompatibilities explicit."""
    contract = case.get("output_contract", [])
    needed = contract_fields(contract)
    _, props = _object(contract, root=True)
    field = props.get("status")
    choices = field.get("enum", []) if isinstance(field, dict) else []
    status = (
        "failed"
        if ("failed" in choices or isinstance(field, str) and "failed" in field)
        else "partial"
    )
    status_desc = "Build failed before verified delivery. No current presentation or export."
    err = str(error)
    known = dict(
        case_id=case.get("case_id"),
        run_id=run_id,
        status=status,
        sources=[],
        main_result=None,
        uncertainty=[status_desc],
        exceptions=[err],
        change_log=[],
        changes=[],
        speaker_notes=[],
        slide_notes=[],
        previews=[],
        slides=[],
        timing=[],
        content_map=[],
        page_evidence=[],
        evidence_map=[],
        compliance_checks={"performed": False, "issues": [err]},
        editable_source=None,
        export_artifact=None,
    )

    def missing(field, depth=0):
        if depth >= 6:
            return None
        if isinstance(field, list):
            return []
        if not isinstance(field, dict):
            return None
        typ = field.get("type")
        if field.get("nullable") or isinstance(typ, list) and "null" in typ:
            return None
        if typ == "array":
            return []
        if typ == "object" or "properties" in field:
            req, names = _object(field, root=False)
            return {k: missing(names.get(k), depth + 1) for k in req}
        if "type" not in field and field and not any(k.startswith("$") for k in field):
            return {k: missing(v, depth + 1) for k, v in field.items()}
        return None

    result = {k: known[k] if k in known else missing(props.get(k)) for k in needed}
    closed = isinstance(contract, dict) and contract.get("additionalProperties") is False
    for key in (
        "case_id",
        "run_id",
        "status",
        "exceptions",
        "uncertainty",
        "sources",
        "main_result",
        "change_log",
    ):
        if not closed or key in props:
            result.setdefault(key, known[key])
    unmet = validate_contract(contract, result)
    errors = [err, status_desc, *unmet]
    for k in needed:
        if result.get(k) is None and k not in ("main_result",):
            errors.append(k + " unavailable for this build.")
    if isinstance(result.get("exceptions"), list):
        result["exceptions"] = list(dict.fromkeys(errors))
    return result, list(dict.fromkeys(errors))
