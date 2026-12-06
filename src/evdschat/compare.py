"""Put several indicators on one time axis without inventing values."""

from dataclasses import dataclass

import pandas as pd


@dataclass(frozen=True)
class Comparison:
    frame: pd.DataFrame  # "period" column plus one column per indicator name
    units: dict[str, str]  # displayed unit per column
    base: pd.Timestamp | None  # indexing base period, when indexed
    notes: tuple[str, ...]


def compare(series: dict[str, tuple[pd.Series, str]], *, indexed: bool) -> Comparison:
    """Outer-join on period (mixed frequencies stay sparse, never filled).

    indexed=True rebases every series to 100 at the first period where all of them have a value.
    Series whose base value is zero or negative cannot be indexed meaningfully and are left out.
    """
    if not series:
        raise ValueError("Choose at least one indicator to compare.")
    wide = pd.concat({name: values for name, (values, _) in series.items()}, axis=1, sort=True).sort_index()
    units = {name: unit for name, (_, unit) in series.items()}
    notes: list[str] = []
    base = None
    if indexed:
        common = wide.dropna()
        if common.empty:
            raise ValueError("These indicators share no period with values, so they cannot be indexed together.")
        base = common.index[0]
        for name in list(wide.columns):
            start = wide.at[base, name]
            if start <= 0:
                notes.append(f"{name} is left out: its value in the base period is not positive, so it cannot be indexed.")
                wide = wide.drop(columns=name)
                units.pop(name)
                continue
            wide[name] = 100 * wide[name] / start
            units[name] = f"index, {base:%b %Y} = 100"
        if wide.empty:
            raise ValueError("None of these indicators can be indexed from a positive base value.")
    wide.index.name = "period"
    return Comparison(wide.reset_index(), units, base, tuple(notes))
