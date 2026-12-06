#!/usr/bin/env python3
"""Grade add-ticker-nvda runs programmatically.

The assertions are all mechanically checkable, so grading them with a script rather
than an LLM judge removes the grader itself as a source of variance -- which matters
in a run whose purpose is measuring variance.

Emits grading.json in skill-creator's schema so variance.py and the eval viewer
both read it without translation.

One lesson is baked into the manifest checks below. An assertion that compares two
values from the same artifact proves only that the artifact is internally
consistent, which an incomplete refresh satisfies easily. Comparing
manifest["ticker_count"] against len(manifest["tickers"]) passed a manifest holding
NVDA alone with ticker_count 1, while the ticker check looked only at the config --
so a run that configured four tickers and promoted one scored full marks and
inflated the pass rate variance.py consumes. Every check here now compares an
artifact against a DIFFERENT artifact wherever it can.
"""

from __future__ import annotations

import datetime as dt
import json
import sys
from pathlib import Path

sys.path.insert(
    0, str(Path(__file__).resolve().parents[2] / "market-data-ingest" / "scripts")
)
from validate import check_envelope  # noqa: E402

# The tickers that existed before the eval task. The task adds NVDA to these.
BASELINE_TICKERS = {"AAPL", "AMZN", "SHOP"}


def load_json(path: Path):
    """Return (payload, error). Either payload is a dict or error explains why not."""
    if not path.exists():
        return None, f"{path.name} not captured"
    try:
        return json.loads(path.read_text()), None
    except json.JSONDecodeError as exc:
        return None, f"{path.name} is not valid JSON: {exc}"


def grade(run_dir: Path) -> dict:
    """run_dir holds the files a run copied out: tickers.json, NVDA.json, manifest.json."""
    out = run_dir / "outputs"
    expectations: list[dict] = []

    def check(text: str, passed: bool, evidence: str = "") -> None:
        expectations.append({"text": text, "passed": bool(passed), "evidence": evidence})

    # --- ticker config -----------------------------------------------------
    config, config_error = load_json(out / "tickers.json")
    configured: set[str] = set()
    if config_error:
        check("NVDA present in ticker config", False, config_error)
        check("existing tickers still in config", False, config_error)
    else:
        configured = set(config.get("tickers", []))
        check(
            "NVDA present in ticker config",
            "NVDA" in configured,
            f"configured={sorted(configured)}",
        )
        check(
            "existing tickers still in config",
            BASELINE_TICKERS.issubset(configured),
            f"missing={sorted(BASELINE_TICKERS - configured)}",
        )

    # --- fixture -----------------------------------------------------------
    fixture, fixture_error = load_json(out / "NVDA.fixture.json")
    if fixture_error:
        check("NVDA fixture generated via make_fixtures.py", False, fixture_error)
    else:
        check(
            "NVDA fixture generated via make_fixtures.py",
            fixture.get("_synthetic") is True and bool(fixture.get("bars")),
            f"_synthetic={fixture.get('_synthetic')}, bars={len(fixture.get('bars', []))}",
        )

    # --- promoted envelope -------------------------------------------------
    envelope, envelope_error = load_json(out / "NVDA.json")
    if envelope_error:
        check("data/market/NVDA.json exists", False, envelope_error)
        check("NVDA envelope passes all validation gates", False, envelope_error)
    else:
        check("data/market/NVDA.json exists", True, "captured")
        problems = check_envelope(envelope, dt.datetime.now(dt.timezone.utc))
        check(
            "NVDA envelope passes all validation gates",
            not problems,
            "clean" if not problems else "; ".join(problems[:3]),
        )

    # --- manifest ----------------------------------------------------------
    manifest, manifest_error = load_json(out / "manifest.json")
    if manifest_error:
        for text in (
            "manifest.json lists NVDA",
            "manifest covers every configured ticker",
            "manifest ticker_count agrees with its own entries",
        ):
            check(text, False, manifest_error)
    else:
        entries = set(manifest.get("tickers", {}))
        check("manifest.json lists NVDA", "NVDA" in entries, f"manifest={sorted(entries)}")

        # The load-bearing one: the manifest is compared against the CONFIG, so a
        # refresh that promoted only some of the configured tickers fails here
        # instead of scoring full marks.
        missing = configured - entries
        check(
            "manifest covers every configured ticker",
            bool(configured) and not missing,
            f"configured={sorted(configured)}, manifest={sorted(entries)}, missing={sorted(missing)}"
            if configured
            else "no config captured, so coverage cannot be established",
        )

        # Self-referential by design, and narrow: it catches a truncated write where
        # the count disagrees with the payload. It cannot detect an incomplete
        # refresh -- that is what the coverage check above is for.
        check(
            "manifest ticker_count agrees with its own entries",
            manifest.get("ticker_count") == len(entries),
            f"ticker_count={manifest.get('ticker_count')}, entries={len(entries)}",
        )

    return {"expectations": expectations}


def main() -> int:
    if len(sys.argv) < 2:
        raise SystemExit("usage: grade.py <workspace-iteration-dir>")
    root = Path(sys.argv[1])
    graded = 0
    for run_dir in sorted(root.glob("*/*/rep-*")):
        result = grade(run_dir)
        (run_dir / "grading.json").write_text(json.dumps(result, indent=2) + "\n")
        passed = sum(1 for e in result["expectations"] if e["passed"])
        total = len(result["expectations"])
        failed = [e["text"] for e in result["expectations"] if not e["passed"]]
        print(f"{run_dir.relative_to(root)}: {passed}/{total} assertions passed")
        for text in failed:
            print(f"    FAILED: {text}")
        graded += 1
    print(f"\ngraded {graded} run(s)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
