"""Restricted arithmetic formulas and local indicator definitions."""

import ast
import math
import json
import re
import sqlite3
from datetime import date
from collections.abc import Collection
from contextlib import closing
from dataclasses import asdict, dataclass
from pathlib import Path

import pandas as pd


@dataclass(frozen=True)
class SeriesInput:
    code: str
    name: str
    frequency: str
    unit: str
    aggregation: str
    datagroup: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.code, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,128}", self.code):
            raise ValueError("Invalid input series code.")
        if self.aggregation not in {"none", "last", "mean", "sum"}:
            raise ValueError("Input aggregation must be none, last, mean or sum.")
        for field in ("name", "frequency", "unit"):
            value = getattr(self, field)
            if not isinstance(value, str) or not value.strip() or len(value) > 1000:
                raise ValueError(f"Input {field} must contain verified source metadata.")
        if not isinstance(self.datagroup, str) or (
            self.datagroup and not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", self.datagroup)
        ):
            raise ValueError("Invalid source datagroup.")


@dataclass(frozen=True)
class OutputSeries:
    """One plotted/exported line in a multi-series indicator."""
    label: str
    formula: str
    unit: str

    def __post_init__(self) -> None:
        for field, limit in (("label", 120), ("formula", 500), ("unit", 80)):
            value = getattr(self, field)
            if not isinstance(value, str) or not value.strip() or len(value) > limit:
                raise ValueError(f"Output series {field} must contain 1 to {limit} characters.")
        if self.label.strip().casefold() in {"period", "value"}:
            raise ValueError("Output series label must not be 'period' or 'value'.")


@dataclass(frozen=True)
class CalculationPlan:
    frequency: str
    inputs: tuple[SeriesInput, ...]
    assumptions: tuple[str, ...] = ()
    checks: tuple[str, ...] = ()
    analysis_start: str | None = None
    analysis_end: str | None = None
    series: tuple[OutputSeries, ...] = ()

    def __post_init__(self) -> None:
        if self.frequency not in {"native", "monthly", "quarterly", "annual"}:
            raise ValueError("Unsupported calculation frequency.")
        if not 1 <= len(self.inputs) <= 12 or not all(isinstance(item, SeriesInput) for item in self.inputs):
            raise ValueError("A calculation plan requires 1 to 12 verified source inputs.")
        if len({item.code for item in self.inputs}) != len(self.inputs):
            raise ValueError("A calculation plan cannot repeat input series.")
        if not isinstance(self.assumptions, tuple) or len(self.assumptions) > 8 or any(
            not isinstance(item, str) or not item.strip() or len(item) > 1000 for item in self.assumptions
        ):
            raise ValueError("Plan assumptions must be up to eight nonempty statements.")
        if not isinstance(self.checks, tuple) or len(self.checks) > 24 or any(
            not isinstance(item, str) or not item.strip() or len(item) > 1000 for item in self.checks
        ):
            raise ValueError("Invalid engine check history.")
        if (self.analysis_start is None) != (self.analysis_end is None):
            raise ValueError("A plan date range requires both start and end.")
        if self.analysis_start is not None and self.analysis_end is not None:
            if not isinstance(self.analysis_start, str) or not isinstance(self.analysis_end, str):
                raise ValueError("Plan dates must be ISO date strings.")
            if date.fromisoformat(self.analysis_start) > date.fromisoformat(self.analysis_end):
                raise ValueError("Plan start date must not be after end date.")
        if not isinstance(self.series, tuple) or not all(isinstance(item, OutputSeries) for item in self.series):
            raise ValueError("Plan output series must be OutputSeries items.")
        if self.series:
            if not 2 <= len(self.series) <= 6:
                raise ValueError("A multi-series plan must define between 2 and 6 output series.")
            labels = [item.label.strip().casefold() for item in self.series]
            if len(set(labels)) != len(labels):
                raise ValueError("Output series labels must be unique.")

    @classmethod
    def from_dict(cls, value: dict) -> "CalculationPlan":
        allowed = {"frequency", "inputs", "assumptions", "checks", "analysis_start", "analysis_end", "series"}
        if not isinstance(value, dict) or not {"frequency", "inputs"} <= set(value) or not set(value) <= allowed:
            raise ValueError("Invalid stored calculation plan.")
        if not isinstance(value["inputs"], list):
            raise ValueError("Invalid stored calculation inputs.")
        if not isinstance(value.get("assumptions", []), list):
            raise ValueError("Invalid stored calculation assumptions.")
        if not isinstance(value.get("checks", []), list):
            raise ValueError("Invalid stored engine check history.")
        if not isinstance(value.get("series", []), list):
            raise ValueError("Invalid stored output series.")
        try:
            return cls(
                value["frequency"], tuple(SeriesInput(**item) for item in value["inputs"]),
                tuple(value.get("assumptions", [])),
                tuple(value.get("checks", [])),
                value.get("analysis_start"), value.get("analysis_end"),
                tuple(OutputSeries(**item) for item in value.get("series", [])),
            )
        except TypeError:
            raise ValueError("Invalid stored calculation input fields.") from None


