#!/usr/bin/env python3
"""Regression tests for the steward's own logic.

Both bugs covered here were found by an external code review, not by this repo's
tooling, because audit.py reads structure and cannot reason about reconciliation
order or about whether an assertion actually discriminates. That is the gap these
tests close: the logic that decides what the maintenance loop prioritizes, and the
logic that decides whether a run passed.
"""

from __future__ import annotations

import json
import re
import shlex
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "evals"))

from findings import build_parser, finding_id, reconcile  # noqa: E402
from grade import grade  # noqa: E402

FID = finding_id("design-fault", "a fault")


def entry(status: str, seq_label: str) -> dict:
    return {
        "id": FID,
        "kind": "design-fault",
        "summary": "a fault",
        "status": status,
        "logged_at": f"2026-12-06T13:0{seq_label}:00Z",
    }


def resolution(targets: list[str], label: str) -> dict:
    return {
        "id": finding_id("resolution", f"fixed {label}"),
        "kind": "resolution",
        "resolves": targets,
        "summary": f"fixed {label}",
        "status": "resolved",
        "logged_at": f"2026-12-06T13:0{label}:00Z",
    }


RECONCILE_CASES = [
    # (name, entries, (open, resolved, recurring))
    ("open finding stays open", [entry("open", "0")], (1, 0, 0)),
    ("self-resolved finding reads resolved", [entry("resolved", "0")], (0, 1, 0)),
    (
        # The bug: setdefault kept the FIRST resolution seq, so the second entry sat
        # at seq > resolution_seq and the loop kept prioritizing a fixed fault.
        "same fault self-resolved twice is not recurring",
        [entry("resolved", "0"), entry("resolved", "1")],
        (0, 1, 0),
    ),
    (
        "open then closed by a resolution entry",
        [entry("open", "0"), resolution([FID], "1")],
        (0, 1, 0),
    ),
    (
        "re-reported after a resolution IS recurring",
        [entry("resolved", "0"), entry("open", "1")],
        (0, 0, 1),
    ),
    (
        "re-reported after an explicit resolution IS recurring",
        [entry("open", "0"), resolution([FID], "1"), entry("open", "2")],
        (0, 0, 1),
    ),
    ("wontfix is excluded entirely", [entry("wontfix", "0")], (0, 0, 0)),
    ("an entry with no id is ignored", [{"kind": "x", "summary": "y"}], (0, 0, 0)),
]


def manifest_entry() -> dict:
    return {
        "fetched_at": "2026-12-06T13:00:00Z",
        "bar_count": 1,
        "resolution": "1d",
        "source": "fixture",
        "window": None,
    }


def write_run(out: Path, configured: list[str], in_manifest: list[str], ticker_count=None) -> None:
    out.mkdir(parents=True, exist_ok=True)
    bar = {"t": 1, "o": 1.0, "h": 2.0, "l": 0.5, "c": 1.5, "v": 10.0}
    (out / "tickers.json").write_text(
        json.dumps({"tickers": configured, "resolution": {"multiplier": 1, "timespan": "day"}, "lookback_days": 120})
    )
    (out / "NVDA.fixture.json").write_text(json.dumps({"_synthetic": True, "ticker": "NVDA", "bars": [bar]}))
    (out / "NVDA.json").write_text(
        json.dumps(
            {
                "ticker": "NVDA",
                "source": "fixture",
                "resolution": "1d",
                "fetched_at": "2026-12-06T13:00:00Z",
                "bar_count": 1,
                "bars": [bar],
            }
        )
    )
    (out / "manifest.json").write_text(
        json.dumps(
            {
                "generated_at": "2026-12-06T13:00:00Z",
                "ticker_count": len(in_manifest) if ticker_count is None else ticker_count,
                "oldest_fetched_at": "2026-12-06T13:00:00Z",
                "tickers": {t: manifest_entry() for t in in_manifest},
            }
        )
    )


FOUR = ["AAPL", "AMZN", "NVDA", "SHOP"]

