"""Read-only planning tools. No observations, credentials, files or execution tools."""

from collections.abc import Mapping
from dataclasses import asdict
from datetime import date, datetime
import ast
import re

import pandas as pd
from jsonschema import validate

from evdschat.calculation import FREQUENCIES, PERIODS, RANK, source_unit, validate_calculation
from evdschat.discovery import DiscoveredSeries, DiscoveryResult, enrich_series_metadata
from evdschat.indicators import (
    CalculationPlan, Indicator, OutputSeries, SeriesInput, output_series, uses_seasonal, validate_formula,
)


PLAN_SCHEMA = {
    "type": "object",
    "properties": {
        "status": {"type": "string", "enum": ["proposal", "needs_data"]},
        "message": {"type": "string"},
        "needs_data_reason": {
            "type": ["string", "null"], "enum": ["missing_sources", "unsupported_operation", "clarification", None],
        },
        "analysis_range": {
            "type": ["object", "null"],
            "properties": {"start": {"type": "string"}, "end": {"type": "string"}},
            "required": ["start", "end"], "additionalProperties": False,
        },
        **{field: {"type": ["string", "null"]} for field in ("name", "formula", "unit", "description")},
        "target_frequency": {
            "type": ["string", "null"], "enum": ["native", "monthly", "quarterly", "annual", None],
        },
        "inputs": {
            "type": ["array", "null"],
            "items": {
                "type": "object",
                "properties": {
                    "code": {"type": "string"},
                    "aggregation": {"type": "string", "enum": ["none", "last", "mean", "sum"]},
                },
                "required": ["code", "aggregation"], "additionalProperties": False,
            },
        },
        "assumptions": {"type": ["array", "null"], "items": {"type": "string"}},
        "series": {
            "type": ["array", "null"],
            "items": {
                "type": "object",
                "properties": {
                    "label": {"type": "string"},
                    "formula": {"type": "string"},
                    "unit": {"type": "string"},
                },
                "required": ["label", "formula", "unit"],
                "additionalProperties": False,
            },
        },
    },
    "additionalProperties": False,
}
PLAN_SCHEMA["required"] = [key for key in PLAN_SCHEMA["properties"] if key != "series"]
STRICT_PLAN_SCHEMA = {**PLAN_SCHEMA, "required": list(PLAN_SCHEMA["properties"])}


def _bound(row: dict[str, str], key: str) -> tuple[date | None, str | None]:
    value = row.get(key) or row.get(f"{key} Tarihi")
    if not value:
        return None, f"{key}: metadata date not provided."
    for format_string in ("%d-%m-%Y", "%Y-%m-%d", "%d.%m.%Y"):
        try:
            return datetime.strptime(value, format_string).date(), None
        except ValueError:
            continue
    return None, f"{key}: unrecognized metadata date {value!r}; coverage is not verified."


def _is_total_gdp(name: str) -> bool:
    return bool(
        re.search(
            r"gayrisafi\s+yurt\s*[iİı]çi\s+has[ıi]la|gross\s+domestic\s+product|\b(?:GDP|GSY[İIı]?H)\b",
            name, re.IGNORECASE,
        )
        and not re.search(r"sektör|sector|subtotal|katma\s+değer|value\s+added", name, re.IGNORECASE)
    )


def _is_nominal_try(source) -> bool:
    try:
        return source_unit(source)[1] == {"TRY": 1}
    except ValueError:
        return False


