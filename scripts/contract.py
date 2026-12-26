"""Read-only checks of common output contracts and work orders. No remote references."""

from __future__ import annotations

import math
import re


def _fields(value):
    """Yield field names and their declarations from shorthand maps or checklists."""
    if isinstance(value, dict):
        yield from value.items()
    elif isinstance(value, list):
        for entry in value:
            if isinstance(entry, str):
                yield entry, {}
            elif isinstance(entry, dict):
                for key in ("name", "field", "key", "field_name"):
                    if isinstance(entry.get(key), str):
                        yield entry[key], entry
                        break


def _object(spec, root=False):
    """Separate required fields from declarations, which need not be mandatory."""
    if isinstance(spec, list):
        spec = {"fields": spec}
    if not isinstance(spec, dict):
        return [], {}
    mandatory = ("required_fields", "required_keys", "required_root_fields", "required")
    form = (*mandatory, "fields", "root_fields", "properties")
    keywords = (
        *form,
        "optional_fields",
        "$schema",
        "$ref",
        "$defs",
        "type",
        "allOf",
        "oneOf",
        "anyOf",
        "enum",
        "const",
        "additionalProperties",
        "minProperties",
        "maxProperties",
    )
    if root and not any(k in spec for k in keywords):
        spec = {"fields": spec}
    explicit = any(isinstance(spec.get(k), (list, dict)) for k in mandatory)
    needed, props = [], {}
    for key in (*form, "optional_fields"):
        for name, rule in _fields(spec.get(key)):
            if not isinstance(name, str) or not name:
                continue
            decl = rule if isinstance(rule, dict) else {}
            optional = decl.get("optional") is True or decl.get("required") is False
            must = key in mandatory or (key in ("fields", "root_fields") and not explicit)
            if key != "properties" and not optional and (must or decl.get("required") is True):
                needed.append(name)
            if rule or name not in props or key == "properties":
                props[name] = rule
    return list(dict.fromkeys(needed)), props


def _resolve(spec, document):
    """Resolve only same-document JSON pointers. Never access URLs or local files."""
    ref = spec.get("$ref")
    if not isinstance(ref, str) or not ref.startswith("#/"):
        return None
    obj = document
    for part in ref[2:].split("/"):
        if not isinstance(obj, dict):
            return None
        obj = obj.get(part.replace("~1", "/").replace("~0", "~"))
    return obj


def contract_fields(contract) -> list[str]:
    """Return required root names. In a JSON Schema, properties alone are optional."""

    def collect(spec, seen):
        if id(spec) in seen:
            return []
        keys, _ = _object(spec, root=True)
        if isinstance(spec, dict):
            seen = seen | {id(spec)}
            if "$ref" in spec:
                keys.extend(collect(_resolve(spec, contract), seen))
            if isinstance(spec.get("allOf"), list):
                for child in spec["allOf"]:
                    keys.extend(collect(child, seen))
        return keys

    return list(dict.fromkeys(collect(contract, set())))


def _number(x):
    return type(x) is int or (type(x) is float and math.isfinite(x))


def _kind(x):
    if _number(x):
        return "integer" if type(x) is int or x.is_integer() else "number"
    return {dict: "object", list: "array", bool: "boolean", str: "string", type(None): "null"}.get(
        type(x), "unknown"
    )


def _equal(a, b):
    if _number(a) and _number(b):
        return a == b
    if type(a) is not type(b):
        return False
    if isinstance(a, list):
        return len(a) == len(b) and all(_equal(x, y) for x, y in zip(a, b))
    if isinstance(a, dict):
        return a.keys() == b.keys() and all(_equal(a[k], b[k]) for k in a)
    return a == b


