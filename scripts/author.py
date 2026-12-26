"""A short, reproducible index of exact material lines and an optional plan shorthand."""

from copy import deepcopy
from evidence import listed
from package import digest
import re


def lines(ev):
    out = {}
    for r in ev.by_id.values():
        if not ev.scientific(r):
            continue
        for line in r["text"].splitlines():
            if not line.strip():
                continue
            key = "L" + digest((r["id"] + "\n" + line.strip()).encode())[:10]
            out[key] = dict(id=r["id"], quote=line.strip())
    return out


def make_sources(ev, work):
    data = lines(ev)
    with (work / "lines.tsv").open("w", encoding="utf-8") as f:
        for name, ref in data.items():
            row = ev.lookup(ref)
            f.write(
                name
                + "\t"
                + row["path"]
                + "::"
                + row["locator"]
                + "\t"
                + ref["quote"].replace("\t", " ")
                + "\n"
            )
    return len(data)


def expand(raw, ev):
    plan = deepcopy(raw)
    facts = plan.setdefault("facts", {})
    mapping = None

    def get(key):
        nonlocal mapping
        if mapping is None:
            mapping = lines(ev)
        if key not in mapping:
            raise ValueError(
                "Unresolved source line " + key + ". Re-read lines.tsv for the current input."
            )
        return mapping[key].copy()

    for name, record in list(facts.items()):
        if isinstance(record, str):
            facts[name] = get(record)
        elif "line" in record:
            key = record.pop("line")
            if "quote" in record or "id" in record:
                raise ValueError("Choose one line id or an explicit id and quote for " + name)
            record.update(get(key))

    def resolve(ref):
        if isinstance(ref, str) and re.fullmatch(r"L[0-9a-f]{10}", ref):
            if ref in facts and any(facts[ref].get(k) != v for k, v in get(ref).items()):
                raise ValueError("Conflicting line alias " + ref)
            facts.setdefault(ref, get(ref))
            return "@" + ref
        return ref

    for p in plan["slides"]:
        for row in (p, p.get("title_style", {}), *p.get("blocks", []), *p.get("extras", [])):
            if "refs" in row:
                row["refs"] = [resolve(ref) for ref in listed(row["refs"])]
            for field in ("cell_refs", "unit_refs"):
                if field in row:
                    row[field] = {k: resolve(v) for k, v in row[field].items()}
            if "unit_ref" in row:
                row["unit_ref"] = resolve(row["unit_ref"])
        for c in p.get("calc", []):
            c["args"] = [resolve(v) for v in c["args"]]
    return plan


def brief_review(records, narrative, ledger, issues, warnings, unbound):
    rows = []
    for r, p in zip(records, narrative["slides"]):
        rows.append(
            dict(
                page=r["slide"],
                title=r["title"],
                role=r["role"],
                seconds=r["seconds"],
                cue_estimate=p["cue_seconds_estimate"],
                sources=list(
                    dict.fromkeys(c["path"] + "::" + c["locator"] for c in r["sources"])
                ),
                qualification=r.get("uncertainty") or None,
            )
        )
    return dict(
        fix=issues,
        numbers=unbound,
        review=list(dict.fromkeys(warnings)),
        input_review=[e for e in ledger if e["state"] == "review"],
        read_titles_and_verify_originals=rows,
        complete_record=["requirements.json", "content_map.json", "story.json", "checks.json"],
    )
