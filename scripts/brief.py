"""Index local files and expose a compact, fact-free plan skeleton."""

import argparse
from pathlib import Path

from contract import _entries, _measure, contract_fields, get_mode
from evidence import read, write
from inspect_case import index
from pages import resolve_layout


def pick(files, name):
    matches = [p for p in files if Path(p).name.lower() == name]
    return matches[0] if len(matches) == 1 else None


def summarize(src, work):
    inv = index(src, work)
    files = inv["files"]
    casefile = pick(files, "case.json")
    workorder = pick(files, "slide-workorder.json")
    case = read(src / casefile) if casefile else {}
    order = read(src / workorder) if workorder else case
    print(
        "case_id",
        case.get("case_id"),
        "required fields",
        contract_fields(case.get("output_contract", [])),
    )
    print("Check the original contract, files, work order and task.md including free-text constraints.")
    templates = [k for k, v in files.items() if v.get("layouts")]
    template = pick(files, "target-template.pptx") or (templates[0] if len(templates) == 1 else None)
    start = pick(files, "starting-deck.pptx")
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
                " ".join(str(x["idx"]) + "=" + x["type"] + str(x.get("box_pt")) for x in l["slots"]),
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
    if start:
        pre["start"] = start
    if layouts and number and number <= 100:
        for i in range(number):
            budget = (seconds // number + int(i < seconds % number)) if seconds else None
            page = dict(
                role="",
                title="",
                layout=Path(resolve_layout(layouts, None, 1)["part"]).name,
                seconds=budget,
                refs=[],
                body=[],
                notes="",
            )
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