@dataclass(frozen=True)
class Indicator:
    name: str
    formula: str
    unit: str
    description: str
    plan: CalculationPlan | None = None

    def __post_init__(self) -> None:
        for field, limit in (("name", 120), ("formula", 500), ("unit", 80), ("description", 2000)):
            value = getattr(self, field)
            if not isinstance(value, str) or not value.strip() or len(value) > limit:
                raise ValueError(f"Indicator {field} must contain 1 to {limit} characters.")
        if self.plan is not None and not isinstance(self.plan, CalculationPlan):
            raise ValueError("Invalid indicator calculation plan.")


# Calendar time functions: name -> (positional argument kinds, window bounds for the int argument).
# "expr" is any formula expression; "int" a literal window; "date" a literal ISO base date.
TIME_FUNCTIONS = {
    "lag": (("expr", "int"), (1, 120)),
    "pct_change": (("expr", "int"), (1, 120)),
    "rolling_mean": (("expr", "int"), (2, 120)),
    "rolling_sum": (("expr", "int"), (2, 120)),
    "rebase": (("expr", "date"), None),
    "real": (("expr", "expr", "date"), None),
    # Seasonal adjustment (demetrapy / JDemetra+); optional method "tramoseats" (default) or "x13".
    "sa": (("expr", "?method"), None),
    "trend": (("expr", "?method"), None),
}
SEASONAL_FUNCTIONS = {"sa", "trend"}
SEASONAL_HISTORY = 36  # periods fetched before the range so adjustment is not edge-limited
CALENDAR_PERIODS = {"monthly": "M", "quarterly": "Q-DEC", "annual": "Y-DEC"}
FORMULA_HELP = (
    'Use only series("CODE"), numbers, parentheses, + - * / and calendar functions: lag(x, n), '
    'pct_change(x, n), rolling_mean(x, n), rolling_sum(x, n), rebase(x, "YYYY-MM-DD"), '
    'real(x, cpi, "YYYY-MM-DD"), and seasonal adjustment sa(x) / trend(x) (optional "x13").'
)


def validate_formula(formula: str, available: Collection[str]) -> ast.Expression:
    """Allow only finite constants, series("CODE"), + - * / and the calendar TIME_FUNCTIONS."""
    if not isinstance(formula, str) or not formula.strip() or len(formula) > 500:
        raise ValueError("Formula must contain 1 to 500 characters.")
    try:
        tree = ast.parse(formula, mode="eval")
    except SyntaxError as exc:
        raise ValueError("Invalid formula syntax.") from exc
    if sum(1 for _ in ast.walk(tree)) > 150:
        raise ValueError("Formula is too complex.")
    referenced = set()

    def check(node: ast.AST) -> None:
        if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Sub, ast.Mult, ast.Div)):
            check(node.left)
            check(node.right)
        elif isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
            check(node.operand)
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and not node.keywords:
            name = node.func.id
            if name == "series":
                if len(node.args) != 1 or not isinstance(node.args[0], ast.Constant) or not isinstance(node.args[0].value, str):
                    raise ValueError('series takes one quoted code, e.g. series("SERIES_CODE").')
                code = node.args[0].value
                if code not in available:
                    raise ValueError(f"Unknown source series: {code}")
                referenced.add(code)
                return
            if name not in TIME_FUNCTIONS:
                raise ValueError(f"Unsupported function: {name}. {FORMULA_HELP}")
            kinds, bounds = TIME_FUNCTIONS[name]
            required = sum(1 for kind in kinds if not kind.startswith("?"))
            if not required <= len(node.args) <= len(kinds):
                count = str(required) if required == len(kinds) else f"{required} or {len(kinds)}"
                raise ValueError(f"{name} takes {count} arguments. {FORMULA_HELP}")
            for kind, argument in zip(kinds, node.args):
                if kind == "expr":
                    check(argument)
                elif kind == "?method":
                    if not (isinstance(argument, ast.Constant) and argument.value in {"tramoseats", "x13"}):
                        raise ValueError(f'{name} method must be "tramoseats" or "x13".')
                elif kind == "int":
                    if not (
                        isinstance(argument, ast.Constant) and type(argument.value) is int
                        and bounds[0] <= argument.value <= bounds[1]
                    ):
                        raise ValueError(f"{name} needs a whole number of periods from {bounds[0]} to {bounds[1]}.")
                else:
                    if not isinstance(argument, ast.Constant) or not isinstance(argument.value, str):
                        raise ValueError(f'{name} needs a quoted base date, e.g. "2020-01-01".')
                    try:
                        date.fromisoformat(argument.value)
                    except ValueError:
                        raise ValueError(f"{name} base date must be YYYY-MM-DD.") from None
        elif isinstance(node, ast.Constant) and type(node.value) in (int, float):
            if not math.isfinite(node.value) or abs(node.value) > 1e12:
                raise ValueError("Numeric constants must be finite and no larger than 1e12.")
        else:
            raise ValueError(FORMULA_HELP)

    check(tree.body)
    if not referenced:
        raise ValueError("Formula must reference at least one source series.")
    return tree


