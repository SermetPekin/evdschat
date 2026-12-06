"""Saved indicators: reload their latest local run, prune old runs, and refresh all (cron)."""

import json
import shutil
import sqlite3
import sys
from dataclasses import asdict, dataclass
from datetime import date
from pathlib import Path

import pandas as pd

from evdschat import paths
from evdschat.calculation import CalculationResult, calculate_indicator
from evdschat.indicators import (
    CalculationPlan,
    Indicator,
    get_latest_run_dir,
    list_indexed_run_dirs,
    load_indicators,
    set_latest_run_dir,
)


@dataclass(frozen=True)
class PruneSummary:
    kept: int
    removed: int
    skipped: int
    freed_bytes: int


def runs_dir() -> Path:
    return paths.data_dir() / "indicator_runs"


def indicators_path() -> Path:
    return paths.data_dir() / "indicators.sqlite3"


def _same(left: dict, right: dict) -> bool:
    # Round-trip through JSON so tuples (dataclass) and lists (stored JSON) compare equal.
    return json.loads(json.dumps(left, ensure_ascii=False)) == json.loads(json.dumps(right, ensure_ascii=False))


def _dir_size(directory: Path) -> int:
    total = 0
    for item in directory.rglob("*"):
        if item.is_file():
            try:
                total += item.stat().st_size
            except OSError:
                pass
    return total


def load_run(directory: Path) -> CalculationResult:
    """Rebuild a published run from its files; raises ValueError if the run is incomplete."""
    try:
        definition = json.loads((directory / "definition.json").read_text(encoding="utf-8"))
        stored = definition["indicator"]
        plan = CalculationPlan.from_dict(stored["plan"]) if stored.get("plan") else None
        indicator = Indicator(stored["name"], stored["formula"], stored["unit"], stored["description"], plan)
        values_frame = pd.read_csv(directory / "indicator.csv", index_col=0, parse_dates=True, encoding="utf-8-sig")
        values_frame.index.name = "period"
        series_map: dict[str, pd.Series] | None = None
        if plan is not None and plan.series:
            series_map = {
                item.label: values_frame[item.label].astype(float).rename(item.label)
                for item in plan.series
            }
            primary = series_map[plan.series[0].label].rename("value")
        else:
            primary = values_frame.iloc[:, 0].astype(float).rename("value")
        primary.index.name = "period"
        aligned = pd.read_csv(directory / "aligned_inputs.csv", parse_dates=["period"], encoding="utf-8-sig")
        raw = {
            source.code: pd.read_csv(directory / f"{source.code}.csv", encoding="utf-8-sig")
            for source in (plan.inputs if plan else ())
        }
        return CalculationResult(
            indicator, raw, aligned, primary, list(definition.get("warnings", [])), definition["retrieved_at"],
            directory=directory, start=date.fromisoformat(definition["start"]), end=date.fromisoformat(definition["end"]),
            series=series_map,
        )
    except (OSError, KeyError, TypeError, ValueError, IndexError) as exc:
        raise ValueError(f"Run {directory.name} is incomplete or unreadable: {exc}") from None


def _try_indexed_run(indicator: Indicator, root: Path, db_path: Path) -> CalculationResult | None:
    try:
        run_name = get_latest_run_dir(indicator.name, db_path)
    except (OSError, sqlite3.Error):
        return None
    if not run_name:
        return None
    candidate = root / run_name
    if not candidate.is_dir():
        return None
    try:
        definition = json.loads((candidate / "definition.json").read_text(encoding="utf-8"))
        if not isinstance(definition, dict) or not _same(definition.get("indicator"), asdict(indicator)):
            return None
        return load_run(candidate)
    except (OSError, ValueError):
        return None


