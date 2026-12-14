from __future__ import annotations

import asyncio
import time

import pytest
from lab3_helpers import (
    CountingAdapter,
    ErrorModel,
    FlakyAnalyzer,
    Probe,
    SlowAnalyzer,
    SlowModel,
)

from school_lab.ai import (
    BatchConfig,
    InvalidModelResponse,
    LimitedModelAdapter,
    ModelAdapter,
    ModelUnavailable,
    StubFeedbackAnalyzer,
    parse_feedback,
)
from school_lab.analysis import AnalysisContext, AnalysisFailure
from school_lab.application import build_registry
from school_lab.executor import ExecutionConfig
from school_lab.job_manager import JobManager
from school_lab.jobs import JobError, JobErrorCode, JobStatus
from school_lab.registry import AnalyzerRegistry


def _context(assignment) -> AnalysisContext:
    return AnalysisContext(assignment=assignment)


def test_limited_adapter_satisfies_model_protocol() -> None:
    adapter = LimitedModelAdapter(CountingAdapter())

    assert isinstance(adapter, ModelAdapter)
    assert adapter.batch_config.batch_size == 1


def test_limited_adapter_limits_parallel_model_calls(submission, assignment) -> None:
    model = SlowModel(delay=0.03)
    adapter = LimitedModelAdapter(
        model,
        batch=BatchConfig(batch_size=1, model_concurrency_limit=2),
    )
    analyzer = StubFeedbackAnalyzer(adapter)
    context = _context(assignment)

    async def scenario() -> list[object]:
        tasks = [
            asyncio.create_task(asyncio.to_thread(analyzer.analyze, submission, context))
            for _ in range(4)
        ]
        return await asyncio.gather(*tasks)

    results = asyncio.run(scenario())

    assert len(results) == 4
    assert model.probe.calls == 4
    assert model.probe.max_active <= 2
    assert adapter.max_active <= 2


def test_batch_size_is_fixed_and_applied() -> None:
    inner = CountingAdapter()
    adapter = LimitedModelAdapter(
        inner,
        batch=BatchConfig(batch_size=2, model_concurrency_limit=1),
    )
    payloads = [{"submission_id": f"sub-{index}"} for index in range(5)]

    results = adapter.generate_batch(payloads)

    assert len(results) == 5
    assert len(inner.payloads) == 5
    assert adapter.batch_config.batch_size == 2
    assert (
        adapter.batch_config.config_hash()
        == BatchConfig(batch_size=2, model_concurrency_limit=1).config_hash()
    )


def test_parse_feedback_raises_typed_invalid_response() -> None:
    with pytest.raises(InvalidModelResponse):
        parse_feedback({"schema_version": 1, "explanation": "x"})
    assert issubclass(InvalidModelResponse, AnalysisFailure)


def test_model_timeout_maps_to_own_code() -> None:
    adapter = LimitedModelAdapter(ErrorModel(TimeoutError("timed out")))

    with pytest.raises(JobError) as error:
        adapter.generate({"submission_id": "sub-001"})

    assert error.value.code is JobErrorCode.MODEL_TIMEOUT


def test_model_unavailable_maps_to_own_code() -> None:
    adapter = LimitedModelAdapter(ErrorModel(ConnectionError("offline")))

    with pytest.raises(JobError) as error:
        adapter.generate({"submission_id": "sub-001"})

    assert error.value.code is JobErrorCode.MODEL_UNAVAILABLE


def test_explicit_model_unavailable_maps_to_own_code() -> None:
    adapter = LimitedModelAdapter(ErrorModel(ModelUnavailable("down")))

    with pytest.raises(JobError) as error:
        adapter.generate({})

    assert error.value.code is JobErrorCode.MODEL_UNAVAILABLE


def test_timeout_and_unavailable_codes_differ() -> None:
    timeout = _job_error_code(ErrorModel(TimeoutError()))
    unavailable = _job_error_code(ErrorModel(ConnectionError()))

    assert timeout is JobErrorCode.MODEL_TIMEOUT
    assert unavailable is JobErrorCode.MODEL_UNAVAILABLE
    assert timeout is not unavailable


def _job_error_code(model: object) -> JobErrorCode:
    adapter = LimitedModelAdapter(model)  # type: ignore[arg-type]
    try:
        adapter.generate({})
    except JobError as exc:
        return exc.code
    raise AssertionError("Ожидалась ошибка модельного адаптера")