def _base_value(values: pd.Series, periods: pd.PeriodIndex, base: str, frequency: str, name: str) -> float:
    target = pd.Period(date.fromisoformat(base), freq=CALENDAR_PERIODS[frequency])
    matches = values[periods == target]
    if matches.empty or pd.isna(matches.iloc[0]) or matches.iloc[0] == 0:
        raise ValueError(
            f"{name}: base period {target} has no nonzero value in the loaded data. "
            "Choose a base period inside the requested range."
        )
    return float(matches.iloc[0])


def evaluate_formula(
    formula: str, data: pd.DataFrame, *, frequency: str | None = None,
) -> tuple[pd.Series, list[str]]:
    """Evaluate against aligned normalized observations, preserving missing values."""
    tree = validate_formula(formula, [code for code in data.columns if code != "period"])
    if "period" not in data or data["period"].isna().any() or data["period"].duplicated().any():
        raise ValueError("Formula data must have non-missing, unique observation periods.")
    warnings = []
    current = None

    def calendar() -> pd.PeriodIndex:
        nonlocal current
        if frequency not in CALENDAR_PERIODS:
            raise ValueError(
                "Calendar functions require an explicit monthly, quarterly or annual calculation frequency."
            )
        if current is None:
            current = pd.DatetimeIndex(data["period"]).to_period(CALENDAR_PERIODS[frequency])
            if current.duplicated().any():
                raise ValueError("Calendar functions require one observation per calculation period.")
        return current

    def shifted(values: pd.Series, n: int) -> pd.Series:
        periods = calendar()
        historical = pd.Series(values.to_numpy(), index=periods)
        return pd.Series(historical.reindex(periods - n).to_numpy(), index=data.index)

    def rolling(values: pd.Series, n: int, how: str) -> pd.Series:
        # Reindex to every calendar period so gaps count as missing; partial windows stay missing.
        periods = calendar()
        full = pd.period_range(periods.min(), periods.max(), freq=periods.freq)
        window = pd.Series(values.to_numpy(), index=periods).reindex(full).rolling(n, min_periods=n)
        result = window.sum() if how == "sum" else window.mean()
        return pd.Series(result.reindex(periods).to_numpy(), index=data.index)

    def divide(left: pd.Series, right: pd.Series) -> pd.Series:
        zero = right.eq(0) & left.notna()
        if zero.any():
            warnings.append(f"Division by zero: {int(zero.sum())} observation(s) are unavailable.")
        return left / right.mask(right.eq(0))

    def calculate(node: ast.AST) -> pd.Series:
        if isinstance(node, ast.Constant):
            return pd.Series(float(node.value), index=data.index)
        if isinstance(node, ast.Call):
            name, args = node.func.id, node.args
            if name == "series":
                return pd.to_numeric(data[args[0].value], errors="raise").astype(float)
            if name == "lag":
                return shifted(calculate(args[0]), args[1].value)
            if name == "pct_change":
                source = calculate(args[0])
                return 100 * (divide(source, shifted(source, args[1].value)) - 1)
            if name in {"rolling_mean", "rolling_sum"}:
                return rolling(calculate(args[0]), args[1].value, name.removeprefix("rolling_"))
            if name == "rebase":
                source = calculate(args[0])
                return 100 * source / _base_value(source, calendar(), args[1].value, frequency, "rebase")
            if name == "real":
                source, prices = calculate(args[0]), calculate(args[1])
                base = _base_value(prices, calendar(), args[2].value, frequency, "real")
                return source * divide(pd.Series(base, index=data.index), prices)
            if name in SEASONAL_FUNCTIONS:
                from evdschat.seasonal import SeasonalError, adjust_values

                periods = calendar()
                method = args[1].value if len(args) > 1 else "tramoseats"
                try:
                    adjusted, notes = adjust_values(calculate(args[0]), periods, frequency, name, method)
                except SeasonalError as exc:
                    raise ValueError(str(exc)) from None
                warnings.extend(note for note in notes if note not in warnings)
                return adjusted
            raise ValueError("Unsupported formula function.")
        if isinstance(node, ast.UnaryOp):
            values = calculate(node.operand)
            return -values if isinstance(node.op, ast.USub) else values
        if isinstance(node, ast.BinOp):
            left, right = calculate(node.left), calculate(node.right)
            if isinstance(node.op, ast.Add):
                values = left + right
            elif isinstance(node.op, ast.Sub):
                values = left - right
            elif isinstance(node.op, ast.Mult):
                values = left * right
            else:
                values = divide(left, right)
            infinite = values.isin([float("inf"), float("-inf")])
            if infinite.any():
                warnings.append(
                    f"Numeric overflow: {int(infinite.sum())} observation(s) are unavailable."
                )
                values = values.mask(infinite)
            return values
        raise ValueError("Unsupported formula node.")

    values = calculate(tree.body)
    values.index = pd.DatetimeIndex(data["period"], name="period")
    values.name = "value"
    return values.sort_index(), warnings


