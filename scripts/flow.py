"""One entry for discovery, draft and delivery. Paths can be absolute or relative."""

import argparse
import sys
from pathlib import Path
import subprocess
from brief import summarize


def flow():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("stage", choices=["read", "draft", "deliver", "verify"])
    p.add_argument("--input", type=Path, default=Path("/input"))
    p.add_argument("--work", type=Path, default=Path("/app/work"))
    p.add_argument("--out", type=Path, default=Path("/app/output"))
    args = p.parse_args()
    if args.stage == "read":
        summarize(args.input, args.work)
        return 0
    script = Path(__file__).resolve().parent

    def run(name, *args2):
        return subprocess.run(
            [
                sys.executable,
                "-B",
                str(script / name),
                "--input",
                str(args.input),
                "--work",
                str(args.work),
                "--out",
                str(args.out),
                *args2,
            ]
        ).returncode

    if args.stage == "draft":
        return run("build.py", "--draft")
    if args.stage == "verify":
        return run("verify.py")
    state = run("build.py")
    if state == 1:
        return state
    check = run("verify.py")
    print("Read", args.out / "review.json", "and inspect the native file and previews.")
    return state or check


if __name__ == "__main__":
    sys.exit(flow())
