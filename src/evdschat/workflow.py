from dataclasses import asdict, dataclass, replace
from datetime import date
from pathlib import Path
from collections.abc import Callable, Mapping
from time import monotonic

from evdschat import ai, paths
from evdschat.calculation import CalculationResult, calculate_indicator
from evdschat.discovery import DiscoveredSeries, DiscoveryResult, enrich_series_metadata
from evdschat.indicators import Indicator


@dataclass(frozen=True)
class WorkflowResult:
    discovery: DiscoveryResult
    proposal: Indicator | ai.IndicatorNeedsData
    calculation: CalculationResult | None


@dataclass(frozen=True)
class Conversation:
    """What a follow-up question builds on: the thread so far and the current verified result."""
    questions: tuple[str, ...]
    indicator: Indicator
    discovery: DiscoveryResult


def revision_context(conversation: Conversation) -> dict:
    """Structured description of the current result for the planner (no observations)."""
    indicator, plan = conversation.indicator, conversation.indicator.plan
    return {
        "original_question": conversation.questions[0],
        "earlier_follow_ups": list(conversation.questions[1:]),
        "name": indicator.name, "formula": indicator.formula, "unit": indicator.unit,
        "description": indicator.description,
        "frequency": plan.frequency if plan else None,
        "inputs": [{"code": item.code, "name": item.name, "aggregation": item.aggregation} for item in plan.inputs] if plan else [],
        "assumptions": list(plan.assumptions) if plan else [],
        "analysis_range": [plan.analysis_start, plan.analysis_end] if plan and plan.analysis_start else None,
        "series": [{"label": item.label, "formula": item.formula, "unit": item.unit} for item in plan.series] if plan and plan.series else None,
    }


def _timer(progress: Callable[[str], None] | None) -> Callable[[str], None]:
    started = monotonic()

    def report(message: str) -> None:
        if progress:
            progress(f"{int(monotonic() - started)}s · {message}")
    return report


def _calculate(
    proposal: Indicator, question: str, discovery: DiscoveryResult, start: date, end: date,
    output_root: Path, report: Callable[[str], None], thread: tuple[str, ...] = (),
) -> WorkflowResult:
    plan = proposal.plan
    if plan is None:
        raise ValueError("Automatic research returned an indicator without a verified plan.")
    analysis_start = date.fromisoformat(plan.analysis_start) if plan.analysis_start else start
    analysis_end = date.fromisoformat(plan.analysis_end) if plan.analysis_end else end
    research = {
        "question": question, "discovery": asdict(discovery),
        "requested_range": {"start": start.isoformat(), "end": end.isoformat()},
    }
    if thread:
        research["thread"] = list(thread)
    result = calculate_indicator(proposal, analysis_start, analysis_end, output_root=output_root, research=research, progress=report)
    report("Results ready")
    return WorkflowResult(discovery, proposal, result)


def run_indicator_request(
    prompt: str, start: date, end: date, *, consent: bool,
    output_root: Path = paths.data_dir() / "indicator_runs",
    progress: Callable[[str], None] | None = None,
    seed: DiscoveryResult | None = None, revision: Mapping | None = None, thread: tuple[str, ...] = (),
) -> WorkflowResult:
    """Up to three discovery → plan passes, then local calculation.

    seed starts from already-verified sources (follow-ups); revision is passed through to planning.
    """
    ai._validate_request(prompt, consent)
    if start > end:
        raise ValueError("Start date must not be after end date.")
    sources: dict[str, DiscoveredSeries] = {item.code: item for item in seed.series} if seed else {}
    feedback = ""
    limited = seed.limited if seed else False
    evidence = list(seed.evidence) if seed else []
    explanations = [seed.message] if seed and seed.message else []
    report = _timer(progress)
    proposal: Indicator | ai.IndicatorNeedsData = ai.IndicatorNeedsData("No source metadata was found.")
    extra = {"revision": revision} if revision is not None else {}

    for attempt in range(3):
        query = (
            f"{prompt}\nVerify source units and native frequency for EVERY required input, "
            f"without searching for unrelated series. Do not retrieve observations.{feedback}"
            f"\nRequested observation range: {start.isoformat()} to {end.isoformat()}."
        )
        report(f"Finding source metadata · research pass {attempt + 1}/3")
        discovery = ai.get_assistant().discover_series(query, progress=report)
        previous = dict(sources)
        for item in discovery.series:
            prior = sources.get(item.code)
            if prior and prior.evdspy_metadata and prior.datagroup == item.datagroup:
                item = replace(item, evdspy_metadata=prior.evdspy_metadata)
            if not item.unit or not item.frequency:
                report(f"Reading evdspy metadata: {item.code}")
                item = enrich_series_metadata(item, start)
            sources[item.code] = item
        evidence.extend(item for item in discovery.evidence if item not in evidence)
        explanations.append(discovery.message)
        limited = limited or discovery.limited
        combined = DiscoveryResult(tuple(sources.values()), "\n\n".join(explanations), limited, tuple(evidence))
        if (attempt or seed) and previous == sources:
            report("No new source metadata; stopping repeated research")
            return WorkflowResult(combined, proposal, None)
        proposal = ai.plan_indicator(
            prompt, sources, consent=consent, start=start, end=end, discovery=combined, progress=report, **extra,
        )
        if isinstance(proposal, Indicator):
            return _calculate(proposal, prompt, combined, start, end, output_root, report, thread)
        if proposal.reason != "missing_sources":
            report("Stopped: further source searches cannot resolve this requirement")
            return WorkflowResult(combined, proposal, None)
        feedback = f"\nResolve these remaining requirements using source metadata: {proposal.message}"
    return WorkflowResult(combined, proposal, None)


def run_followup(
    followup: str, conversation: Conversation, start: date, end: date, *, consent: bool,
    output_root: Path = paths.data_dir() / "indicator_runs",
    progress: Callable[[str], None] | None = None,
) -> WorkflowResult:
    """Revise the current result. Re-plans with its verified sources first (no MCP calls);
    searches for more sources only if the planner reports specific missing inputs."""
    ai._validate_request(followup, consent)
    if len(followup) > 500:
        raise ai.AIError("Keep a follow-up to 500 characters; start a new search for a different question.")
    if start > end:
        raise ValueError("Start date must not be after end date.")
    report = _timer(progress)
    revision = revision_context(conversation)
    thread = (*conversation.questions, followup)
    sources = {item.code: item for item in conversation.discovery.series}
    report("Revising the current result with its verified sources")
    proposal = ai.plan_indicator(
        followup, sources, consent=consent, start=start, end=end, discovery=conversation.discovery,
        progress=report, revision=revision,
    )
    if isinstance(proposal, Indicator):
        return _calculate(proposal, followup, conversation.discovery, start, end, output_root, report, thread)
    if proposal.reason != "missing_sources":
        return WorkflowResult(conversation.discovery, proposal, None)
    report("The follow-up needs more sources; searching EVDS")
    search = (
        f"{followup}\nThis refines an earlier question: {conversation.questions[0][:1200]}\n"
        f"Still needed: {proposal.message[:400]}"
    )[:2000]
    return run_indicator_request(
        search, start, end, consent=consent, output_root=output_root, progress=progress,
        seed=conversation.discovery, revision=revision, thread=thread,
    )