def output_series(indicator: Indicator) -> tuple[OutputSeries, ...]:
    """All output lines for an indicator (one line for single-series, 2-6 for multi-series)."""
    if indicator.plan is not None and indicator.plan.series:
        return indicator.plan.series
    return (OutputSeries(indicator.name, indicator.formula, indicator.unit),)


def referenced_series(formula: str, available: Collection[str]) -> tuple[str, ...]:
    tree = validate_formula(formula, available)
    return tuple(dict.fromkeys(
        node.args[0].value for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "series"
    ))


def all_referenced_series(indicator: Indicator, available: Collection[str]) -> tuple[str, ...]:
    codes: list[str] = list(referenced_series(indicator.formula, available))
    if indicator.plan is not None:
        for item in indicator.plan.series:
            codes.extend(referenced_series(item.formula, available))
    return tuple(dict.fromkeys(codes))


def uses_seasonal(formula: str, available: Collection[str]) -> bool:
    tree = validate_formula(formula, available)
    return any(
        isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in SEASONAL_FUNCTIONS
        for node in ast.walk(tree)
    )


def uses_calendar(formula: str, available: Collection[str]) -> bool:
    tree = validate_formula(formula, available)
    return any(
        isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in TIME_FUNCTIONS
        for node in ast.walk(tree)
    )


def formula_base_dates(formula: str, available: Collection[str]) -> tuple[date, ...]:
    tree = validate_formula(formula, available)
    return tuple(sorted({
        date.fromisoformat(node.args[-1].value) for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in {"rebase", "real"}
    }))


def formula_lookback(formula: str, available: Collection[str]) -> int:
    """Calendar periods of history needed before the first requested period."""
    def need(node: ast.AST) -> int:
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in TIME_FUNCTIONS:
            name, args = node.func.id, node.args
            inner = max(need(argument) for argument in args)
            if name in {"lag", "pct_change"}:
                return inner + args[1].value
            if name in {"rolling_mean", "rolling_sum"}:
                return inner + args[1].value - 1
            if name in SEASONAL_FUNCTIONS:
                return inner + SEASONAL_HISTORY
            return inner
        return max((need(child) for child in ast.iter_child_nodes(node)), default=0)

    return need(validate_formula(formula, available).body)