def test_invalid_model_response_status_in_manager(submission, assignment) -> None:
    class BrokenModel:
        def generate(self, payload: object) -> object:
            return {"schema_version": 1}

    registry = AnalyzerRegistry()
    adapter = LimitedModelAdapter(BrokenModel(), batch=BatchConfig(1, 1))
    registry.register("stub-feedback", lambda: StubFeedbackAnalyzer(adapter))
    manager = JobManager(
        config=ExecutionConfig(concurrency_limit=1, queue_limit=4, timeout_s=5),
        registry=registry,
    )
    manager.submit(submission, _context(assignment), "stub-feedback")

    outcomes = asyncio.run(manager.run_pending())
    manager.shutdown()

    assert outcomes[0].job.status is JobStatus.FAILED
    assert outcomes[0].job.error_code == JobErrorCode.INVALID_MODEL_RESPONSE.value


def test_model_unavailable_status_in_manager(submission, assignment) -> None:
    registry = AnalyzerRegistry()
    adapter = LimitedModelAdapter(ErrorModel(ConnectionError("offline")))
    registry.register("stub-feedback", lambda: StubFeedbackAnalyzer(adapter))
    manager = JobManager(
        config=ExecutionConfig(concurrency_limit=1, queue_limit=4, timeout_s=5),
        registry=registry,
    )
    manager.submit(submission, _context(assignment), "stub-feedback")

    outcomes = asyncio.run(manager.run_pending())
    manager.shutdown()

    assert outcomes[0].job.status is JobStatus.FAILED
    # Модель недоступна: код повторяемый, поэтому после исчерпания попыток
    # задание закрывается кодом retry_exhausted; причина видна в первой попытке.
    assert outcomes[0].job.error_code == JobErrorCode.RETRY_EXHAUSTED.value
    assert outcomes[0].attempts[0].error_code == JobErrorCode.MODEL_UNAVAILABLE.value


def test_stub_and_real_adapter_share_job_control(submission, assignment) -> None:
    class RealisticAdapter:
        def generate(self, payload: object) -> object:
            return {
                "schema_version": 1,
                "explanation": "Ответ внешней модели.",
                "review_required": False,
            }

    stub_registry = build_registry()
    real_registry = build_registry(LimitedModelAdapter(RealisticAdapter()))
    config = ExecutionConfig(concurrency_limit=2, queue_limit=4, timeout_s=5)

    reports = []
    for registry in (stub_registry, real_registry):
        manager = JobManager(config=config, registry=registry)
        manager.submit(submission, _context(assignment), "stub-feedback")
        outcomes = asyncio.run(manager.run_pending())
        manager.shutdown()
        assert outcomes[0].job.status is JobStatus.SUCCEEDED
        reports.append(outcomes[0].report)

    assert reports[0] is not None and reports[1] is not None
    assert reports[0].findings[0].kind == reports[1].findings[0].kind


def test_collect_errors_keeps_successful_results(submission, assignment) -> None:
    probe = Probe()
    flaky = FlakyAnalyzer(probe=probe)
    working = SlowAnalyzer(delay=0.0)
    registry = AnalyzerRegistry()
    registry.register("flaky", lambda: flaky)
    registry.register("slow", lambda: working)
    config = ExecutionConfig(concurrency_limit=2, queue_limit=8, timeout_s=5)
    manager = JobManager(config=config, registry=registry)

    context = _context(assignment)
    flaky_job = manager.submit(submission, context, "flaky")
    working_job = manager.submit(submission, context, "slow")

    outcomes = asyncio.run(manager.run_pending())
    manager.shutdown()

    by_id = {outcome.job.job_id: outcome for outcome in outcomes}
    assert by_id[flaky_job.job_id].job.status is JobStatus.FAILED
    assert by_id[flaky_job.job_id].job.error_code == JobErrorCode.ANALYSIS_ERROR.value
    assert by_id[working_job.job_id].job.status is JobStatus.SUCCEEDED
    assert by_id[working_job.job_id].report is not None


def test_fail_fast_propagates_failure(submission, assignment) -> None:
    registry = AnalyzerRegistry()
    registry.register("flaky", FlakyAnalyzer)
    config = ExecutionConfig(
        concurrency_limit=1,
        queue_limit=4,
        timeout_s=5,
        fail_fast=True,
    )
    manager = JobManager(config=config, registry=registry)
    manager.submit(submission, _context(assignment), "flaky")

    with pytest.raises(AnalysisFailure):
        asyncio.run(manager.run_pending())
    manager.shutdown()


def test_limited_adapter_counts_calls() -> None:
    inner = CountingAdapter()
    adapter = LimitedModelAdapter(inner)

    started = time.perf_counter()
    adapter.generate({"submission_id": "sub-1"})
    adapter.generate({"submission_id": "sub-2"})

    assert adapter.call_count == 2
    assert len(inner.payloads) == 2
    assert time.perf_counter() >= started
