"""Read-only delivery audit. No state from the build process is reused."""

import argparse
import json
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

import science_guard, requirements
from case_io import context
from contract import validate_contract
from evidence import Evidence, read
from inspect_case import index
from package import Package, digest, notes_body, readxml, text_of


def verify(source, out, work, historical=False, current=None):
    errors = []

    def check(condition, message):
        if not condition:
            errors.append(message)

    def file(root, name):
        path = root / name
        if path.is_symlink() or root.resolve() not in path.resolve().parents:
            raise ValueError(f"Unsafe relative path {name!r}")
        return path

    run = read(out / "run.json")
    if run.get("status") == "failed":
        print("Current build failed:", run.get("issues"), file=sys.stderr)
        return 2
    if not historical and (work / "build-error.json").is_file():
        check(
            read(work / "build-error.json").get("run_id") == run.get("run_id"),
            "Unresolved build error. Rebuild the current plan.",
        )
    for path, expected in run["files"].items():
        target = file(out, path)
        check(
            target.is_file() and digest(target.read_bytes()) == expected,
            "Missing or changed file " + path,
        )
    ver = read(out / "version.json")
    check(run.get("run_id") == ver.get("run_id"), "Version belongs to a different build")
    path = current or work / "plan.json"
    if not historical and (current or path.exists()):
        check(
            path.is_file() and digest(path.read_bytes()) == ver["plan_sha256"],
            "Work plan changed. Rebuild before delivery.",
        )
    plan = read(out / "plan.json")
    case_names = [k for k in ver["input_sha256"] if Path(k).name.lower() == "case.json"]
    name = plan.get("case") or (case_names[0] if len(case_names) == 1 else None)
    if not name:
        raise ValueError("Identify actual case.json with plan.case")
    case = read(file(source, name))
    payload = read(out / "result.json")
    check(case["case_id"] == run["case_id"] == payload["case_id"], "Case identity mismatch")
    errors.extend(requirements.check_paths(payload, out))
    errors.extend(validate_contract(case.get("output_contract", []), payload))
    if "status" in payload:
        check(payload["status"] == run["status"], "Status changed after build")
    checks = read(out / "checks.json")
    check(not checks["issues"] or run["status"] != "ok", "Unresolved errors with ok status")
    check(checks["issues"] == run["issues"], "Issues differ from run record")
    rows = read(out / "content_map.json")
    check(len(rows) == plan["count"], "Count differs from plan")
    check(
        sum(r["seconds"] for r in rows) == checks["planned_seconds"], "Timing differs from plan"
    )
    pptx = out / "presentation.pptx"
    check(
        digest(pptx.read_bytes()) == run["sha256"] == ver["sha256"], "Source presentation changed"
    )
    deck = Package(pptx)
    master = Package(file(source, checks["template"]))
    for path, h in master.frozen.items():
        check(deck.frozen.get(path) == h, "Template part differs: " + path)
    check(len(deck.slides) == len(rows), "Page count differs from native file")
    for i, (slide, row) in enumerate(zip(deck.slides, rows), 1):
        check(
            row["slide"] == i and row["part_sha256"] == digest(deck.data[slide]),
            f"p{i}: wrong part",
        )
        check(deck.linked(slide, "slideLayout") == row["layout"], f"p{i}: wrong layout")
        check(notes_body(deck, slide) == row["actual_notes"], f"p{i}: wrong speaker notes")
        check(
            text_of(readxml(deck.data[slide])) == row["rendered_text"], f"p{i}: wrong native text"
        )
    rendered = checks["render"]
    pages = rendered["previews"]
    check(
        bool(rendered["pdf"]) and len(pages) == len(rows) == rendered["pages"],
        "Missing export or previews",
    )
    if rendered["pdf"]:
        exported = file(out, rendered["pdf"])
        check(
            digest(exported.read_bytes()) == rendered["pdf_sha256"],
            "PDF no longer matches export",
        )
    for page in pages:
        check(
            file(out, page).read_bytes().startswith(b"\x89PNG\r\n\x1a\n"), "Invalid PNG " + page
        )
    work.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=work) as d:
        temp = Path(d)
        inv = index(source, temp)
        actual = {k: r.get("sha256") for k, r in inv["files"].items()}
        check(actual == ver["input_sha256"], "Input set or input bytes changed")
        ev = Evidence(source, temp, inv)
        wo, order, _, _ = context(source, inv["files"], case, plan)
        ev.metadata.update(path for path in (checks["template"], wo) if path)
        ledger = requirements.assess(
            requirements.rules(source, inv["files"], case, order),
            rows,
            read(out / "coverage.json"),
            read(out / "changes.json"),
            ev,
            plan,
            checks["mode"],
            errors,
            [],
        )
        check(
            ledger == read(out / "requirements.json"),
            "Input checklist differs on independent reconstruction",
        )
        science_guard.audit(plan, rows, ev, errors, [], payload)
        citations = 0
        for row in rows:
            for c in row["sources"]:
                citations += 1
                orig = ev.lookup(c)
                start, end = c.get("first_span", [0, len(orig["text"])])
                excerpt = orig["text"][start:end]
                check(
                    orig["path"] == c["path"]
                    and orig["locator"] == c["locator"]
                    and digest(excerpt.encode()) == c["text_sha256"]
                    and actual[c["path"]] == c["file_sha256"]
                    and excerpt.startswith(c["excerpt"]),
                    f"p{row['slide']}: cannot reproduce citation {c['id']}",
                )
    report = dict(
        case_id=run["case_id"],
        build_status=run["status"],
        pages=len(rows),
        source_spans=citations,
        files=len(run["files"]),
        issues=errors,
    )
    print(json.dumps(report, ensure_ascii=False))
    return 2 if errors or run["status"] != "ok" else 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--input", type=Path, default=Path("/input"))
    ap.add_argument("--work", type=Path, default=Path("/app/work"))
    ap.add_argument("--out", type=Path, default=Path("/app/output"))
    ap.add_argument(
        "--historical",
        action="store_true",
        help="Explicitly inspect an archived output independently of the active work plan",
    )
    ap.add_argument("--plan", type=Path)
    args = ap.parse_args()
    try:
        sys.exit(verify(args.input, args.out, args.work, args.historical, args.plan))
    except (KeyError, ValueError, OSError, TypeError) as exc:
        print("Incomplete or inconsistent evidence:", exc, file=sys.stderr)
        sys.exit(1)