def load_indicators(path: Path) -> list[Indicator]:
    if not path.exists():
        return []
    with closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)) as connection:
        columns = {row[1] for row in connection.execute("PRAGMA table_info(indicators)")}
        rows = connection.execute(
            "SELECT name, formula, unit, description"
            + (", plan" if "plan" in columns else ", NULL")
            + " FROM indicators ORDER BY name"
        ).fetchall()
    return [
        Indicator(*row[:4], CalculationPlan.from_dict(json.loads(row[4])) if row[4] else None)
        for row in rows
    ]


def _ensure_columns(connection: sqlite3.Connection) -> None:
    columns = {row[1] for row in connection.execute("PRAGMA table_info(indicators)")}
    if "plan" not in columns:
        connection.execute("ALTER TABLE indicators ADD COLUMN plan TEXT")
    if "latest_run" not in columns:
        connection.execute("ALTER TABLE indicators ADD COLUMN latest_run TEXT")
    if "pinned" not in columns:
        connection.execute("ALTER TABLE indicators ADD COLUMN pinned INTEGER NOT NULL DEFAULT 0")


def _validate_run_dir(run_dir: str | None) -> str | None:
    if run_dir is None:
        return None
    if not isinstance(run_dir, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", run_dir):
        raise ValueError("Invalid run directory name.")
    return run_dir


def get_latest_run_dir(name: str, path: Path) -> str | None:
    """Return the indexed latest run directory name for a saved indicator, or None."""
    if not path.exists():
        return None
    with closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)) as connection:
        columns = {row[1] for row in connection.execute("PRAGMA table_info(indicators)")}
        if "latest_run" not in columns:
            return None
        row = connection.execute(
            "SELECT latest_run FROM indicators WHERE name = ?", (name.strip(),)
        ).fetchone()
    if row is None or not row[0]:
        return None
    try:
        return _validate_run_dir(row[0])
    except ValueError:
        return None


def set_latest_run_dir(name: str, run_dir: str | None, path: Path) -> None:
    """Record the latest matching run directory name for a saved indicator."""
    validated = _validate_run_dir(run_dir)
    if not path.exists():
        return
    with closing(sqlite3.connect(path)) as connection, connection:
        _ensure_columns(connection)
        connection.execute(
            "UPDATE indicators SET latest_run = ? WHERE name = ?",
            (validated, name.strip()),
        )


def list_indexed_run_dirs(path: Path) -> set[str]:
    """Return all currently indexed run directory names in the database."""
    if not path.exists():
        return set()
    with closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)) as connection:
        columns = {row[1] for row in connection.execute("PRAGMA table_info(indicators)")}
        if "latest_run" not in columns:
            return set()
        rows = connection.execute(
            "SELECT latest_run FROM indicators WHERE latest_run IS NOT NULL AND latest_run != ''"
        ).fetchall()
    return {row[0] for row in rows if isinstance(row[0], str)}


def list_pinned_names(path: Path) -> set[str]:
    """Return names of saved indicators pinned to the Macro Monitor board."""
    if not path.exists():
        return set()
    with closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)) as connection:
        columns = {row[1] for row in connection.execute("PRAGMA table_info(indicators)")}
        if "pinned" not in columns:
            return set()
        rows = connection.execute("SELECT name FROM indicators WHERE pinned = 1").fetchall()
    return {row[0] for row in rows if isinstance(row[0], str)}


def set_indicator_pinned(name: str, pinned: bool, path: Path) -> None:
    """Pin or unpin a saved indicator on the Macro Monitor board."""
    if not path.exists():
        raise ValueError(f"No saved indicator named {name!r}.")
    with closing(sqlite3.connect(path)) as connection, connection:
        _ensure_columns(connection)
        changed = connection.execute(
            "UPDATE indicators SET pinned = ? WHERE name = ?", (1 if pinned else 0, name.strip()),
        ).rowcount
        if changed != 1:
            raise ValueError(f"No saved indicator named {name!r}.")


