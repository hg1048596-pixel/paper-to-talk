"""Index local files and expose a compact, fact-free plan skeleton."""

import argparse
from pathlib import Path

from case_io import context
from contract import _entries, _measure, contract_fields, get_mode
from evidence import read, write, Evidence
from requirements import rules
from author import make_sources
from inspect_case import index
from pages import resolve_layout


def pick(files, name):
    matches = [p for p in files if Path(p).name.lower() == name]
    return matches[0] if len(matches) == 1 else None


def summarize(src, work):
    inv = index(src, work)
    files = inv["files"]
    casefile = pick(files, "case.json")
    case = read(src / casefile) if casefile else {}
    workorder, order, template, start = context(src, files, case)
    ev = Evidence(src, work, inv)
    ev.metadata.update(v for v in [workorder, template] if v)
    spec = rules(src, files, case, order)
    write(work / "requirements.json", spec)
    print("Input checks", [(r["rule"], r["expected"]) for r in spec if r["rule"] != "readback"])
    print("Read all requests, including free text in work/requirements.json.")
    print("Exact source lines in work/lines.tsv:", make_sources(ev, work))
    print(
        "case_id",
        case.get("case_id"),
        "required fields",
        contract_fields(case.get("output_contract", [])),
    )
    print(
        "Check the original contract, files, work order and task.md including free-text constraints."
    )
    templates = [k for k, v in files.items() if v.get("layouts")]
    if not template and len(templates) == 1:
        template = templates[0]
    if not template and len(templates) == 2 and start:
        template = next(x for x in templates if x != start)
    if (
        not template
        and start
        and get_mode(order, {}).lower() in ("edit", "revise", "编辑", "修订")
    ):
        template = start
    print("File, indexed rows, slides if applicable")
    for k, v in files.items():
        print(k, v["rows"], len(v["slides"]) if "slides" in v else "")
    for warning in inv["warnings"]:
        print("REVIEW", warning)
    layouts = files.get(template, {}).get("layouts", [])
    if layouts:
        print("Template candidate", template, files[template].get("size_pt"), "pt")
        for l in layouts:
            print(
                Path(l["part"]).name,
                l["name"],
                " ".join(
                    str(x["idx"]) + "=" + x["type"] + str(x.get("box_pt")) for x in l["slots"]
                ),
            )
    audience = []
    limits = {"seconds": set(), "slides": set()}
    for path, k, raw in _entries(order):
        if k in ("audience", "target_audience") and raw and raw not in audience:
            audience.append(raw)
        if not isinstance(raw, list):
            for kind, bound, amount in _measure(k, raw):
                print("Check", path, kind, bound, amount)
                if amount and bound == "exact" and amount.is_integer():
                    limits[kind].add(int(amount))
    number, seconds = [
        next(iter(limits[k])) if len(limits[k]) == 1 else None for k in ("slides", "seconds")
    ]
    pre = dict(
        case_id=case.get("case_id"),
        mode=get_mode(order, {}),
        audience=audience[0] if len(audience) == 1 else None,
        count=number,
        seconds=seconds,
        template=template,
        facts={},
        slides=[],
        fields={},
        exceptions=[],
    )
    if workorder:
        pre["workorder"] = workorder
    if start:
        pre["start"] = start
    edit = pre["mode"].lower() in ("edit", "revise", "编辑", "修订") and start
    if not number and edit:
        number = len(files[start].get("slides", []))
        pre["count"] = number
    if not number:
        cap = [
            r["expected"][1] for r in spec if r["rule"] == "slides" and r["expected"][0] == "max"
        ]
        if cap:
            number = pre["count"] = int(min(cap))
    if not seconds:
        cap = [
            r["expected"][1] for r in spec if r["rule"] == "seconds" and r["expected"][0] == "max"
        ]
        if cap:
            seconds = pre["seconds"] = int(min(cap))
            pre["time_limit_only"] = True
    if layouts and number and number <= 100:
        roles = ["question", "method"] + ["result"] * max(0, number - 3) + ["scope"]
        if number <= 3:
            roles = {
                1: ["question, evidence and scope"],
                2: ["question and method", "result and scope"],
                3: ["question and method", "result", "scope"],
            }[number]
        weights = [
            1 if edit else 1.6 if "result" in x else 1.15 if "method" in x else 1 for x in roles
        ]

        def end(i):
            return round(seconds * sum(weights[:i]) / sum(weights))

        for i in range(number):
            budget = end(i + 1) - end(i) if seconds else None
            page = dict(
                role=roles[i],
                title="",
                layout=Path(resolve_layout(layouts, None, 1)["part"]).name,
                seconds=budget,
                refs=[],
                body=[],
                notes="",
            )
            if edit:
                page.update({"from": i + 1, "reason": "", "keep": True})
                for k in ("notes", "layout", "body"):
                    page.pop(k)
            pre["slides"].append(page)
    write(work / "skeleton.json", pre)
    print(
        "skeleton.json is an unfilled draft. Verify candidate paths, titles, content, timing and layouts before use."
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--input", type=Path, default=Path("/input"))
    p.add_argument("--work", type=Path, default=Path("/app/work"))
    args = p.parse_args()
    summarize(args.input, args.work)