GRADE_CASES = [
    # (name, configured, in_manifest, ticker_count, assertion that must fail or None)
    ("complete refresh passes", FOUR, FOUR, None, None),
    (
        # The bug: comparing ticker_count against len(tickers) only proves the
        # manifest agrees with itself, so an incomplete refresh scored full marks.
        "incomplete refresh fails coverage",
        FOUR,
        ["NVDA"],
        None,
        "manifest covers every configured ticker",
    ),
    (
        "truncated write fails the internal count check",
        FOUR,
        FOUR,
        99,
        "manifest ticker_count agrees with its own entries",
    ),
    (
        "dropping a baseline ticker from the config fails",
        ["NVDA", "AAPL"],
        ["NVDA", "AAPL"],
        None,
        "existing tickers still in config",
    ),
]


# --- documented commands must still parse -------------------------------------
#
# Finding A's root cause: `resolve` gained a required --resolves and the SKILL.md
# example kept the old form, so following the documented loop exited 2 and findings
# were never closed. A broken instruction is as real a fault as broken code, and
# nothing was checking for it. This extracts every findings.py invocation from the
# SKILL.md and asserts the live parser accepts it.

SKILL_MD = ROOT / "SKILL.md"
SUBCOMMANDS = {"read", "add", "resolve"}


def documented_invocations() -> list[list[str]]:
    """Every findings.py invocation in the SKILL.md, as argv lists.

    Shell line-continuations are joined first, because the add and resolve examples
    span several lines -- and an extractor that silently skipped those would pass
    while the commands that actually broke went unchecked.
    """
    text = SKILL_MD.read_text()
    joined = re.sub(r"\\\s*\n\s*", " ", text)
    found = []
    for line in joined.splitlines():
        if "findings.py" not in line:
            continue
        rest = line.partition("findings.py")[2].strip().rstrip("`").strip()
        if not rest:
            continue
        try:
            argv = shlex.split(rest)
        except ValueError:
            continue
        if argv and argv[0] in SUBCOMMANDS:
            found.append(argv)
    return found


def check_documented_commands() -> tuple[int, int]:
    parser = build_parser()
    invocations = documented_invocations()
    passed = 0
    for argv in invocations:
        label = " ".join(argv[:2])
        try:
            parser.parse_args(argv)
            print(f"  PASS  SKILL.md documents `findings.py {label} ...` and it parses")
            passed += 1
        except SystemExit:
            print(f"  FAIL  SKILL.md documents `findings.py {label} ...` but the parser rejects it")
    seen = {argv[0] for argv in invocations}
    missing = SUBCOMMANDS - seen
    if missing:
        print(
            f"  FAIL  extractor found no example of: {', '.join(sorted(missing))} -- "
            "either the skill stopped documenting them or the extractor is broken"
        )
        return passed, len(invocations) + len(missing)
    return passed, len(invocations)


def main() -> int:
    failures = 0

    print("reconcile():")
    for name, entries, expect in RECONCILE_CASES:
        got = tuple(len(x) for x in reconcile(entries))
        ok = got == expect
        print(f"  {'PASS' if ok else 'FAIL'}  {name}: {got}" + ("" if ok else f" expected {expect}"))
        failures += 0 if ok else 1

    print("\ngrade():")
    with tempfile.TemporaryDirectory() as tmp:
        for i, (name, configured, in_manifest, count, must_fail) in enumerate(GRADE_CASES):
            run_dir = Path(tmp) / f"case-{i}"
            write_run(run_dir / "outputs", configured, in_manifest, count)
            result = grade(run_dir)
            failed = {e["text"] for e in result["expectations"] if not e["passed"]}
            if must_fail is None:
                ok = not failed
                detail = "all assertions pass" if ok else f"unexpected failures: {sorted(failed)}"
            else:
                ok = must_fail in failed
                detail = f"failed on {must_fail!r}" if ok else f"did NOT fail on {must_fail!r} (failed: {sorted(failed)})"
            print(f"  {'PASS' if ok else 'FAIL'}  {name}: {detail}")
            failures += 0 if ok else 1

    print("\ndocumented commands:")
    doc_passed, doc_total = check_documented_commands()
    failures += doc_total - doc_passed

    total = len(RECONCILE_CASES) + len(GRADE_CASES) + doc_total
    print(f"\n{total - failures}/{total} tests passed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
