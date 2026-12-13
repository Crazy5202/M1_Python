"""Сценарии этапа Б: приём сдачи, запуск анализа, чтение и отмена.

Сервис — единственное место, где HTTP-слой узнаёт правила доступа. Правило
одно и то же для всех объектов: если principal не владелец сдачи и не
преподаватель этого задания, ответ неотличим от «объекта нет» (404), поэтому
существование чужой работы не раскрывается.

Все записи выполняются через `JobManager`/`JobStore`, поэтому границы
транзакций описаны в одном месте — в SQLite-адаптере.
"""

from __future__ import annotations

from dataclasses import dataclass
from uuid import uuid4

from .analysis import AnalysisContext, AnalysisReport
from .config import Settings
from .errors import SubmissionError
from .job_manager import JobManager
from .job_store import IdempotencyConflict
from .jobs import AnalysisJob, JobQueueFull, JobStatus
from .lab3_auth import Principal
from .models import Assignment, Submission
from .registry import AnalyzerRegistry
from .report_io import report_to_dict
from .repository import SubmissionRepository
from .service import SubmissionService


class ApiError(Exception):
    """Ошибка HTTP-слоя с устойчивым кодом и статусом."""

    def __init__(
        self,
        status: int,
        code: str,
        field: str,
        message: str,
        *,
        job_id: str | None = None,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.field = field
        self.message = message
        self.job_id = job_id

    def to_dict(self) -> dict[str, object]:
        payload: dict[str, object] = {
            "code": self.code,
            "field": self.field,
            "message": self.message,
        }
        if self.job_id is not None:
            payload["job_id"] = self.job_id
        return payload


def _not_found(name: str = "object") -> ApiError:
    return ApiError(404, "not_found", name, "Объект не найден")


def _forbidden(message: str) -> ApiError:
    return ApiError(403, "forbidden", "access", message)


@dataclass(frozen=True, slots=True)
class AnalysisLaunch:
    """Результат постановки анализа: тело ответа и признак повтора."""

    job: AnalysisJob
    replayed: bool

    @property
    def status(self) -> int:
        return 200 if self.replayed else 202

    def to_dict(self) -> dict[str, object]:
        return {
            "job_id": self.job.job_id,
            "submission_id": self.job.submission_id,
            "analyzer_id": self.job.analyzer_id,
            "status": self.job.status.value,
            "attempt_no": self.job.attempt_no,
            "attempt_id": self.job.attempt_id,
            "correlation_id": self.job.correlation_id,
            "replayed": self.replayed,
        }


class Lab3Service:
    """Прикладные операции поверх SQLite-хранилища и менеджера заданий."""

    def __init__(
        self,
        *,
        repository: SubmissionRepository,
        assignments: dict[str, Assignment] | None = None,
        manager: JobManager,
        registry: AnalyzerRegistry,
        settings: Settings | None = None,
        provenance: dict[str, object] | None = None,
    ) -> None:
        self.repository = repository
        self.assignments = dict(assignments or {})
        self.manager = manager
        self.registry = registry
        self.settings = settings or Settings()
        self.provenance = dict(provenance or {})
        self.submission_service = SubmissionService(repository)

    # --- доступ ---------------------------------------------------------
    def _submission(self, submission_id: str) -> Submission:
        submission = self.repository.get(submission_id)
        if submission is None:
            raise _not_found("submission_id")
        return submission

    def _visible_submission(self, submission_id: str, principal: Principal) -> Submission:
        submission = self._submission(submission_id)
        if principal.is_owner(submission.student_id):
            return submission
        if principal.teaches(submission.assignment_id):
            return submission
        raise _not_found("submission_id")

    def _assignment(self, assignment_id: str) -> Assignment:
        assignment = self.assignments.get(assignment_id)
        if assignment is None:
            raise ApiError(
                422,
                "unknown_assignment",
                "assignment_id",
                f"Задание не найдено: {assignment_id}",
            )
        return assignment

    def _context(self, assignment: Assignment) -> AnalysisContext:
        return AnalysisContext(
            assignment=assignment,
            mode=self.settings.mode,
            config_version=self.settings.config_version(),
        )

    # --- сдача ----------------------------------------------------------
    def accept(self, raw: object, principal: Principal) -> tuple[int, dict[str, object]]:
        if principal.is_teacher:
            raise _forbidden("Преподаватель не сдаёт работы")
        payload = raw if isinstance(raw, dict) else None
        if payload is not None:
            raw_student = payload.get("student_id")
            if isinstance(raw_student, str) and raw_student != principal.student_id:
                raise ApiError(
                    409,
                    "student_mismatch",
                    "student_id",
                    "student_id в запросе не совпадает с владельцем токена",
                )
        try:
            acceptance = self.submission_service.accept(raw)
        except SubmissionError as exc:
            if exc.code == "conflict":
                raise ApiError(409, "conflict", exc.field, exc.message) from exc
            raise ApiError(422, exc.code, exc.field, exc.message) from exc
        status = 201 if acceptance.status == "accepted" else 200
        return status, {
            "status": acceptance.status,
            "submission_id": acceptance.submission_id,
            "content_hash": acceptance.content_hash,
        }

    # --- постановка анализа ---------------------------------------------
    def start_analysis(
        self,
        submission_id: str,
        *,
        analyzer_id: str | None,
        idempotency_key: str | None,
        principal: Principal,
        correlation_id: str | None = None,
    ) -> AnalysisLaunch:
        if principal.is_teacher:
            raise _forbidden("Преподаватель не запускает анализ чужой работы")
        submission = self._visible_submission(submission_id, principal)
        if not principal.is_owner(submission.student_id):
            # Владелец уже проверен в `_visible_submission`; сюда попадает
            # только преподаватель, а он отсечён выше.
            raise _not_found("submission_id")
        if analyzer_id is None or not analyzer_id.strip():
            raise ApiError(
                422,
                "analyzer_id_required",
                "analyzer_id",
                "Поле analyzer_id обязательно",
            )
        if analyzer_id not in self.registry.names:
            raise ApiError(
                422,
                "unknown_analyzer",
                "analyzer_id",
                f"Неизвестный анализатор: {analyzer_id}",
            )
        if idempotency_key is None or not idempotency_key.strip():
            raise ApiError(
                422,
                "idempotency_key_required",
                "idempotency_key",
                "Заголовок Idempotency-Key обязателен",
            )
        assignment = self._assignment(submission.assignment_id)
        context = self._context(assignment)
        try:
            outcome = self.manager.submit_idempotent(
                submission,
                context,
                analyzer_id,
                idempotency_key=idempotency_key.strip(),
                correlation_id=correlation_id or str(uuid4()),
            )
        except JobQueueFull as exc:
            raise ApiError(429, "queue_full", "queue", exc.message) from exc
        except IdempotencyConflict as exc:
            raise ApiError(
                409,
                "idempotency_conflict",
                "idempotency_key",
                exc.message,
            ) from exc
        self.manager.wake()
        return AnalysisLaunch(job=outcome.job, replayed=outcome.replayed)

    # --- чтение ---------------------------------------------------------
    def job_view(self, job_id: str, principal: Principal) -> dict[str, object]:
        job = self.manager.store.find(job_id)
        if job is None:
            raise _not_found("job_id")
        self._visible_submission(job.submission_id, principal)
        payload = job.to_dict()
        attempts = getattr(self.manager.store, "attempts", None)
        payload["attempts"] = (
            [attempt.to_dict() for attempt in attempts(job_id)] if callable(attempts) else []
        )
        payload["events"] = list(self._events(job_id))
        payload["review_required"] = self._review_required(job_id)
        return payload

    def _review_required(self, job_id: str) -> bool:
        """Есть ли у незавершённого задания диагностический отчёт."""
        job = self.manager.store.find(job_id)
        if job is None or job.attempt_id is None:
            return False
        if job.status is JobStatus.SUCCEEDED:
            return False
        method = getattr(self.manager.store, "report_for_attempt", None)
        if not callable(method):
            return False
        report = method(job.attempt_id)
        return bool(report is not None and report.review_required)

    def report_view(
        self,
        submission_id: str,
        principal: Principal,
    ) -> dict[str, object]:
        submission = self._visible_submission(submission_id, principal)
        store = self.manager.store
        reports_method = getattr(store, "report_for_submission", None)
        items: list[dict[str, object]] = []
        if callable(reports_method):
            for report, meta in reports_method(submission_id):
                items.append(self._report_item(report, meta))
        else:
            for job in store.snapshot():
                if job.submission_id != submission_id:
                    continue
                report = store.report(job.job_id)
                if report is None:
                    continue
                items.append(
                    self._report_item(
                        report,
                        {
                            "analyzer_id": job.analyzer_id,
                            "attempt_no": job.attempt_no,
                            "status": job.status.value,
                            "config_hash": job.config_hash,
                            "config_version": self.settings.config_version(),
                        },
                    )
                )
        return {
            "submission_id": submission.submission_id,
            "content_hash": self.provenance.get("content_hash"),
            "reports": items,
        }

    def _report_item(
        self,
        report: AnalysisReport,
        meta: dict[str, object] | object,
    ) -> dict[str, object]:
        mapping = dict(meta) if isinstance(meta, dict) else {}
        payload = report_to_dict(report)
        payload.update(
            {
                "attempt_no": mapping.get("attempt_no"),
                "is_canonical": bool(mapping.get("is_canonical", False)),
                "processing_error": (report.provenance or {}).get("processing_error"),
                "job_status": mapping.get("status"),
                "model_version": mapping.get("model_version")
                or self.provenance.get("model_version"),
                "index_version": mapping.get("index_version")
                or self.provenance.get("index_version"),
                "prompt_version": mapping.get("prompt_version")
                or self.provenance.get("prompt_version"),
                "mlflow_run_id": mapping.get("mlflow_run_id")
                or self.provenance.get("mlflow_run_id"),
            }
        )
        return payload

    def stats(self) -> dict[str, object]:
        """Сводка: задания по статусам, время обработки, число повторов."""
        summary = getattr(self.manager.store, "summary", None)
        if callable(summary):
            return dict(summary())
        return {}

    def _events(self, job_id: str) -> tuple[object, ...]:
        events_method = getattr(self.manager.store, "events", None)
        if callable(events_method):
            return tuple(events_method(job_id))
        return ()

    # --- отмена ---------------------------------------------------------
    def cancel(self, job_id: str, principal: Principal) -> dict[str, object]:
        job = self.manager.store.find(job_id)
        if job is None:
            raise _not_found("job_id")
        submission = self._visible_submission(job.submission_id, principal)
        if not principal.is_owner(submission.student_id):
            raise _forbidden("Отменять задание может только владелец работы")
        if job.status in (
            JobStatus.SUCCEEDED,
            JobStatus.FAILED,
            JobStatus.TIMED_OUT,
            JobStatus.CANCELLED,
            JobStatus.INTERRUPTED,
            JobStatus.REJECTED,
        ) and job.retry_after_s is None:
            raise ApiError(
                409,
                "job_not_cancellable",
                "job_id",
                f"Задание уже завершено: {job.status.value}",
                job_id=job_id,
            )
        if not self.manager.cancel(job_id):
            raise ApiError(
                409,
                "job_not_cancellable",
                "job_id",
                "Задание уже завершено",
                job_id=job_id,
            )
        self.manager.wake()
        current = self.manager.store.get(job_id)
        return {"job_id": job_id, "status": current.status.value}


__all__ = ["AnalysisLaunch", "ApiError", "Lab3Service"]
