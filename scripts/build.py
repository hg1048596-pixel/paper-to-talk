"""Compile an evidence-bound JSON plan. No external Python dependencies for native slides."""

from __future__ import annotations

import argparse
import difflib
import json
import shutil
import sys
import time
import traceback
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory

import uuid
import author
import requirements
import science_guard
from layout_review import apply_layout, check_layout
from case_io import context, failure_payload
from contract import constraints, get_mode, project
from evidence import Evidence, listed, read, retention, tokens, write
from evidence import key as number_key
from inspect_case import index
from native_check import verify_objects
from package import NS, Package, digest, notes_body, readxml, text_of
from pages import build_pages
from render import render
from story import audit, bind


def locate(files, preferred, basename, required=True):
    if preferred:
        if preferred not in files:
            raise ValueError("Use input-relative path: " + str(preferred))
        return preferred
    found = [p for p in files if Path(p).name.lower() == basename]
    if not required and not found:
        return None
    if len(found) != 1:
        raise ValueError(
            "Expected one " + basename + ", found " + str(found) + ". Specify path explicitly."
        )
    return found[0]


def compare(source, records, plan, issues):
    dropped = plan.get("drop", {})
    result = []
    for i, part in enumerate(source.slides if source else [], 1):
        original = text_of(readxml(source.data[part]))
        before_notes = notes_body(source, part)
        destinations = [r for r in records if i in r["original_slides"]]
        if not destinations and not dropped.get(str(i)):
            issues.append(f"Original slide {i} has no destination or omission rationale")
        if destinations and str(i) in dropped:
            issues.append(f"Slide {i} both retained and dropped")
        new = "\n".join(r["rendered_text"] for r in destinations)
        result.append(
            dict(
                original_slide=i,
                original_part=part,
                before_sha256=digest(source.data[part]),
                after_sha256=[r["part_sha256"] for r in destinations],
                notes_diff=list(
                    difflib.unified_diff(
                        before_notes.splitlines(),
                        "\n".join(r["actual_notes"] for r in destinations).splitlines(),
                        fromfile="original notes",
                        tofile="delivered notes",
                        lineterm="",
                    )
                ),
                actions=[r["action"] for r in destinations],
                patches=[r["edits"] for r in destinations],
                destination=[r["slide"] for r in destinations],
                reason=[r["reason"] for r in destinations] or [dropped.get(str(i))],
                diff=list(
                    difflib.unified_diff(
                        original.splitlines(),
                        new.splitlines(),
                        fromfile=part,
                        tofile="new",
                        lineterm="",
                    )
                ),
            )
        )
    return result


def verify(path, template, records, issues):
    # Re-open from disk and follow the *actual* relationships, including notes.
    final = Package(path)
    checks = []
    if len(final.slides) != len(records):
        issues.append("Slide count differs after serialization")
    changed = [k for k, v in template.frozen.items() if v != final.frozen.get(k)]
    if changed:
        issues.append("Changed or missing template parts: " + str(changed))
    for rec, path in zip(records, final.slides):
        layout = final.linked(path, "slideLayout")
        master = final.linked(layout, "slideMaster") if layout else None
        note = final.linked(path, "notesSlide")
        notes = notes_body(final, path)
        s = readxml(final.data[path])
        p = dict(
            page=rec["slide"],
            part=path,
            layout=layout,
            master=master,
            notes_part=note,
            matches=layout == rec["layout"] and master == rec["master"],
            notes_present=bool(notes) and rec["actual_notes"].strip() == notes,
            notes_sha256=digest(final.data[note]) if note else None,
            native_objects=verify_objects(final, path, rec, issues),
            native_text_runs=len(s.findall(".//a:r/a:t", NS)),
            native_charts=len(s.findall(".//c:chart", NS)),
            fade=s.find("./p:transition/p:fade", NS) is not None,
            native_tables=len(s.findall(".//a:tbl", NS)),
            pictures=len(s.findall(".//p:pic", NS)),
            placeholder_indices=[a.get("idx", "0") for a in s.findall(".//p:ph", NS)],
        )
        if p["fade"] != rec["fade"]:
            issues.append("Transition changed on page " + str(rec["slide"]))
        if not p["matches"] or not p["notes_present"] or not p["native_text_runs"]:
            issues.append("Review slide structure or notes on p" + str(rec["slide"]))
        if rec["notes_sha256"] != p["notes_sha256"]:
            issues.append("Notes XML differs from compiled page " + str(rec["slide"]))
        if rec["action"] == "keep" and rec["part_sha256"] != digest(final.data[path]):
            issues.append("Slide XML changed on kept page " + str(rec["slide"]))
        if layout:
            slot_types = {
                a.get("idx", "0"): a.get("type", "obj")
                for a in readxml(final.data[layout]).findall(".//p:ph", NS)
            }
            common = {"ctrTitle": "title", "subTitle": "body"}
            for ph in s.findall(".//p:ph", NS):
                idx, typ = ph.get("idx", "0"), ph.get("type")
                target_type = slot_types.get(idx)
                if not target_type or (
                    typ
                    and target_type != "obj"
                    and common.get(typ, typ) != common.get(target_type, target_type)
                ):
                    p["matches"] = False
                    issues.append(
                        f"p{rec['slide']}: placeholder {idx} ({typ}) incompatible with {layout} ({target_type}). Reflow or select matching slots."
                    )
        checks.append(p)
    return dict(
        unchanged_template=not changed, template_part_sha256=template.frozen, pages=checks
    )


