#!/usr/bin/env python3
"""Tests for promote's reconciliation of the output directory against the config.

The bug these exist for was a permanent deadlock, not an inconvenience. Dropping a
ticker from tickers.json stopped it being fetched, but its old envelope stayed in
data/market/ and kept appearing in every rebuilt manifest. Once it aged past the
freshness bound, the freshness gate failed on every run, the refresh workflow never
reached its commit step, and no ticker's fresh data was committed again. Removing a
ticker broke the pipeline forever, and nothing would have reported why.
"""

from __future__ import annotations

import datetime as dt
import json
import subprocess
import sys
import tempfile
from pathlib import Path

SKILL = Path(__file__).resolve().parents[1]
INGEST = SKILL / "scripts" / "ingest.py"
VALIDATE = SKILL / "scripts" / "validate.py"

BAR = {"t": 1767225600000, "o": 100.0, "h": 101.0, "l": 99.0, "c": 100.5, "v": 1000.0}


def stamp(hours_ago: float) -> str:
    moment = dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=hours_ago)
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def envelope(ticker: str, hours_ago: float) -> str:
    return json.dumps(
        {
            "ticker": ticker,
            "source": "fixture",
            "resolution": "1d",
            "window": {"from": "2026-12-01", "to": "2026-12-06"},
            "fetched_at": stamp(hours_ago),
            "bar_count": 1,
            "bars": [BAR],
        },
        indent=2,
    )


def run(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, *args], capture_output=True, text=True, check=False
    )


def scenario(tmp: Path, configured: list[str], existing: dict[str, float], fresh: list[str]):
    out = tmp / "out"
    staging = tmp / "staging"
    out.mkdir(parents=True, exist_ok=True)
    staging.mkdir(parents=True, exist_ok=True)
    config = tmp / "tickers.json"
    config.write_text(
        json.dumps({"tickers": configured, "resolution": {"multiplier": 1, "timespan": "day"}, "lookback_days": 120})
    )
    for ticker, age in existing.items():
        (out / f"{ticker}.json").write_text(envelope(ticker, age))
    for ticker in fresh:
        (staging / f"{ticker}.json").write_text(envelope(ticker, 0))
    return out, staging, config


def main() -> int:
    failures = 0

    # 1. The deadlock itself: a removed ticker's stale envelope must not survive
    #    promote, or freshness fails forever.
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        out, staging, config = scenario(tmp, ["AAPL"], {"SHOP": 48.0}, ["AAPL"])
        run(str(INGEST), "--promote", "--staging", str(staging), "--out", str(out), "--config", str(config))
        manifest = json.loads((out / "manifest.json").read_text())
        gone = not (out / "SHOP.json").exists()
        absent = "SHOP" not in manifest["tickers"]
        fresh = run(str(VALIDATE), "--freshness", "--out", str(out), "--max-age-hours", "30")
        ok = gone and absent and fresh.returncode == 0
        print(
            f"  {'PASS' if ok else 'FAIL'}  removed ticker's stale envelope is reconciled away "
            f"(file gone={gone}, manifest excludes={absent}, freshness exit={fresh.returncode})"
        )
        failures += 0 if ok else 1

    # 2. A configured ticker must never be removed, however stale. Staleness is for
    #    the freshness gate to report, not for promote to paper over by deleting data.
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        out, staging, config = scenario(tmp, ["AAPL", "SHOP"], {"SHOP": 48.0}, ["AAPL"])
        run(str(INGEST), "--promote", "--staging", str(staging), "--out", str(out), "--config", str(config))
        kept = (out / "SHOP.json").exists()
        manifest = json.loads((out / "manifest.json").read_text())
        listed = "SHOP" in manifest["tickers"]
        fresh = run(str(VALIDATE), "--freshness", "--out", str(out), "--max-age-hours", "30")
        ok = kept and listed and fresh.returncode == 1
        print(
            f"  {'PASS' if ok else 'FAIL'}  stale but still-configured ticker is kept and reported "
            f"(kept={kept}, listed={listed}, freshness exit={fresh.returncode})"
        )
        failures += 0 if ok else 1

    # 3. Fail safe. With no readable config we cannot tell an orphan from a ticker we
    #    simply did not fetch this run, so promote must remove nothing.
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        out, staging, _ = scenario(tmp, ["AAPL"], {"SHOP": 48.0}, ["AAPL"])
        result = run(
            str(INGEST), "--promote", "--staging", str(staging), "--out", str(out),
            "--config", str(tmp / "missing.json"),
        )
        kept = (out / "SHOP.json").exists()
        warned = "could not read tickers" in result.stderr
        ok = kept and warned
        print(
            f"  {'PASS' if ok else 'FAIL'}  unreadable config removes nothing and warns "
            f"(kept={kept}, warned={warned})"
        )
        failures += 0 if ok else 1

    print(f"\n{3 - failures}/3 promote tests passed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
