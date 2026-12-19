"""Integration tests for full SearchOrchestrator workflows:
- Multiple concurrent sources
- Partial failure isolation (one source crashes/errors while others succeed)
- Duplicate handling across sources
- Empty results
- Search cancellation
"""

import asyncio
import time

import pytest

from app.core.phone_parser import parse_phone_number
from app.core.result_aggregator import ResultAggregator
from app.core.search_orchestrator import SearchOrchestrator
from app.schemas.result import SourceCategory, SourceOutcome, SourceStatus
from app.sources.base import (
    BaseSourceAdapter,
    ExecutionContext,
    RawSourceHit,
    SourceDefinition,
    SourceExecutionResult,
)


def _make_def(sid: str, name: str, cat: SourceCategory = SourceCategory.OTHER) -> SourceDefinition:
    return SourceDefinition(
        id=sid,
        name=name,
        domain=f"{sid}.example.com",
        category=cat,
        source_type="test",
        integration_method="test",
        enabled=True,
        availability="available",
        status=SourceStatus.INTEGRATED,
        priority="P1",
        description="Synthetic test adapter",
        adapter_type="test",
    )


class _SuccessAdapter(BaseSourceAdapter):
    def __init__(self, defn: SourceDefinition, urls: list[str], delay: float = 0.02) -> None:
        super().__init__(defn)
        self._urls = urls
        self._delay = delay

    async def search(self, phone, ctx: ExecutionContext) -> SourceExecutionResult:
        await asyncio.sleep(self._delay)
        hits = [
            RawSourceHit(
                source_id=self.source_id,
                source_name=self.source_name,
                url=u,
                title=f"Hit from {self.source_name}",
                snippet=f"Public mention of {phone.national}",
                category=self.category,
                query_used=phone.national,
            )
            for u in self._urls
        ]
        return SourceExecutionResult(
            source_id=self.source_id,
            source_name=self.source_name,
            category=self.category,
            outcome=SourceOutcome.AVAILABLE if hits else SourceOutcome.NO_RESULTS,
            hits=hits,
            updated_status=SourceStatus.AVAILABLE if hits else SourceStatus.NO_RESULTS,
        )


class _CrashingAdapter(BaseSourceAdapter):
    async def search(self, phone, ctx: ExecutionContext) -> SourceExecutionResult:
        await asyncio.sleep(0.01)
        raise RuntimeError("Simulated network failure")


class _SlowAdapter(BaseSourceAdapter):
    async def search(self, phone, ctx: ExecutionContext) -> SourceExecutionResult:
        await asyncio.sleep(5.0)
        return SourceExecutionResult(
            source_id=self.source_id,
            source_name=self.source_name,
            category=self.category,
            outcome=SourceOutcome.NO_RESULTS,
        )


@pytest.mark.asyncio
async def test_concurrent_workflow_partial_failure_and_dedup(temp_settings):
    phone = parse_phone_number("0912345678", "VN")
    defs = [
        _make_def("src_a", "Source A", SourceCategory.RECRUITMENT),
        _make_def("src_b", "Source B", SourceCategory.FORUMS),
        _make_def("src_crash", "Crashing Source", SourceCategory.DOCUMENTS),
        _make_def("src_empty", "Empty Source", SourceCategory.CLASSIFIEDS),
    ]
    adapters = [
        _SuccessAdapter(defs[0], ["https://topcv.vn/job/1?utm_source=a", "https://topcv.vn/job/2"]),
        _SuccessAdapter(defs[1], ["https://topcv.vn/job/1"]),  # duplicate of src_a
        _CrashingAdapter(defs[2]),
        _SuccessAdapter(defs[3], []),
    ]

    orchestrator = SearchOrchestrator(temp_settings)
    progress_events = []

    async def on_prog(p):
        progress_events.append(p)

    raw_hits, exec_results, cancelled = await orchestrator.run(
        phone=phone,
        adapters=adapters,
        provider_pool=[],
        on_progress=on_prog,
    )

    assert cancelled is False
    assert len(exec_results) == 4
    by_id = {r.source_id: r for r in exec_results}
    assert by_id["src_a"].outcome == SourceOutcome.AVAILABLE
    assert by_id["src_b"].outcome == SourceOutcome.AVAILABLE
    assert by_id["src_crash"].outcome == SourceOutcome.UNKNOWN_ERROR
    assert by_id["src_empty"].outcome == SourceOutcome.NO_RESULTS

    agg = ResultAggregator(source_definitions=defs)
    unique, dup_count, _ = agg.aggregate(raw_hits, phone)
    assert len(unique) == 2
    assert dup_count == 1
    assert any(p.state == "failed" and p.source_id == "src_crash" for p in progress_events)


@pytest.mark.asyncio
async def test_no_results_workflow(temp_settings):
    phone = parse_phone_number("02101234567", "VN")
    defs = [_make_def("src_1", "Empty 1"), _make_def("src_2", "Empty 2")]
    adapters = [_SuccessAdapter(d, []) for d in defs]

    orchestrator = SearchOrchestrator(temp_settings)
    raw_hits, exec_results, cancelled = await orchestrator.run(
        phone=phone, adapters=adapters, provider_pool=[]
    )
    assert cancelled is False
    assert raw_hits == []
    assert all(r.outcome == SourceOutcome.NO_RESULTS for r in exec_results)


@pytest.mark.asyncio
async def test_cancellation_aborts_slow_sources_quickly(temp_settings):
    phone = parse_phone_number("0912345678", "VN")
    defs = [_make_def("slow_1", "Slow 1"), _make_def("slow_2", "Slow 2")]
    adapters = [_SlowAdapter(d) for d in defs]

    cancel_event = asyncio.Event()

    async def trigger_cancel():
        await asyncio.sleep(0.1)
        cancel_event.set()

    orchestrator = SearchOrchestrator(temp_settings)
    started = time.perf_counter()
    asyncio.create_task(trigger_cancel())
    _, exec_results, cancelled = await orchestrator.run(
        phone=phone,
        adapters=adapters,
        provider_pool=[],
        cancel_event=cancel_event,
    )
    elapsed = time.perf_counter() - started

    assert cancelled is True
    assert elapsed < 1.5
    assert all(r.outcome == SourceOutcome.CANCELLED for r in exec_results)