def run(args, stage):
    source, work = args.input, args.work
    t = time.monotonic()
    plan = read(args.plan)
    inventory = index(source, work)
    files = inventory["files"]
    case = read(source / locate(files, plan.get("case"), "case.json"))
    workorder, order, target, initial = context(source, files, case, plan)
    if workorder:
        plan["workorder"] = workorder
    case_id = case["case_id"]
    if plan.get("case_id", case_id) != case_id:
        raise ValueError("Plan case_id differs from input")
    mode = get_mode(order, plan)
    template = locate(files, target, "target-template.pptx")
    start = locate(files, initial, "starting-deck.pptx", False)
    if not start and any(x in mode.lower() for x in ("edit", "adapt", "revise", "编辑", "改编")):
        raise ValueError("Missing starting deck for " + mode)
    deck = Package(source / template)
    original = Package(source / start) if start else None
    evidence = Evidence(source, work, inventory)
    evidence.metadata.update(path for path in (template, workorder) if path)
    issues, warnings = constraints(order, plan)
    warnings.extend(inventory["warnings"])
    if not plan.get("slides"):
        raise ValueError("No slide plan")
    spec = requirements.rules(source, files, case, order)
    source_plan = author.expand(plan, evidence)
    plan = source_plan
    plan, calculations = bind(plan, evidence, issues)
    apply_layout(plan, order, case, issues, warnings, source)
    intended = plan["count"]
    budget = plan["seconds"]
    records = build_pages(
        deck, files[template], original, plan, evidence, issues, warnings, files.get(start)
    )
    timing = [dict(slide=r["slide"], seconds=r["seconds"], role=r["role"]) for r in records]
    used = sum(r["seconds"] for r in records)
    if len(records) != intended:
        issues.append(f"Expected {intended} slides including covers, got {len(records)}")
    if used > budget or (used != budget and not plan.get("time_limit_only")):
        issues.append(f"Planned seconds {used}, requested {budget}")
    narrative = audit(plan, records, evidence, calculations, issues, warnings)
    changes = compare(original, records, plan, issues)
    coverage = evidence.coverage(plan)
    ledger = requirements.assess(
        spec, records, coverage, changes, evidence, plan, mode, issues, warnings
    )
    missing = [r["id"] for r in coverage if r["required"] and not r["slides"]]
    if missing:
        issues.append("Required evidence not cited " + str(missing))
    unbound = []
    for r in records:
        for c in r["sources"]:
            if c.get("partial_number"):
                issues.append(
                    f"p{r['slide']}: excerpt truncates a source number or label in {c['id']}. Include its sign, label and precision."
                )
        for obj in r["objects"] + [
            dict(name="notes/claim", numbers=r["notes_and_claim_numbers"])
        ]:
            for number, match in obj["numbers"].items():
                if not match["candidates"] and not match["derivation"]:
                    unbound.append(dict(slide=r["slide"], item=obj["name"], number=number))
    if unbound:
        issues.append(
            "Review unbound numbers in checks.unbound_numbers. Supply precise refs or documented derived values."
        )
    filename = "presentation.pptx"
    pptx = stage / filename
    pptx.write_bytes(deck.finish())
    structural = verify(pptx, deck, records, issues)
    fonts = set(plan.get("fonts", []))
    for style in [plan.get("style", {})] + [p.get("style", {}) for p in plan["slides"]]:
        if style.get("font"):
            fonts.add(style["font"])
    for m in files[template]["masters"]:
        for family in m.get("fonts", {}).values():
            if isinstance(family, dict) and family.get("latin"):
                fonts.add(family["latin"])
    if args.draft:
        exported = dict(
            status="skipped",
            issues=["Draft only, export pending"],
            warnings=[],
            pdf=None,
            pages=0,
            previews=[],
        )
    else:
        exported = render(
            pptx, stage, work, len(records), [r["title"] for r in records], sorted(fonts)
        )
    for info in exported.get("inspection", []):
        if info["page"] > len(records):
            continue
        page = records[info["page"] - 1]
        expected_numbers = Counter(number_key(x) for x in tokens(page["rendered_text"]))
        for obj in page["objects"]:
            if obj.get("chart") and obj.get("labels"):
                expected_numbers.update(number_key(x) for row in obj["rows"][1:] for x in row[1:])
        if expected_numbers:
            absent = expected_numbers - Counter(info.get("extracted_numbers", []))
            info["unconfirmed_numbers"] = list(absent.elements())
            if absent:
                issues.append(
                    "p%d: compare visible PDF signs, precision, wrapping and labels against source: %s"
                    % (info["page"], list(absent)[:20])
                )
    check_layout(plan, records, exported, pptx, issues, warnings)
    issues.extend(exported["issues"])
    warnings.extend(exported["warnings"])
    issues.extend(listed(plan.get("exceptions")))
    notes = [
        dict(slide=r["slide"], text=r["actual_notes"], seconds=r["seconds"]) for r in records
    ]
    uncertainty = listed(plan.get("uncertainty")) + [
        dict(slide=r["slide"], limits=r["uncertainty"]) for r in records if r["uncertainty"]
    ]
    checks = dict(
        expected_slides=intended,
        actual_slides=len(records),
        budget_seconds=budget,
        planned_seconds=used,
        audience=plan.get("audience"),
        mode=mode,
        template=template,
        starting_deck=start,
        structure=structural,
        unbound_numbers=unbound,
        retained_text=retention(plan, records, evidence, issues),
        render=exported,
        issues=issues,
        warnings=list(dict.fromkeys(warnings)),
        manual_review=plan.get("review", []),
    )
    sources = []
    for row in records:
        for c in row["sources"]:
            if c not in sources:
                sources.append(c)
    version = plan.get("version", "v1")
    sha = digest(pptx.read_bytes())
    previous = args.out / "version.json"
    prev = read(previous) if previous.is_file() else {}
    history = prev.get("history", [])
    if prev.get("sha256") and (
        prev["sha256"] != sha or prev.get("plan_sha256") != digest(args.plan.read_bytes())
    ):
        history = history + [{k: v for k, v in prev.items() if k != "history"}]
    ver = dict(
        version=version,
        skill="paper-to-talk 2.0.1-local",
        run_id=args.run_id,
        python=sys.version.split()[0],
        renderer=exported.get("pdf_producer", exported.get("renderer")),
        script_sha256={
            p.name: digest(p.read_bytes())
            for p in sorted(Path(__file__).resolve().parent.glob("*.py"))
        },
        sha256=sha,
        template_sha256=files[template]["sha256"],
        input_sha256={k: v.get("sha256") for k, v in files.items()},
        plan_sha256=digest(args.plan.read_bytes()),
        revision=plan.get("revision", ""),
        history=history,
    )
    result = dict(
        case_id=case_id,
        status="partial",
        editable_source=filename,
        export_artifact=exported["pdf"],
        content_map=records,
        compliance_checks=checks,
        exceptions=issues,
        uncertainty=uncertainty,
        sources=sources,
        timing=timing,
        change_log=changes,
        mode=mode,
        audience=plan.get("audience"),
        version=version,
        previews=exported["previews"],
        slide_count=len(records),
        total_seconds=used,
        plan="plan.json",
        coverage="coverage.json",
        narrative="story.json",
        outline=narrative["slides"],
        main_result=plan.get("main_result") or [p["claim"] for p in records],
        version_record="version.json",
    )
    aliases = dict(
        slides=records,
        page_evidence=records,
        slide_evidence=records,
        evidence_mapping=records,
        outline_pages=narrative["slides"],
        page_map=records,
        render_log=exported,
        render_record=exported,
        fonts_and_version={"version": ver, "fonts": exported.get("fontconfig", {})},
        content_map_path="content_map.json",
        notes_path="notes.md",
        change_log_path="changes.json",
        checks_path="checks.json",
        pptx_path=filename,
        slide_deck_path=filename,
        editable_source_path=filename,
        deck_path=filename,
        presentation_path=filename,
        export_path=exported["pdf"],
        export_artifact_path=exported["pdf"],
        evidence_path="content_map.json",
        evidence_map_path="content_map.json",
        version_path="version.json",
        speaker_notes_path="notes.md",
        render_log_path="checks.json",
        slide_count_actual=len(records),
        status_report="review.json",
        pdf_path=exported["pdf"],
        artifacts={
            "editable_source": filename,
            "export_artifact": exported["pdf"],
            "previews": exported["previews"],
            "notes": "notes.md",
            "evidence": "content_map.json",
        },
        slide_plan=records,
        claim_source_map=records,
        evidence_map=records,
        pptx=filename,
        pdf=exported["pdf"],
        slide_notes=notes,
        speaker_notes=notes,
        changes=changes,
        change_records=changes,
        render_checks=exported,
        time_plan=timing,
        uncertainties=uncertainty,
        limitations=uncertainty,
    )
    for k, v in plan.get("fields", {}).items():
        if k in result:
            issues.append(
                "Reserved field " + k + " retained from real run. Remove it from plan.fields."
            )
        else:
            result[k] = v
    contract = case.get("output_contract", [])
    full, delivery = project(contract, result, aliases, plan, issues)
    narrative["science"] = science_guard.audit(
        source_plan, records, evidence, issues, warnings, delivery
    )
    checks["warnings"] = list(dict.fromkeys(warnings))
    write(stage / "requirements.json", ledger)
    write(
        stage / "review.json",
        author.brief_review(records, narrative, ledger, issues, warnings, unbound),
    )
    for name, value in [
        ("plan", source_plan),
        ("story", narrative),
        ("coverage", coverage),
        ("content_map", records),
        ("changes", changes),
        ("timing", timing),
        ("checks", checks),
        ("version", ver),
        ("result", delivery),
    ]:
        write(stage / (name + ".json"), value)
    if set(delivery) != set(full) or plan.get("deliver"):
        write(stage / "full_record.json", full)
    result = full
    (stage / "notes.md").write_text(
        "\n\n".join(
            f"## {r['slide']}. {r['title']} ({r['seconds']} s)\n\n" + r["actual_notes"]
            for r in records
        )
        + "\n",
        encoding="utf-8",
    )
    issues.extend(requirements.check_paths(delivery, stage))
    issues[:] = list(dict.fromkeys(issues))
    if issues:
        full["status"] = "partial"
        if "status" in delivery:
            delivery["status"] = "partial"
    write(
        stage / "review.json",
        author.brief_review(records, narrative, ledger, issues, warnings, unbound),
    )
    write(stage / "checks.json", checks)
    write(stage / "result.json", delivery)
    if (stage / "full_record.json").exists():
        write(stage / "full_record.json", full)
    log = dict(
        run_id=args.run_id,
        case_id=case_id,
        seconds=round(time.monotonic() - t, 3),
        status=result["status"],
        renderer=exported.get("renderer"),
        sha256=sha,
        issues=issues,
        version=version,
        files={
            p.relative_to(stage).as_posix(): digest(p.read_bytes())
            for p in sorted(stage.rglob("*"))
            if p.is_file()
        },
    )
    write(stage / "run.json", log)
    return result