def save_indicator(
    indicator: Indicator, path: Path, available: Collection[str], *, latest_run: str | None = None,
) -> None:
    """Persist an approved definition; duplicate names require an explicit rename."""
    references = set(all_referenced_series(indicator, available))
    if indicator.plan is not None and references != {item.code for item in indicator.plan.inputs}:
        raise ValueError("Calculation plan inputs must exactly match the formula's source series.")
    validated_run = _validate_run_dir(latest_run)
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute(
            "CREATE TABLE IF NOT EXISTS indicators ("
            "name TEXT PRIMARY KEY COLLATE NOCASE, formula TEXT NOT NULL, "
            "unit TEXT NOT NULL, description TEXT NOT NULL, plan TEXT, latest_run TEXT)"
        )
        _ensure_columns(connection)
        try:
            connection.execute(
                "INSERT INTO indicators (name, formula, unit, description, plan, latest_run) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (
                    indicator.name.strip(), indicator.formula, indicator.unit, indicator.description,
                    json.dumps(asdict(indicator.plan), ensure_ascii=False) if indicator.plan else None,
                    validated_run,
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise ValueError("An indicator with this name already exists. Choose a new name.") from exc


def _available_for(indicator: Indicator, legacy: Collection[str]) -> Collection[str]:
    return {item.code for item in indicator.plan.inputs} if indicator.plan is not None else legacy


def delete_indicator(name: str, path: Path) -> None:
    if not path.exists():
        raise ValueError(f"No saved indicator named {name!r}.")
    with closing(sqlite3.connect(path)) as connection, connection:
        if connection.execute("DELETE FROM indicators WHERE name = ?", (name,)).rowcount != 1:
            raise ValueError(f"No saved indicator named {name!r}.")


def update_indicator(name: str, indicator: Indicator, path: Path, available: Collection[str]) -> None:
    """Replace a saved definition (optionally renaming it) in one transaction."""
    references = set(all_referenced_series(indicator, available))
    if indicator.plan is not None and references != {item.code for item in indicator.plan.inputs}:
        raise ValueError("Calculation plan inputs must exactly match the formula's source series.")
    if not path.exists():
        raise ValueError(f"No saved indicator named {name!r}.")
    with closing(sqlite3.connect(path)) as connection, connection:
        _ensure_columns(connection)
        try:
            changed = connection.execute(
                "UPDATE indicators SET name = ?, formula = ?, unit = ?, description = ?, plan = ?, "
                "latest_run = NULL WHERE name = ?",
                (
                    indicator.name.strip(), indicator.formula, indicator.unit, indicator.description,
                    json.dumps(asdict(indicator.plan), ensure_ascii=False) if indicator.plan else None, name,
                ),
            ).rowcount
        except sqlite3.IntegrityError as exc:
            raise ValueError("An indicator with this name already exists. Choose a new name.") from exc
        if changed != 1:
            raise ValueError(f"No saved indicator named {name!r}.")


EXPORT_FORMAT = "evdschat/indicators@1"
_ACCEPTED_EXPORT_FORMATS = {EXPORT_FORMAT, "economics-pro/indicators@1"}


def export_indicators(indicators: Collection[Indicator]) -> str:
    return json.dumps(
        {"format": EXPORT_FORMAT, "indicators": [asdict(item) for item in indicators]},
        ensure_ascii=False, indent=2,
    )


def import_indicators(text: str, path: Path, legacy: Collection[str]) -> tuple[list[str], list[str]]:
    """Validate every definition first, then add new names; existing names are skipped, never overwritten."""
    try:
        payload = json.loads(text)
    except ValueError:
        raise ValueError("The file is not valid JSON.") from None
    if not isinstance(payload, dict) or payload.get("format") not in _ACCEPTED_EXPORT_FORMATS or not isinstance(payload.get("indicators"), list):
        raise ValueError("Not an EVDSChat indicator export.")
    if len(payload["indicators"]) > 500:
        raise ValueError("An import can contain at most 500 indicators.")
    parsed = []
    for number, item in enumerate(payload["indicators"], 1):
        try:
            if not isinstance(item, dict) or set(item) != {"name", "formula", "unit", "description", "plan"}:
                raise ValueError("unexpected fields")
            plan = CalculationPlan.from_dict(item["plan"]) if item["plan"] is not None else None
            indicator = Indicator(item["name"], item["formula"], item["unit"], item["description"], plan)
            all_referenced_series(indicator, _available_for(indicator, legacy))
        except (ValueError, TypeError) as exc:
            raise ValueError(f"Indicator {number} is invalid: {exc}") from None
        parsed.append(indicator)
    existing = {item.name.casefold() for item in load_indicators(path)}
    added, skipped = [], []
    for indicator in parsed:
        if indicator.name.strip().casefold() in existing:
            skipped.append(indicator.name)
            continue
        save_indicator(indicator, path, _available_for(indicator, legacy))
        existing.add(indicator.name.strip().casefold())
        added.append(indicator.name)
    return added, skipped
