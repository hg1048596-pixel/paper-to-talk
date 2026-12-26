"""Synthetic example only. Generate a short source PDF, use a real blank template,
then build and inspect the saved result. No official cases or answers.
"""

import argparse
import json
import shutil
import subprocess
import sys
from copy import deepcopy
from hashlib import sha256
from importlib.metadata import distribution
from pathlib import Path
from tempfile import mkdtemp
from zipfile import ZipFile

import pymupdf as pdf

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"


def save(path, obj):
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def create(root, template=None):
    src, work = root / "input", root / "work"
    art = src / "artifacts"
    art.mkdir(parents=True)
    work.mkdir()
    save(
        src / "case.json",
        dict(
            case_id="SYN-WINDOW",
            output_contract=[
                "case_id",
                "editable_source",
                "content_map",
                "speaker_notes",
                "export_artifact",
                "uncertainty",
                "change_log",
                "compliance_checks",
                "status",
                "exceptions",
            ],
        ),
    )
    (src / "task.md").write_text(
        "Synthetic methods briefing. Explain the comparison, table and its limits. Use the supplied layout.",
        encoding="utf-8",
    )
    save(
        art / "slide-workorder.json",
        dict(
            mode="generate",
            audience="Sensor engineers",
            constraints=dict(slide_count=3, duration_seconds=90),
        ),
    )
    if not template:
        template = distribution("python-pptx").locate_file("pptx/templates/default.pptx")
    shutil.copyfile(template, art / "target-template.pptx")
    with pdf.open() as doc:
        for lines in [
            [
                "Synthetic methods note",
                "Do longer windows reduce error on a fixed trace?",
                "Methods",
                "Both filters processed the same recorded trace.",
                "We compared mean absolute error in mV.",
            ],
            [
                "Results",
                "Table 2. Mean absolute error by window.",
                "Short window 3.75 mV",
                "Long window 2.50 mV",
                "Limitations",
                "Only one trace was available.",
                "We did not measure latency.",
            ],
        ]:
            pg = doc.new_page(width=500, height=360)
            for i, line in enumerate(lines):
                pg.insert_text((40, 48 + 36 * i), line, fontsize=14 if i else 20)
        doc.save(src / "note.pdf")
    subprocess.run(
        [
            sys.executable,
            "-B",
            str(SCRIPTS / "brief.py"),
            "--input",
            str(src),
            "--work",
            str(work),
        ],
        check=True,
    )
    plan = load(work / "skeleton.json")
    assert plan["count"] == 3 and plan["seconds"] == 90

    def fact(page, kind, quote, **kw):
        return dict(id=f"note.pdf::p.{page}", kind=kind, quote=quote, **kw)

    plan.update(
        facts={
            "question": fact(1, "question", "Do longer windows reduce error on a fixed trace?"),
            "test": fact(
                1, "method", "Both filters processed the same recorded trace.", show="same trace"
            ),
            "metric": fact(1, "method", "mean absolute error in mV"),
            "table": fact(
                2, "result", "Table 2. Mean absolute error by window.", show="Table 2", pages=[2]
            ),
            "short": fact(2, "result", "Short window 3.75 mV"),
            "long": fact(2, "result", "Long window 2.50 mV"),
            "limit": fact(
                2, "limit", "Only one trace was available.", show="one trace", pages=[3]
            ),
            "latency": fact(2, "limit", "We did not measure latency.", show="latency", pages=[3]),
        },
        main_result="On this trace the longer window had lower mean absolute error. Latency remains unknown.",
        style=dict(title_pt=30, body_pt=23, caption_pt=15),
        slides=[
            dict(
                role="question and method",
                seconds=25,
                layout="slideLayout2.xml",
                title="Does a longer window reduce error?",
                refs=["@question", "@test", "@metric"],
                body=[
                    "Both filters processed the same trace.",
                    "We compared mean absolute error in millivolts.",
                ],
                notes="Keeping the input fixed lets us compare the filters on the same signal. A smaller absolute error means the filtered signal stayed closer to the reference on average. Let us compare the two readings.",
            ),
            dict(
                role="result",
                seconds=35,
                layout="slideLayout2.xml",
                title="The longer window cut error by 1.25 mV",
                refs=["@table", "@short", "@long", "@test", "@limit", "@metric"],
                calc=[dict(op="diff", args=["@short", "@long"], digits=2, unit="mV")],
                blocks=[
                    dict(
                        slot=1,
                        table=[
                            ["Filter", "Mean absolute error (mV)"],
                            ["Short window", "3.75"],
                            ["Long window", "2.50"],
                        ],
                        pt=20,
                        widths=[1, 1.5],
                        cell_refs={"B2": "@short", "B3": "@long"},
                        unit_ref=dict(id="note.pdf::p.1", quote="mV"),
                        caption="Table 2. Both measurements come from one trace.",
                    )
                ],
                uncertainty="Only one trace was available.",
                notes="Read down the error column. Subtract the long window reading from the short window reading to see the absolute reduction. The fact that the input stayed the same helps us interpret this difference. How much confidence can we place in it?",
            ),
            dict(
                role="limits",
                seconds=30,
                layout="slideLayout2.xml",
                title="The comparison covers only one trace",
                refs=["@limit", "@latency", "@short", "@long"],
                body=[
                    "The study did not measure latency.",
                    "To choose a filter, compare error and delay on new traces.",
                ],
                uncertainty="Latency and performance on other traces remain unknown.",
                notes="A team working with live data also needs to know how long the filter takes to respond. I would repeat the comparison with independent recordings and time the response before recommending either setting.",
            ),
        ],
    )
    save(work / "plan.json", plan)
    return plan