def publish(stage, out, work):
    # Keep an exact local snapshot for rollback. Never replace unrelated output files.
    out.mkdir(parents=True, exist_ok=True)
    previous = out / "run.json"
    if previous.is_symlink():
        raise ValueError("Refusing linked manifest")
    if previous.is_file():
        prev = read(previous)
        snapshot = (
            work / "history" / (digest(previous.read_bytes())[:16] + "-" + str(time.time_ns()))
        )
        snapshot.mkdir(parents=True, exist_ok=True)
        for name in list(prev["files"]) + ["run.json"]:
            if Path(name).is_absolute() or ".." in Path(name).parts:
                raise ValueError("Unsafe path in previous manifest")
            f = out / name
            if not f.is_file() or f.is_symlink() or out.resolve() not in f.resolve().parents:
                continue
            if name != "run.json" and digest(f.read_bytes()) != prev["files"][name]:
                raise ValueError(
                    "Output changed outside builder. Save your edits and use another --out: "
                    + name
                )
            (snapshot / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(f, snapshot / name)
        for name in prev["files"]:
            if (snapshot / name).is_file() and not (stage / name).is_file():
                (out / name).unlink(missing_ok=True)
    for p in sorted(stage.rglob("*"), key=lambda p: p.name == "run.json"):
        if p.is_file():
            dest = out / p.relative_to(stage)
            dest.parent.mkdir(parents=True, exist_ok=True)
            if dest.is_symlink() or out.resolve() not in dest.resolve().parents:
                raise ValueError("Unsafe output path")
            shutil.move(str(p), str(dest))


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--input", type=Path, default=Path("/input"))
    ap.add_argument("--work", type=Path, default=Path("/app/work"))
    ap.add_argument("--out", type=Path, default=Path("/app/output"))
    ap.add_argument("--plan", type=Path)
    ap.add_argument(
        "--draft",
        action="store_true",
        help="Skip export; always partial. Run again without this flag.",
    )
    args = ap.parse_args()
    args.plan = args.plan or args.work / "plan.json"
    args.run_id = uuid.uuid4().hex
    started = False
    try:
        args.work.mkdir(parents=True, exist_ok=True)
        if (
            args.input.resolve() in [args.out.resolve(), *args.out.resolve().parents]
            or args.work.resolve() == args.out.resolve()
            or args.out.resolve() in args.input.resolve().parents
            or args.out.resolve() in args.work.resolve().parents
        ):
            raise ValueError("Keep input, work and output separate")
        if args.out.is_symlink() or (
            (args.out / "result.json").exists() and not (args.out / "run.json").is_file()
        ):
            raise ValueError("Choose an empty output or a previous builder output directory")
        started = True
        with TemporaryDirectory(dir=args.work, prefix="build-") as tmp:
            result = run(args, Path(tmp))
            publish(Path(tmp), args.out, args.work)
        (args.work / "build-error.json").unlink(missing_ok=True)
        print(
            json.dumps(
                dict(
                    status=result["status"],
                    slides=result["slide_count"],
                    seconds=result["total_seconds"],
                    pdf=result["export_artifact"],
                    issues=result["exceptions"],
                    warnings=result["compliance_checks"]["warnings"][:18],
                    unbound=result["compliance_checks"]["unbound_numbers"][:25],
                    result=str(args.out / "result.json"),
                ),
                ensure_ascii=False,
            )
        )
        return 0 if result["status"] == "ok" else 2
    except Exception as e:
        traceback.print_exc()
        fault = dict(
            status="failed",
            reason=str(e),
            run_id=args.run_id,
            plan=str(args.plan),
            plan_sha256=digest(args.plan.read_bytes()) if args.plan.is_file() else None,
        )
        write(args.work / "build-error.json", fault)
        if started:
            try:
                casefile = list(args.input.rglob("case.json"))
                case = (
                    read(casefile[0])
                    if len(casefile) == 1
                    and casefile[0].resolve().is_relative_to(args.input.resolve())
                    else {}
                )
                ident = case.get("case_id")
                with TemporaryDirectory(dir=args.work, prefix="failed-") as tmp:
                    folder = Path(tmp)
                    failure, messages = failure_payload(case, args.run_id, e)
                    write(folder / "result.json", failure)
                    write(
                        folder / "run.json",
                        dict(
                            case_id=ident,
                            run_id=args.run_id,
                            status="failed",
                            issues=messages,
                            files={"result.json": digest((folder / "result.json").read_bytes())},
                        ),
                    )
                    publish(folder, args.out, args.work)
            except Exception as report_error:
                print("Cannot publish failure record:", report_error, file=sys.stderr)
        print(
            "Build failed. Check work/build-error.json and keep earlier snapshots separate.",
            file=sys.stderr,
        )
        return 1


if __name__ == "__main__":
    sys.exit(main())
