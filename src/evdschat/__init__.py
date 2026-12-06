"""Economic data workflows and local EVDS formula engine."""

from importlib.metadata import PackageNotFoundError, version as _package_version
from pathlib import Path

from evdschat.dsl import (
    CalcResult,
    Expr,
    ask,
    calc,
    lag,
    pct_change,
    real,
    rebase,
    rolling_mean,
    rolling_sum,
    sa,
    series,
    trend,
)


def _resolve_version() -> str:
    pyproject = Path(__file__).resolve().parents[2] / "pyproject.toml"
    if pyproject.is_file():
        import tomllib

        project = tomllib.loads(pyproject.read_text(encoding="utf-8")).get("project", {})
        if project.get("name") == "evdschat" and project.get("version"):
            return str(project["version"])
    try:
        return _package_version("evdschat")
    except PackageNotFoundError:
        return "0.0.0+local"


__version__ = _resolve_version()

__all__ = [
    "CalcResult",
    "Expr",
    "__version__",
    "ask",
    "calc",
    "lag",
    "pct_change",
    "real",
    "rebase",
    "rolling_mean",
    "rolling_sum",
    "sa",
    "series",
    "trend",
]