def build(root, label="output"):
    dest = root / label
    completed = subprocess.run(
        [
            sys.executable,
            "-B",
            str(SCRIPTS / "build.py"),
            "--input",
            str(root / "input"),
            "--work",
            str(root / "work"),
            "--out",
            str(dest),
        ],
        capture_output=True,
        text=True,
    )
    print(completed.stdout.strip(), flush=True)
    if completed.returncode not in (0, 2):
        raise RuntimeError(completed.stderr)
    res = load(dest / "result.json")
    checks = load(dest / "checks.json")
    assert res["case_id"] == "SYN-WINDOW" and res["export_artifact"] == "presentation.pdf"
    assert len(res["speaker_notes"]) == len(res["previews"]) == 3
    assert checks["structure"]["unchanged_template"] and all(
        x["notes_present"] for x in checks["structure"]["pages"]
    )
    assert all((dest / f).read_bytes().startswith(b"\x89PNG") for f in res["previews"])
    with pdf.open(dest / res["export_artifact"]) as doc:
        assert len(doc) == 3
    with ZipFile(dest / res["editable_source"]) as deck:
        assert deck.testzip() is None
        assert b"<a:tbl>" in deck.read("ppt/slides/slide2.xml")
    if res["status"] == "ok":
        subprocess.run(
            [
                sys.executable,
                "-B",
                str(SCRIPTS / "verify.py"),
                "--input",
                str(root / "input"),
                "--work",
                str(root / "work"),
                "--out",
                str(dest),
            ],
            check=True,
        )
    return res


def trials(root, original):
    """Weak baseline: presence of both numeric magnitudes somewhere in the cited PDF page."""
    rows = []
    page = next(
        json.loads(x)["text"]
        for x in (root / "work/evidence.jsonl").read_text(encoding="utf-8").splitlines()
        if json.loads(x)["locator"] == "p.2"
    )
    for action, expected in [
        ("swap", "does not match"),
        ("unit", "unit"),
        ("label", "unbound"),
        ("limit", "@limit"),
        ("difference", "recomputed"),
        ("scope", "@table"),
        ("direction", "reversed effect"),
        ("negation", "denies"),
        ("summary", "main_result"),
        ("notes", "speaker notes only repeat"),
    ]:
        plan = deepcopy(original)
        result = plan["slides"][1]
        block = result["blocks"][0]
        table = block["table"]
        if action == "swap":
            table[1][1], table[2][1] = table[2][1], table[1][1]
        elif action == "unit":
            table[0][1] = "Mean absolute error (V)"
        elif action == "label":
            block["caption"] = block["caption"].replace("Table 2", "Figure 2")
        elif action == "limit":
            plan["slides"][2]["title"] = "The result needs a follow-up"
        elif action == "difference":
            result["title"] = result["title"].replace("1.25", "1.20")
        elif action == "direction":
            result["title"] = result["title"].replace("cut error", "raised error")
        elif action == "negation":
            plan["slides"][2]["body"][0] = "The study measured latency."
        elif action == "summary":
            plan["main_result"] = "The two readings differ by 8.12 mV."
        elif action == "notes":
            result["notes"] = result["title"]
        elif action == "scope":
            block["caption"] = "Both measurements come from one trace."
        save(root / "work/plan.json", plan)
        res = build(root, action)
        ver = load(root / action / "version.json")
        assert ver["input_sha256"] == load(root / "output/version.json")["input_sha256"]
        assert res["status"] == "partial" and any(expected in i for i in res["exceptions"])
        rows.append(
            dict(
                test=action,
                cells_found_anywhere=all(r[1] in page for r in table[1:]),
                issues=res["exceptions"],
                input_sha256=ver["input_sha256"],
                plan_sha256=ver["plan_sha256"],
            )
        )
    save(root / "checks-comparison.json", rows)
    save(root / "work/plan.json", original)
    build(root, "repeat")

    def digest(d):
        return sha256((root / d / "presentation.pptx").read_bytes()).hexdigest()

    assert digest("output") == digest("repeat")
    print("Synthetic regressions passed. Rebuilt PPTX SHA-256", digest("repeat"))


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--test", action="store_true")
    ap.add_argument(
        "--template", type=Path, help="compatible layout2 with title and content slot 1"
    )
    args = ap.parse_args()
    root = Path(mkdtemp(prefix="paper-to-talk-")).resolve()
    print("Synthetic example only", root, flush=True)
    plan = create(root, args.template)
    initial = build(root)
    assert initial["status"] == "ok", initial["exceptions"]
    if args.test:
        trials(root, plan)