def validate_contract(contract, result) -> list[str]:
    """Check declarations without changing the output. This is a JSON Schema subset."""

    def check(spec, obj, path, active):
        if spec is False:
            return [f"{path}: forbidden by output contract"]
        if isinstance(spec, str):
            spec = {"type": spec}
        if isinstance(spec, list):
            spec = {"fields": spec}
        if not isinstance(spec, dict):
            return []
        pair = (id(spec), id(obj))
        if pair in active:
            return []
        active = active | {pair}
        errors = []
        if "$ref" in spec:
            target = _resolve(spec, contract)
            if target is None:
                errors.append(f"{path}: unresolved contract reference {spec['$ref']!r}, check manually")
            else:
                errors.extend(check(target, obj, path, active))
        if obj is None and spec.get("nullable") is True:
            return errors
        choices = spec.get("type")
        choices = choices if isinstance(choices, list) else [choices]
        aliases = {
            "str": "string",
            "dict": "object",
            "list": "array",
            "bool": "boolean",
            "int": "integer",
            "float": "number",
        }
        kinds = [aliases.get(k, k) for k in choices if isinstance(k, str)]
        actual = _kind(obj)
        known = all(
            k in ("array", "object", "integer", "number", "boolean", "string", "null") for k in kinds
        )
        if kinds and known and actual not in kinds and not (actual == "integer" and "number" in kinds):
            return errors + [f"{path}: expected {' or '.join(kinds)}, got {actual}"]
        if isinstance(spec.get("enum"), list) and not any(_equal(obj, v) for v in spec["enum"]):
            errors.append(f"{path}: expected a value in {str(spec['enum'])[:220]}")
        if "const" in spec and not _equal(obj, spec["const"]):
            errors.append(f"{path}: expected {str(spec['const'])[:120]}")
        for op in ("allOf", "anyOf", "oneOf"):
            if not isinstance(spec.get(op), list):
                continue
            branches = [check(s, obj, path, active) for s in spec[op]]
            if op == "allOf":
                errors.extend(e for b in branches for e in b)
            elif not any(not b for b in branches):
                errors.append(f"{path}: no {op} match. " + " / ".join(b[0] for b in branches)[:300])
            elif op == "oneOf" and branches.count([]) > 1:
                errors.append(f"{path}: matches multiple oneOf alternatives. Check original schema.")
        if isinstance(obj, dict):
            required, props = _object(spec, root=path == "$")
            errors.extend(f"{path}.{k}: required field missing" for k in required if k not in obj)
            for k, child in obj.items():
                rule = props.get(
                    k, True if "patternProperties" in spec else spec.get("additionalProperties", True)
                )
                if rule is not True:
                    errors.extend(check(rule, child, path + "." + k, active))
        if isinstance(obj, list) and isinstance(spec.get("items"), (dict, bool, str)):
            for i, child in enumerate(obj):
                errors.extend(check(spec["items"], child, f"{path}[{i}]", active))
                if len(errors) > 50:
                    break
        if isinstance(obj, (dict, list, str)):
            label = {list: "Items", str: "Length", dict: "Properties"}[type(obj)]
            metric, lower, upper = len(obj), "min" + label, "max" + label
        elif _number(obj):
            metric, lower, upper = obj, "minimum", "maximum"
        else:
            return errors
        for bound, sign in ((lower, 1), (upper, -1)):
            limit = spec.get(bound)
            if _number(limit) and sign * metric < sign * limit:
                errors.append(f"{path}: {bound} is {limit}, got {metric}")
        return errors

    messages = list(dict.fromkeys(check(contract, result, "$", set())))
    return (
        messages
        if len(messages) <= 50
        else messages[:50] + ["More contract errors. Check the original schema."]
    )


