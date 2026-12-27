#!/usr/bin/env python3
"""
tier_lint.py — enforce the truth-tier convention (see /TRUTH_TIERS.md).

Every reference/plan markdown note must declare a verification tier via a line-1
marker:  <!-- TIER: T0|T1|T2|T3|CANON -->

Scans firmware/reverse/build_32/**/*.md and plans/**/*.md. Exits non-zero (and
lists offenders) if any note is missing or has an invalid marker, so it can gate
`make verify-all` / CI. README-style and generated dirs can be excluded below.

Usage:
    python3 firmware/scripts/tier_lint.py          # lint, exit 1 on problems
    python3 firmware/scripts/tier_lint.py --list    # also print every file + tier
"""
from __future__ import annotations
import argparse
import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
SCAN_DIRS = [REPO / "firmware" / "reverse" / "build_32", REPO / "plans"]
VALID = {"T0", "T1", "T2", "T3", "CANON"}
_TIER_RE = re.compile(r"<!--\s*TIER:\s*(T0|T1|T2|T3|CANON)\b", re.IGNORECASE)

# Paths (substrings, posix) whose .md files are exempt from requiring a marker.
EXEMPT = ("/src/", "/toolchain/", "/attic/")  # has own README markers / build trees


def tier_of(path: Path) -> str | None:
    head = "\n".join(path.read_text(errors="replace").splitlines()[:5])
    m = _TIER_RE.search(head)
    return m.group(1).upper() if m else None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--list", action="store_true", help="print every file and its tier")
    args = ap.parse_args()

    missing: list[Path] = []
    ok: list[tuple[Path, str]] = []
    for base in SCAN_DIRS:
        for p in sorted(base.rglob("*.md")):
            posix = "/" + p.relative_to(REPO).as_posix()
            if any(e in posix for e in EXEMPT):
                continue
            t = tier_of(p)
            if t is None:
                missing.append(p)
            else:
                ok.append((p, t))

    if args.list:
        for p, t in ok:
            print(f"  {t:5} {p.relative_to(REPO)}")

    print(f"tier-lint: {len(ok)} marked, {len(missing)} missing marker")
    if missing:
        print("MISSING <!-- TIER: Tx --> marker (see /TRUTH_TIERS.md):", file=sys.stderr)
        for p in missing:
            print(f"  - {p.relative_to(REPO)}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