_PUBLISHED_SA_RE = re.compile(
    r"mevsim\s+(?:ve\s+takvim\s+)?etkilerinden\s+ar[ıi]nd[ıi]r[ıi]lm[ıi][şs]"
    r"|takvim\s+ve\s+mevsim\s+etkilerinden\s+ar[ıi]nd[ıi]r[ıi]lm[ıi][şs]"
    r"|mevsimsellikten\s+ar[ıi]nd[ıi]r[ıi]lm[ıi][şs]"
    r"|mevsimsel\s+ar[ıi]nd[ıi]r[ıi]lm[ıi][şs]"
    r"|seasonally\s+adjusted"
    r"|seas\.\s*adj"
    r"|cal\.\s*and\s*seas\.\s*adj"
    r"|\(\s*SA\s*\)",
    re.IGNORECASE,
)
_UNADJUSTED_RE = re.compile(
    r"\bunadjusted\b|not\s+seasonally\s+adjusted|ar[ıi]nd[ıi]r[ıi]lmam[ıi][şs]",
    re.IGNORECASE,
)
_SEASONAL_REQUEST_RE = re.compile(
    r"\b(?:seasonally\s+adjusted|seasonal\s+adjustment|seasonally\s+adjust|deseasonali[sz]\w*"
    r"|tramo[\s/-]*seats|x[\s-]*13(?:[\s-]*arima)?|jdemetra\+?|demetrapy)\b"
    r"|mevsimsellikten\s+ar[ıi]nd[ıi]r\w*"
    r"|mevsim\s+(?:ve\s+takvim\s+)?etkilerinden\s+ar[ıi]nd[ıi]r\w*"
    r"|mevsimsel\s+ar[ıi]nd[ıi]r\w*",
    re.IGNORECASE,
)
_LOCAL_SEASONAL_REQUEST_RE = re.compile(
    r"\b(?:demetrapy|tramo[\s/-]*seats|x[\s-]*13(?:[\s-]*arima)?|jdemetra\+?"
    r"|seasonally\s+adjust(?:\s+it)?|deseasonali[sz]\w*|adjust\s+it)\b"
    r"|mevsimsellikten\s+ar[ıi]nd[ıi]r(?!\s*[ıi]lm[ıi][şs])\b"
    r"|mevsim\s+(?:ve\s+takvim\s+)?etkilerinden\s+ar[ıi]nd[ıi]r(?!\s*[ıi]lm[ıi][şs])\b",
    re.IGNORECASE,
)


def _is_published_sa(source: DiscoveredSeries | SeriesInput) -> bool:
    texts = [source.name]
    if isinstance(source, DiscoveredSeries):
        texts.extend(
            str(value) for value in (
                source.group_row.get("Veri Grubu Adı", ""),
                source.evdspy_metadata.get("SERIE.NAME", ""),
                source.evdspy_metadata.get("SERIE.NAME.ENG", ""),
            ) if value
        )
    combined = " ".join(texts)
    return bool(_PUBLISHED_SA_RE.search(combined) and not _UNADJUSTED_RE.search(combined))


def _seasonal_call_codes(tree: ast.AST) -> set[str]:
    codes: set[str] = set()

    def collect(node: ast.AST, inside_sa: bool) -> None:
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            if node.func.id in {"sa", "trend"}:
                for arg in node.args:
                    collect(arg, True)
                return
            if node.func.id == "series" and inside_sa and node.args and isinstance(node.args[0], ast.Constant):
                if isinstance(node.args[0].value, str):
                    codes.add(node.args[0].value)
                return
        for child in ast.iter_child_nodes(node):
            collect(child, inside_sa)

    collect(tree, False)
    return codes


