"""One chart style for the whole app (ECharts, theme-aware, gaps kept visible)."""

import pandas as pd
import streamlit as st


def _spans_zero(frame: pd.DataFrame, columns: list[str]) -> bool:
    numeric = frame[columns].apply(pd.to_numeric, errors="coerce")
    minimum = numeric.min().min()
    maximum = numeric.max().max()
    return bool(pd.notna(minimum) and pd.notna(maximum) and minimum < 0 < maximum)


def line_chart(
    frame: pd.DataFrame, columns: dict[str, str], *, alt: str, height: int = 320, key: str | None = None,
    connect_gaps: bool = False, muted: set[str] | None = None,
) -> None:
    """Draw `columns` (column -> unit) of `frame` (with a "period" column) against time.

    Up to two distinct units get their own y axis; callers must not pass more. Missing values stay
    as gaps unless connect_gaps (used only to join mixed-frequency series, never to fill values).
    """
    axes = list(dict.fromkeys(columns.values()))
    if len(axes) > 2:
        raise ValueError("A chart can show at most two units; index the series to compare more.")
    multi = len(columns) > 1
    muted_cols = muted or set()
    has_inside_zoom = len(frame) > 24
    has_slider = len(frame) > 36 and height >= 280
    axis_columns = {
        index: [col for col, unit in columns.items() if unit == axis_unit]
        for index, axis_unit in enumerate(axes)
    }
    zero_axes = {index for index, cols in axis_columns.items() if _spans_zero(frame, cols)}
    zero_marked: set[int] = set()

    series_specs: list[dict] = []
    for column, unit in columns.items():
        axis_index = axes.index(unit)
        is_muted = column in muted_cols
        spec: dict = {
            "type": "line",
            "name": column,
            "encode": {"x": "period", "y": column},
            "yAxisIndex": axis_index,
            "showSymbol": False if is_muted else len(frame) <= 48,
            "symbolSize": 5,
            "lineStyle": {"width": 1.6, "opacity": 0.55} if is_muted else {"width": 2.4 if muted_cols else 2.25},
            "z": 1 if is_muted else 3,
            "connectNulls": connect_gaps,
        }
        if not multi:
            spec["areaStyle"] = {"opacity": 0.08}
        else:
            spec["emphasis"] = {"focus": "series"}
        if axis_index in zero_axes and axis_index not in zero_marked:
            spec["markLine"] = {
                "silent": True,
                "symbol": ["none", "none"],
                "label": {"show": False},
                "lineStyle": {"type": "dashed", "width": 1, "opacity": 0.45},
                "data": [{"yAxis": 0}],
            }
            zero_marked.add(axis_index)
        series_specs.append(spec)

    toolbox_features: dict = {"saveAsImage": {"title": "Save as PNG", "pixelRatio": 2}}
    if has_inside_zoom:
        toolbox_features["restore"] = {"title": "Reset zoom"}

    zoom: list[dict] = []
    if has_inside_zoom:
        zoom.append({"type": "inside"})
    if has_slider:
        zoom.append({"type": "slider", "height": 20, "bottom": 4})

    st.echarts_chart(
        {
            "dataset": {"source": frame[["period", *columns]]},
            "tooltip": {
                "trigger": "axis",
                "axisPointer": {"type": "line"},
                "valueFormatter": "localized",
            },
            "legend": {"show": multi, "top": 0, "left": 0, "right": 76, "type": "scroll"},
            "toolbox": {"right": 0, "top": -4, "feature": toolbox_features},
            "grid": {
                "left": 12,
                "right": 12,
                "top": 52 if multi else 36,
                "bottom": 38 if has_slider else 12,
                "containLabel": True,
            },
            "xAxis": {"type": "time", "axisLine": {"show": False}},
            "yAxis": [
                {
                    "type": "value",
                    "name": unit,
                    "nameGap": 12,
                    "scale": True,
                    "axisLabel": {"formatter": "compact"},
                    "splitLine": {"show": index == 0, "lineStyle": {"type": "dashed", "opacity": 0.4}},
                    "nameTextStyle": {"align": "left" if index == 0 else "right"},
                }
                for index, unit in enumerate(axes)
            ],
            "series": series_specs,
            **({"dataZoom": zoom} if zoom else {}),
        },
        height=height, key=key, alt=alt,
    )
