"""Writes the commit into ampi/_build.py before a build (installers, Python package, Docker image).

Usage: python packaging/stamp_build.py [COMMIT] [DATE]. Without arguments it takes GITHUB_SHA, else asks git.
"""

import os
import re
import subprocess
import sys
from pathlib import Path

BUILD = Path(__file__).resolve().parents[1] / "ampi" / "_build.py"


def git(*args: str) -> str:
    return subprocess.run(["git", *args], capture_output=True, text=True, check=True,
                          cwd=BUILD.parents[1]).stdout.strip()


def main(argv: list[str]) -> int:
    commit = argv[1] if len(argv) > 1 else os.environ.get("GITHUB_SHA") or git("rev-parse", "HEAD")
    date = argv[2] if len(argv) > 2 else git("show", "-s", "--format=%cI", commit)
    if not re.fullmatch(r"[0-9a-f]{40}", commit):
        print(f"not a full commit hash: {commit}", file=sys.stderr)
        return 1
    text = BUILD.read_text(encoding="utf-8")
    text = text.replace("$Format:%H$", commit).replace("$Format:%cI$", date)
    BUILD.write_text(text, encoding="utf-8")
    print(f"{BUILD.name}: {commit} ({date})")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