def latest_run(
    indicator: Indicator, root: Path | None = None, *, db_path: Path | None = None,
) -> CalculationResult | None:
    """Most recent published run whose definition exactly matches the saved indicator.

    Checks the SQLite `latest_run` index first for O(1) lookup, falling back to scanning `root`.
    """
    resolved_root = runs_dir() if root is None else root
    if indicator.plan is None or not resolved_root.is_dir():
        return None
    index_db = db_path if db_path is not None else (indicators_path() if root is None else None)
    if index_db is not None:
        indexed = _try_indexed_run(indicator, resolved_root, index_db)
        if indexed is not None:
            return indexed
    wanted = asdict(indicator)
    best: tuple[str, Path] | None = None
    for directory in resolved_root.iterdir():
        if directory.name.startswith(".") or not directory.is_dir():
            continue
        try:
            definition = json.loads((directory / "definition.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(definition, dict) or not _same(definition.get("indicator"), wanted):
            continue
        stamp = str(definition.get("retrieved_at", ""))
        if best is None or stamp > best[0]:
            best = (stamp, directory)
    if best is None:
        return None
    try:
        loaded = load_run(best[1])
    except ValueError:
        return None
    if index_db is not None and index_db.exists():
        try:
            set_latest_run_dir(indicator.name, best[1].name, index_db)
        except (OSError, sqlite3.Error, ValueError):
            pass
    return loaded


def prune_runs(
    *, keep: int = 3, root: Path | None = None, db_path: Path | None = None, dry_run: bool = False,
) -> PruneSummary:
    """Keep at most the newest `keep` published runs per indicator definition (never deleting pinned runs)."""
    if keep < 1:
        raise ValueError("keep must be at least 1.")
    resolved_root = runs_dir() if root is None else root
    if not resolved_root.is_dir():
        return PruneSummary(0, 0, 0, 0)
    index_db = db_path if db_path is not None else (indicators_path() if root is None else None)
    pinned: set[str] = set()
    if index_db is not None:
        try:
            pinned = list_indexed_run_dirs(index_db)
        except (OSError, sqlite3.Error):
            pinned = set()

    groups: dict[str, list[tuple[str, Path]]] = {}
    skipped = 0
    for directory in resolved_root.iterdir():
        if directory.name.startswith(".") or not directory.is_dir():
            continue
        try:
            definition = json.loads((directory / "definition.json").read_text(encoding="utf-8"))
            indicator_dict = definition["indicator"]
            stamp = str(definition["retrieved_at"])
            key = json.dumps(indicator_dict, sort_keys=True, ensure_ascii=False)
        except (OSError, ValueError, KeyError, TypeError):
            skipped += 1
            continue
        groups.setdefault(key, []).append((stamp, directory))

    kept = removed = freed_bytes = 0
    for entries in groups.values():
        entries.sort(key=lambda item: (item[0], item[1].name), reverse=True)
        for index, (_, directory) in enumerate(entries):
            if index < keep or directory.name in pinned:
                kept += 1
                continue
            size = _dir_size(directory)
            if not dry_run:
                shutil.rmtree(directory)
            removed += 1
            freed_bytes += size
    return PruneSummary(kept, removed, skipped, freed_bytes)


def refresh_all(start: date, end: date, *, path: Path | None = None, output_root: Path | None = None) -> int:
    """Recalculate every saved plan with fresh EVDS observations. Returns a process exit code."""
    if start > end:
        print("Start date must not be after end date.", file=sys.stderr)
        return 1
    db_path = indicators_path() if path is None else path
    try:
        saved = load_indicators(db_path)
    except (OSError, ValueError) as exc:
        print(f"Could not load saved indicators: {exc}", file=sys.stderr)
        return 1
    if not saved:
        print("No saved indicators.")
        return 0
    failures = 0
    for indicator in saved:
        if indicator.plan is None:
            print(f"- {indicator.name}: skipped (manual formula on the core snapshot; refresh it in the app)")
            continue
        try:
            result = calculate_indicator(indicator, start, end, output_root=output_root or runs_dir())
        except (ValueError, RuntimeError, OSError) as exc:
            failures += 1
            print(f"- {indicator.name}: FAILED — {exc}", file=sys.stderr)
            continue
        if result.directory is not None:
            try:
                set_latest_run_dir(indicator.name, result.directory.name, db_path)
            except (OSError, sqlite3.Error, ValueError):
                pass
        observed = result.values.dropna()
        notes = f" · {len(result.warnings)} note(s)" if result.warnings else ""
        print(f"- {indicator.name}: {observed.iloc[-1]:,.4g} {indicator.unit} ({observed.index[-1]:%Y-%m}){notes}")
    return 1 if failures else 0