class EngineTools:
    def __init__(
        self, sources: Mapping[str, DiscoveredSeries], *, start: date | None = None,
        end: date | None = None, discovery: DiscoveryResult | None = None,
        request: str = "",
    ) -> None:
        if (start is None) != (end is None) or (start is not None and end is not None and start > end):
            raise ValueError("Provide a valid start/end date pair.")
        self.sources = dict(sources)
        self.start, self.end, self.discovery = start, end, discovery
        self.request = request
        has_gdp_mention = bool(re.search(r"\b(?:GDP|GSY[İIı]?H)\b", request, re.IGNORECASE))
        has_ratio_cue = bool(re.search(
            r"/|\b(?:ratio|share|percent|pct|to\s+(?:nominal\s+|yearly\s+|annual\s+|quarterly\s+)?(?:GDP|GSY[İIı]?H)|"
            r"of\s+(?:nominal\s+|yearly\s+|annual\s+|quarterly\s+)?(?:GDP|GSY[İIı]?H)|"
            r"oran[ıiuü]?|pay[ıiuü]?|bölü)\b",
            request, re.IGNORECASE,
        ))
        has_non_gdp_source = any(not _is_total_gdp(source.name) for source in sources.values())
        self.gdp_ratio_requested = has_gdp_mention and has_ratio_cue and has_non_gdp_source
        quarterly_gdp_requested = re.search(
            r"(?:quarterly|çeyreklik)\s+(?:nominal\s+)?(?:GDP|GSY[İIı]?H)\b", request, re.IGNORECASE,
        )
        yearly_requested = re.search(r"\b(?:yearly|annual\w*|y[ıi]ll[ıi]k)\b", request, re.IGNORECASE)
        self.annual_gdp_required = self.gdp_ratio_requested and (not quarterly_gdp_requested or bool(yearly_requested))
        self.frequency_requested = bool(re.search(
            r"\b(?:yearly|annual\w*|y[ıi]ll[ıi]k|monthly|ayl[ıi]k|quarterly|[çc]eyreklik|[üu][çc]\s+ayl[ıi]k|"
            r"weekly|haftal[ıi]k|daily|g[üu]nl[üu]k)\b",
            request, re.IGNORECASE,
        ))
        self.local_seasonal_requested = bool(_LOCAL_SEASONAL_REQUEST_RE.search(request))
        self.seasonal_requested = self.local_seasonal_requested or bool(_SEASONAL_REQUEST_RE.search(request))
        self.schemas = {
            "inspect_sources": {
                "type": "object", "properties": {"codes": {
                    "type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": 12,
                }},
                "required": ["codes"], "additionalProperties": False,
            },
            "describe_alignment": {
                "type": "object", "properties": {"frequency": {
                    "type": "string", "enum": ["native", "monthly", "quarterly", "annual"],
                }},
                "required": ["frequency"], "additionalProperties": False,
            },
            "validate_plan": PLAN_SCHEMA,
        }
        self.schemas["get_series_metadata"] = self.schemas["inspect_sources"]

    def definitions(self) -> list[dict]:
        descriptions = {
            "inspect_sources": "Inspect verified source rows, group metadata, resolved units, scaling and date coverage. No observations.",
            "describe_alignment": "Inspect supported alignment rules and complete calendar periods in the requested date range. Not observation counts.",
            "validate_plan": "Test a proposed plan locally for source provenance, formula syntax, currency dimensions, frequency and metadata coverage. Returns errors for revision, not economic approval.",
            "get_series_metadata": "Get evdspy series metadata (no observations) for already MCP-verified codes. Returns public metadata only, never observations. Use for missing units/frequency; per-request results are reused.",
        }
        return [
            {"type": "function", "name": name, "description": descriptions[name], "parameters": schema}
            for name, schema in self.schemas.items()
        ]

    def inspect_sources(self, codes: list[str]) -> dict:
        result = {}
        for code in codes:
            if code not in self.sources:
                raise ValueError(f"Unverified source code: {code}")
            source = self.sources[code]
            info = {
                **asdict(source), "source_unit": source.unit, "native_frequency": source.frequency,
                "published_seasonally_adjusted": _is_published_sa(source),
                "coverage": self.coverage(source),
            }
            try:
                factor, _, canonical = source_unit(SeriesInput(
                    source.code, source.name, source.frequency, source.unit, "none", source.datagroup,
                ))
            except ValueError as exc:
                info["normalization_error"] = str(exc)
            else:
                info.update({"canonical_unit": canonical, "normalization_factor": factor})
            result[code] = info
        return result

    def coverage(self, source: DiscoveredSeries) -> dict:
        begin, begin_notice = _bound(source.source_row, "Başlangıç")
        finish, finish_notice = _bound(source.source_row, "Bitiş")
        frequency = FREQUENCIES.get(source.frequency.strip().upper())
        if frequency in PERIODS:
            if begin:
                begin = pd.Period(begin, freq=PERIODS[frequency]).start_time.date()
            if finish:
                finish = pd.Period(finish, freq=PERIODS[frequency]).end_time.date()
        warnings = [notice for notice in (begin_notice, finish_notice) if notice]
        if begin and finish and begin > finish:
            raise ValueError(f"{source.code}: inconsistent source metadata date bounds.")
        overlaps = None
        if self.start is not None and self.end is not None:
            if begin and self.end < begin or finish and self.start > finish:
                overlaps = False
                warnings.append("Requested dates do not overlap source metadata coverage.")
            elif begin and finish:
                overlaps = True
            if begin and self.start < begin or finish and self.end > finish:
                warnings.append("Source metadata covers only part of the requested range.")
        return {
            "start": begin.isoformat() if begin else None, "end": finish.isoformat() if finish else None,
            "warnings": warnings, "note": "Metadata bounds do not prove complete observations.",
            "overlaps_requested_range": overlaps,
        }

    def context(self) -> dict:
        return {
            "verified_sources": self.inspect_sources(list(self.sources)),
            "requested_range": {
                "start": self.start.isoformat() if self.start else None,
                "end": self.end.isoformat() if self.end else None,
            },
            "discovery": asdict(self.discovery) if self.discovery else None,
            "economic_requirements": {
                "stock_gdp_comparison": self.gdp_ratio_requested,
                "total_gdp_not_sector_value_added": self.gdp_ratio_requested,
                "annual_gdp_total_required": self.annual_gdp_required,
                "seasonal_adjustment_requested": self.seasonal_requested,
                "local_demetrapy_requested": self.local_seasonal_requested,
                "note": "These are targeted stock/GDP and seasonal-adjustment checks, not a complete interpretation of every economic request.",
            },
        }

    def _validate_finest_frequency(self, plan: CalculationPlan) -> None:
        """Without an explicit request, do not discard periods by choosing a coarser target."""
        if self.frequency_requested or plan.frequency == "native":
            return
        quarterly_gdp = [
            source.code for source in self.sources.values()
            if _is_total_gdp(source.name) and _is_nominal_try(source)
            and FREQUENCIES.get(source.frequency.strip().upper()) == "quarterly"
        ]
        if quarterly_gdp and any(
            _is_total_gdp(source.name) and FREQUENCIES[source.frequency.strip().upper()] == "annual"
            for source in plan.inputs
        ):
            raise ValueError(
                f"No frequency was requested and quarterly nominal GDP {quarterly_gdp[0]} is verified: use it "
                "at quarterly frequency as the trailing four-quarter sum instead of annual GDP."
            )
        common = max((FREQUENCIES[source.frequency.strip().upper()] for source in plan.inputs), key=RANK.get)
        finest = common if common in PERIODS else "monthly"
        if RANK[plan.frequency] > RANK[finest]:
            raise ValueError(
                f"No frequency was requested, so use the finest common target '{finest}' instead of "
                f"'{plan.frequency}'; coarser output discards available periods. For GDP ratios at "
                "quarterly frequency keep quarterly GDP with none as the trailing four-quarter sum."
            )

    def _validate_gdp_basis(self, indicator: Indicator) -> None:
        if not self.gdp_ratio_requested:
            return
        plan = indicator.plan
        if plan is None:
            raise ValueError("GDP comparison requires a verified plan.")
        gdp = [source for source in plan.inputs if _is_total_gdp(source.name)]
        if not gdp:
            raise ValueError(
                "The requested stock/GDP comparison requires an explicitly identified total GDP series. "
                "Sektörler Toplamı/GSKD (gross value added) or another subtotal cannot substitute for GDP."
            )
        if not self.annual_gdp_required:
            return
        tree = validate_formula(indicator.formula, {source.code for source in plan.inputs})

        def terms(node: ast.AST, code: str) -> list[int] | None:
            if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
                left, right = terms(node.left, code), terms(node.right, code)
                return left + right if left is not None and right is not None else None
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                if node.func.id == "series":
                    return [0] if node.args[0].value == code else None
                if node.func.id == "lag":
                    inner = terms(node.args[0], code)
                    return [index + node.args[1].value for index in inner] if inner is not None else None
                if node.func.id == "rolling_sum":
                    inner = terms(node.args[0], code)
                    return (
                        [index + offset for index in inner for offset in range(node.args[1].value)]
                        if inner is not None else None
                    )
            return None

        for source in gdp:
            frequency = FREQUENCIES[source.frequency.strip().upper()]
            if plan.frequency == "annual" and (
                frequency == "annual" and source.aggregation == "none"
                or frequency == "quarterly" and source.aggregation == "sum"
            ):
                continue
            if plan.frequency == "quarterly" and frequency == "quarterly" and source.aggregation == "none":
                denominators = [
                    node.right for node in ast.walk(tree)
                    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div)
                ]
                if any(
                    sorted(indices) == [0, 1, 2, 3]
                    for denominator in denominators for node in ast.walk(denominator)
                    if (indices := terms(node, source.code)) is not None
                ):
                    continue
            raise ValueError(
                f"{source.code}: yearly GDP must be an actual annual total, not one quarter's flow. "
                "Use annual GDP with annual/none, quarterly GDP with annual/sum, or a quarterly "
                "denominator rolling_sum(series(GDP), 4) (current GDP plus calendar lags 1, 2 and 3). Do not multiply one quarter by four."
            )

    def _validate_seasonal_requirement(self, indicator: Indicator) -> None:
        plan = indicator.plan
        if plan is None:
            return
        codes = {source.code for source in plan.inputs}
        outputs = output_series(indicator)
        has_sa = any(uses_seasonal(item.formula, codes) for item in outputs)
        for item in outputs:
            tree = validate_formula(item.formula, codes)
            for code in _seasonal_call_codes(tree):
                if _is_published_sa(self.sources[code]):
                    raise ValueError(
                        f"{code}: already published as seasonally adjusted by EVDS; do not apply sa()/trend() "
                        "again. Use it directly or select an unadjusted series to adjust locally with demetrapy."
                    )
        if self.local_seasonal_requested and not has_sa:
            raise ValueError(
                "The user requested local seasonal adjustment with demetrapy (TRAMO/SEATS or X13). "
                "Select an unadjusted monthly or quarterly series and wrap it in sa(series(\"CODE\")) (or trend(...))."
            )
        if self.seasonal_requested and not has_sa and not any(_is_published_sa(self.sources[code]) for code in codes):
            raise ValueError(
                "Seasonally adjusted data was requested, but EVDS did not provide a published seasonally adjusted "
                "series for this plan and the formula does not call sa(). Wrap the unadjusted monthly or quarterly "
                "series in sa(series(\"CODE\")) to seasonally adjust it locally with demetrapy."
            )

    def build_indicator(self, payload: dict) -> Indicator:
        validate(payload, PLAN_SCHEMA)
        if payload["status"] != "proposal":
            raise ValueError("Plan validation requires a proposal.")
        if not isinstance(payload["inputs"], list):
            raise ValueError("Plan inputs must be a list.")
        assumptions = payload["assumptions"]
        if not isinstance(assumptions, list) or not 3 <= len(assumptions) <= 8:
            raise ValueError("State 3 to 8 assumptions covering source selection, currency and stock/flow alignment.")
        inputs = []
        for item in payload["inputs"]:
            code = item["code"]
            if code not in self.sources:
                raise ValueError(f"Unverified source code: {code}")
            source = self.sources[code]
            inputs.append(SeriesInput(
                source.code, source.name, source.frequency, source.unit, item["aggregation"], source.datagroup,
            ))
        if payload["needs_data_reason"] is not None:
            raise ValueError("A proposal must not contain a missing-data reason.")
        start, end = self.start, self.end
        if payload["analysis_range"] is not None:
            start = date.fromisoformat(payload["analysis_range"]["start"])
            end = date.fromisoformat(payload["analysis_range"]["end"])
            if start > end:
                raise ValueError("Plan start date must not be after end date.")
        raw_series = payload.get("series")
        output_list: tuple[OutputSeries, ...] = ()
        if raw_series is not None:
            if not isinstance(raw_series, list) or not 2 <= len(raw_series) <= 6:
                raise ValueError("Multi-series plans require 2 to 6 output series (or set series to null for one line).")
            output_list = tuple(OutputSeries(item["label"], item["formula"], item["unit"]) for item in raw_series)
        formula = output_list[0].formula if output_list else payload["formula"]
        unit = output_list[0].unit if output_list else payload["unit"]
        plan = CalculationPlan(
            payload["target_frequency"], tuple(inputs), tuple(assumptions),
            analysis_start=start.isoformat() if start else None, analysis_end=end.isoformat() if end else None,
            series=output_list,
        )
        indicator = Indicator(payload["name"], formula, unit, payload["description"], plan)
        validate_calculation(indicator)
        self._validate_gdp_basis(indicator)
        self._validate_seasonal_requirement(indicator)
        self._validate_finest_frequency(plan)
        frequency = (
            FREQUENCIES[inputs[0].frequency.strip().upper()]
            if plan.frequency == "native" else plan.frequency
        )
        range_engine = EngineTools(self.sources, start=start, end=end)
        if range_engine.describe_alignment(frequency)["complete_calendar_periods"] == 0:
            raise ValueError("The requested range contains no complete target calendar periods.")
        for source in inputs:
            if range_engine.coverage(self.sources[source.code])["overlaps_requested_range"] is False:
                raise ValueError(f"{source.code}: requested dates do not overlap source metadata coverage.")
        return indicator

    def describe_alignment(self, frequency: str) -> dict:
        count = None
        if frequency in PERIODS and self.start is not None and self.end is not None:
            periods = pd.period_range(self.start, self.end, freq=PERIODS[frequency])
            count = sum(
                period.start_time.date() >= self.start and period.end_time.date() <= self.end
                for period in periods
            )
        return {
            "frequency": frequency, "complete_calendar_periods": count,
            "rules": [
                "No upsampling, interpolation or forward fill.",
                "none retains native frequency; finer-to-coarser alignment requires last, mean or sum.",
                "Monthly/quarterly sums and means need all nonmissing constituent periods.",
                "Annual nominal GDP can be constructed from quarterly GDP using annual target plus sum; all four quarters must be present. A quarterly source does not require a single-quarter GDP denominator.",
                "For quarterly output against a rolling annual GDP total, retain quarterly GDP with none and use rolling_sum(series(\"GDP_CODE\"), 4) (or the current level plus calendar lags 1, 2 and 3). Missing quarters stay missing; do not multiply one quarter by four.",
                "Stock last requires the terminal month/quarter. Daily/weekly inputs are aggregated by EVDS to the target frequency (last = last published observation in the period, mean = EVDS average); a period counts only if the series' published coverage reaches within seven days of its end (and of its start for mean).",
                "Daily/weekly sums and summing FX rates are unsupported.",
                "Calendar-period counts are not observed-data or trading-day counts.",
                "lag(x, n), pct_change(x, n), rolling_mean(x, n) and rolling_sum(x, n) use n calendar target periods, not n rows; any missing period inside a window leaves the result missing. Lookback observations are fetched automatically.",
                "sa(x) and trend(x) run JDemetra+ TRAMO/SEATS RSAfull (or X13 RSA5 with a second argument \"x13\") locally on the most recent gap-free span; monthly or quarterly targets only, at least three years of data, 36 extra periods of history are fetched automatically. Turkish working days, official public holidays, and Ramazan/Kurban Bayramı moving holidays are modelled via demetrapy.",
                "rebase(x, \"YYYY-MM-DD\") returns an index (unit: index) equal to 100 in the base period; real(x, cpi, \"YYYY-MM-DD\") converts x to base-period prices and keeps x's unit (cpi must have unit index). Base periods before the range are fetched automatically.",
            ],
        }

    def call(self, name: str, arguments: dict) -> dict:
        if name not in self.schemas:
            raise ValueError("Tool is outside the read-only engine allowlist.")
        validate(arguments, self.schemas[name])
        if name == "inspect_sources":
            return self.inspect_sources(arguments["codes"])
        if name == "get_series_metadata":
            for code in arguments["codes"]:
                if code not in self.sources:
                    raise ValueError(f"Unverified source code: {code}")
            for code in arguments["codes"]:
                self.sources[code] = enrich_series_metadata(self.sources[code], self.start or date.today())
            return self.inspect_sources(arguments["codes"])
        if name == "describe_alignment":
            return self.describe_alignment(arguments["frequency"])
        indicator = self.build_indicator(arguments)
        plan = indicator.plan
        if plan is None:
            raise ValueError("Plan is missing.")
        range_engine = EngineTools(
            self.sources,
            start=date.fromisoformat(plan.analysis_start) if plan.analysis_start else self.start,
            end=date.fromisoformat(plan.analysis_end) if plan.analysis_end else self.end,
        )
        return {
            "valid": True, "indicator": asdict(indicator),
            "coverage": {source.code: range_engine.coverage(self.sources[source.code]) for source in plan.inputs},
            "economic_review": "Units and alignment passed. Economic appropriateness still requires reviewing source definitions and the stated assumptions.",
        }