def _key(key):
    return re.sub(r"[\s\-]+", "_", re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", key)).casefold()


# Only descend into work-order containers. Values on example pages, input files,
# old decks, individual slides and scoring rubrics are not global constraints.
_GROUPS = {
    "task",
    "target",
    "requirements",
    "constraints",
    "presentation",
    "presentation_constraints",
    "presentation_requirements",
    "global_constraints",
    "deck",
    "deck_requirements",
    "delivery",
    "deliverables",
    "output",
    "output_requirements",
    "timing",
    "brief",
    "settings",
    "parameters",
    "limits",
    "hard_constraints",
    "specification",
    "specs",
    "workorder",
    "work_order",
}


def _entries(order, prefix=""):
    if isinstance(order, dict):
        for raw, value in order.items():
            yield prefix + raw, _key(raw), value
        for raw, value in order.items():
            if _key(raw) in _GROUPS:
                yield from _entries(value, prefix + raw + ".")


def _text(v):
    return " ".join(v.split()) if isinstance(v, str) else ""


def get_mode(order, plan):
    for _, k, value in _entries(order):
        if k in ("mode", "task_mode", "operation_mode", "presentation_mode", "operation") and _text(value):
            return value
    return plan.get("mode", "")


_AMOUNT = re.compile(
    r"\s*(?:(<=|>=|≤|≥|最多|至多|不得超过|不超过|至少|exactly|at most|at least|max|min)\s*)?"
    r"(\d+(?:\.\d+)?)\s*(slides?|pages?|页|张|minutes?|mins?|m|分钟|分|seconds?|secs?|s|秒)?\s*",
    re.IGNORECASE,
)


def _measure(name, raw, unit=None, bound="exact"):
    """Emit (kind, bound, value) in slides or seconds. Avoid guessing unlabeled time."""
    key = _key(name)
    if key.startswith(("max_", "maximum_")) or "_limit" in key:
        bound = "max"
    elif key.startswith(("min_", "minimum_")):
        bound = "min"
    core = re.sub(r"^(max|maximum|min|minimum|target|total|required|exact|fixed|requested|n)_", "", key)
    core = core.replace("_limit", "")
    if core in (
        "slide_count",
        "slides",
        "number_of_slides",
        "slide_total",
        "total_slides",
        "slides_count",
    ):
        kind = "slides"
    elif re.fullmatch(
        r"(?:(?:duration|talk|presentation|talk_duration|presentation_duration|time|time_budget|talk_time|total_time|duration_budget)_)?(?:seconds?|secs?|minutes?|mins?)",
        core,
    ) or core in (
        "duration",
        "time",
        "time_budget",
        "talk_time",
        "talk_duration",
        "presentation_duration",
    ):
        kind = "seconds"
        if core.endswith(("minutes", "minute", "min", "mins")):
            unit = "min"
        elif core.endswith(("seconds", "second", "sec", "secs")):
            unit = "s"
    else:
        return
    if isinstance(raw, dict):
        got = False
        for field, item in raw.items():
            sub = _key(field)
            unit2 = raw.get("unit", raw.get("units", unit))
            if sub in (
                "exact",
                "required",
                "total",
                "count",
                "value",
                "target",
                "max",
                "maximum",
                "min",
                "minimum",
                "limit",
            ):
                b = {
                    "max": "max",
                    "maximum": "max",
                    "limit": "max",
                    "min": "min",
                    "minimum": "min",
                }.get(sub, bound)
                yield from _measure(name, item, unit2, b)
                got = True
            elif kind == "seconds" and sub.endswith(("seconds", "minutes", "secs", "mins")):
                yield from _measure(sub, item, unit2, bound)
                got = True
        if not got:
            yield kind, bound, None
        return
    match = _AMOUNT.fullmatch(str(raw))
    if not match:
        yield kind, bound, None
        return
    prefix, number, suffix = match.groups()
    if prefix:
        prefix = prefix.casefold()
        bound = (
            "exact"
            if prefix == "exactly"
            else "min"
            if prefix in (">=", "≥", "至少", "at least", "min")
            else "max"
        )
    unit = _text(suffix or unit).casefold()
    factor = None
    if kind == "slides" and unit in ("", "slide", "slides", "page", "pages", "页", "张"):
        factor = 1
    elif kind == "seconds":
        if unit in ("min", "mins", "minute", "minutes", "m", "分钟", "分"):
            factor = 60
        elif unit in ("s", "sec", "secs", "second", "seconds", "秒"):
            factor = 1
    yield kind, bound, float(number) * factor if factor else None


def constraints(order, plan):
    """Check the declared plan against global requirements. The builder checks actual sums."""
    issues, warnings = [], []
    mode = get_mode(order, plan)
    if not _text(mode) or not plan.get("audience"):
        issues.append("State actual mode and audience from the work order")
    if _text(plan.get("mode", mode)).casefold() != _text(mode).casefold():
        issues.append("Mode differs from original work order: " + str(mode))
    for path, key, raw in _entries(order):
        if key in ("audience", "target_audience"):
            if _text(raw) and _text(raw) != _text(plan.get("audience")):
                issues.append("Use the exact audience from " + path + " in the work order.")
            elif raw and not _text(raw) and raw != plan.get("audience"):
                warnings.append("Check structured audience manually: " + path)
        if isinstance(raw, list):
            continue
        for kind, bound, expected in _measure(key, raw):
            if expected is None:
                warnings.append("Read and check " + path + " manually. Verify units and scope.")
                continue
            actual = plan.get("count" if kind == "slides" else "seconds")
            if not _number(actual):
                issues.append(f"Give a finite numeric plan value for {kind}.")
            elif (
                (bound == "exact" and abs(actual - expected) > 1e-6)
                or (bound == "max" and actual > expected + 1e-6)
                or (bound == "min" and actual < expected - 1e-6)
            ):
                issues.append(
                    f"{path} differs from work order. Expected {bound} {expected:g} {kind}, got {actual}."
                )
    return list(dict.fromkeys(issues)), list(dict.fromkeys(warnings))


def project(contract, result, aliases, plan, issues):
    """Route real builder outputs to named fields. Keep a full independent record on disk."""
    required, props = _object(contract, root=True)
    required = contract_fields(contract)
    mapping = plan.get("deliver", {})
    for name in required:
        if name not in result and name not in mapping:
            result[name] = aliases.get(name)
            if name not in aliases:
                issues.append(
                    "Unfulfilled contract field: " + name + ". Supply fields or deliver in plan."
                )
    full = dict(result)
    lookup = {**aliases, **full}
    data = dict(full)
    for name, original in mapping.items():
        if name in {"case_id", "status", "exceptions"}:
            issues.append("Cannot override run identity/status: " + name)
            continue
        if original not in lookup:
            issues.append("Unknown delivery source field: " + str(original))
            data[name] = None
        else:
            data[name] = lookup[original]
    # Only close the root if the original JSON Schema explicitly requests it.
    if isinstance(contract, dict) and contract.get("additionalProperties") is False:
        data = {k: v for k, v in data.items() if k in props or k in required or k == "case_id"}

    def sync():
        full["status"] = "partial" if issues else "ok"
        if "status" in data:
            data["status"] = full["status"]

    sync()
    extra = validate_contract(contract, data)
    if extra:
        issues.extend(extra)
        sync()
    return full, data
