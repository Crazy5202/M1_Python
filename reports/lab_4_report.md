# Отчёт по лабораторной работе 4

## «Надёжность интеллектуального сервиса и релиз» — этап А, отказы и восстановление

Этап А надстраивает ЛР 3: конвейер заданий получает разделение постоянных и
временных отказов, ограниченные повторы с backoff и jitter, двухфазную запись
результата, восстановление после остановки процесса, структурированные журналы
и сводку. Доменная модель ЛР 1–2 (`Submission`, `Assignment`, `Analyzer`,
`AnalysisReport`) не менялась.

## 1. Что добавлено

```mermaid
flowchart TB
    subgraph API["CLI / HTTP"]
        CORR["correlation_id / X-Correlation-ID"]
        STATS["summary / GET /stats"]
    end
    subgraph MANAGER["JobManager"]
        CHECK["CheckedArtifactAnalyzer: схема/свежесть"]
        EXEC["_execute: вызов анализатора"]
        SAVE["save_report (INSERT)"]
        CONF["confirm_attempt"]
        FAULT["FaultHook: after_compute / after_save"]
        RETRY["RetryPolicy: backoff + jitter"]
    end
    subgraph STORE["SQLite v2"]
        JOBS["jobs: линия анализа"]
        ATT["job_attempts: история попыток"]
        REP["reports: канонический + диагностические"]
        EVT["job_events"]
    end
    subgraph OBS["observability"]
        LOG["JSON-журнал по allowlist"]
        SUM["summary(): статусы, время, повторы"]
    end
    API --> MANAGER
    CHECK --> EXEC
    EXEC --> FAULT
    FAULT --> SAVE --> CONF
    SAVE --> REP
    CONF --> JOBS
    RETRY --> ATT
    MANAGER --> EVT
    MANAGER --> LOG
    STORE --> SUM
```

## 2. Модель задания и попыток

`job_id` — устойчивая единица работы по линии анализа
`(submission_id, analyzer_id, config_hash)`. Попытка — отдельная неизменяемая
запись `JobAttempt`:

| Поле | Смысл |
|---|---|
| `attempt_id`, `attempt_no` | идентичность попытки, нумерация с 1 |
| `status` | `queued / running / succeeded / failed / timed_out / cancelled / interrupted` |
| `not_before`, `retry_after_s` | backoff, переживающий рестарт |
| `started_at`, `finished_at`, `duration_ms` | время обработки |
| `error_code`, `error_message` | причина отказа |

`AnalysisJob` хранит идентичность линии, `correlation_id`, `sequence`,
`batch_id`/`batch_size` и проекцию последней попытки для чтения. Терминальность
разделена: `attempt_is_terminal(status)` против `job_is_terminal(job)`.
Запланированный повтор возвращает задание в `queued`, не переписывая историю.

## 3. Классификация ошибок и политика повторов

| Класс | Коды | Повтор |
|---|---|---|
| transient | `model_unavailable`, `model_timeout` | по умолчанию, до `max_attempts` |
| transient по флагу | `job_timeout`, `internal_error`, `interrupted` | `retry_job_timeout`, `retry_internal_error` и `retry_interrupted` — флаги CLI (`analyze` и `recover`) |
| permanent | `invalid_json`, `schema_error`, `invalid_model_response`, `invalid_evidence`, `input_too_long`, `invalid_source`, `feature_schema_mismatch`, `stale_artifact`, `analysis_error`, `queue_full`, `cancelled` | не повторяются |

`retry.py` содержит `classify_error` и `RetryPolicy`:

- `max_attempts` (по умолчанию 3);
- `base_delay_s`, `backoff_factor`, `max_delay_s`, `jitter_ratio`;
- внедряемые `rng` и `clock` — тесты получают детерминированные задержки и не
  спят по-настоящему;
- `delay_for(attempt_no)` — экспоненциальный backoff с потолком и равномерным
  jitter; `not_before()` возвращает момент и задержку.

Неизвестный код трактуется как постоянный: повторять незнакомый сбой опаснее,
чем остановиться и показать его человеку.

## 4. Идемпотентная запись и канонический отчёт

Выполнение попытки двухфазное:

1. `claim_attempt` → `running`;
2. вызов анализатора, замер `duration_ms`;
3. `save_report(..., canonical=True)` — только `INSERT`;
4. `confirm_attempt` → `succeeded`;
5. при ошибке — `finish_attempt(...)` и диагностический отчёт
   (`canonical=False`).

Схема v2 закрепляет инварианты:

- `UNIQUE(submission_id, analyzer_id, config_hash)` — одна линия, один job;
- `UNIQUE(job_id, attempt_no)` — история попыток неизменна;
- частичный уникальный индекс `reports_one_canonical` — ровно один
  канонический отчёт на линию;
- триггеры `attempts_succeeded_requires_report` и
  `jobs_succeeded_requires_report` — нет успеха без отчёта;
- `reports_no_update` — содержимое отчёта не перезаписывается.

Повторная постановка по линии с уже сохранённым каноническим отчётом
идемпотентна: `replayed=true`, новых попыток и отчётов нет. Повторная
постановка по линии без успеха создаёт новую попытку того же `job_id`.
Если `save_report` вызывают для попытки, чья линия уже имеет канонический
отчёт другой попытки, результат сохраняется как диагностический
(`is_canonical = 0`); частичный уникальный индекс `reports_one_canonical`
отклоняет второй канонический отчёт только при прямом `INSERT` в обход
этой логики.

## 5. Остановка и восстановление

`FaultHook` менеджера моделирует обе точки отказа:

| Точка | Что происходит | Восстановление |
|---|---|---|
| `after_compute` | вычисление завершено, отчёт не сохранён | `interrupted`; повтор при `--retry-interrupted` (или `retry_interrupted` в политике) |
| `after_save` | отчёт сохранён, статус не подтверждён | `confirm_attempt` без повторного запуска анализатора |

`recover()`:

1. `running` + сохранённый отчёт → `confirmed`;
2. `running` без отчёта и без отмены → `interrupted`, при разрешённой
   политике — `retried`;
3. активная попытка с запросом отмены → `cancelled`;
4. `queued` подхватывает раннер.

Повторное восстановление не создаёт дублей: канонический отчёт один, попытки
не перезаписываются.

Восстановление запускается автоматически в `lifespan` HTTP-приложения
(`serve`) и вручную из CLI командой `school-lab recover --db …`. Команда
принимает те же retry-флаги, что и `analyze`, включая `--retry-interrupted`,
и печатает `RecoveryReport` (`confirmed`/`interrupted`/`cancelled`/`retried`).

## 6. Журналы и сводка

JSON-журнал `school_lab.jobs` пишет только allowlist-поля: `correlation_id`,
`job_id`, `attempt_id`, `attempt_no`, `status`, `duration_ms`, `error_code`,
`analyzer_version`, `event`. Полный текст и код сдачи, токены, секреты и
произвольные payload в журнал не попадают.

Сводка `summary()`:

- `total_jobs`, `total_attempts`, `retries`;
- `by_status` — число заданий по статусам;
- `total_duration_ms`, `avg_duration_ms` — время обработки;
- `failed_by_code` — причины отказов.

Доступ: `school-lab summary --db`, блок `summary` у `analyze --show-jobs`,
`GET /stats` для преподавателя. Отдельная платформа мониторинга не нужна.

## 7. AI/MLOps-сбои

| Сбой | Поведение | Код |
|---|---|---|
| модель недоступна | повторы по политике, затем ручной разбор | `model_unavailable` |
| слишком длинный вход | отказ без повторов | `input_too_long` |
| невалидный JSON ответа | отказ без повторов | `invalid_model_response` |
| неверная ссылка evidence | отказ без повторов | `invalid_evidence` |
| несовместимая схема признаков | `CheckedArtifactAnalyzer` проверяет манифест перед запуском и отклоняет | `feature_schema_mismatch` |
| устаревший ML-артефакт | `CheckedArtifactAnalyzer` проверяет манифест перед запуском и отклоняет | `stale_artifact` |

Предел входа (`input_too_long`) включён во встроенную регистрацию:
`build_registry` передаёт `Settings.input_max_chars` в `RequirementsAnalyzer`
и `StubFeedbackAnalyzer` (`SCHOOL_LAB_INPUT_MAX_CHARS`). Проверка артефактов
встроена в конвейер: `build_registry(settings=..., artifacts=...)` оборачивает
анализатор в `CheckedArtifactAnalyzer`, который перед вызовом сверяет схему
признаков (`feature_schema_version`) и возраст (`artifact_max_age_days`) по
манифесту; обе ошибки постоянные и не повторяются.

Политика этапа А — без fallback на baseline: окончательный сбой оставляет job
`failed`, а диагностический отчёт (`processing_error`, `review_required=true`,
реальный `analyzer_id`) и `GET /jobs/{id}` показывают причину для ручного
разбора. Fallback не выдаётся за результат исходной модели, потому что его
просто нет.

## 8. Prompt injection

- Рубрика передаётся модели отдельным доверенным полем `requirements`;
  недоверенный текст сдачи — в `untrusted`, они не смешиваются.
- `parse_feedback(raw, rubric=...)` отклоняет критерий, которого нет в
  доверенной рубрике, повтор критерия и `satisfied` без evidence.
- `score` всегда `None`: модель не может выставить балл или изменить права.
- При недостатке оснований статус критерия — `insufficient_evidence`,
  `review_required=true`. Пустой `criteria` (рубрика не проверена ни по одному
  пункту) тоже даёт `review_required=true`, а не «всё в порядке».
- Анализатор не получает инструментов исполнения кода сдачи и доступа к
  секретам; в журналах и ответах только allowlist полей.

## 9. Соответствие приёмке

| Требование | Где закрыто | Тесты |
|---|---|---|
| permanent не повторяются, transient — конечно | `retry.py`, `JobManager._fail` | `test_lab4_retry.py`, `test_lab4_attempts.py` |
| crash и повтор не создают дубль канонического отчёта | двухфазная запись, `reports_one_canonical`, `recover()` | `test_lab4_recovery.py`, `test_lab4_canonical.py` |
| по журналу видно проблемный job и причину | `observability.py`, `correlation_id` | `test_lab4_logging.py` |
| недоступность модели → явный ручной разбор | диагностический отчёт, `review_required` | `test_lab4_ai_failures.py` |
| недоверенный текст не меняет рубрику и права | `parse_feedback`, `PreparedInput` | `test_lab4_ai_failures.py` |
| ML: схема признаков и устаревший артефакт | `artifacts.py`, `CheckedArtifactAnalyzer` в `application.py` | `test_lab4_ml.py`, `test_lab4_pipeline_checks.py` |
| схема v1 отвергается понятной ошибкой | `SchemaVersionError`, `init-db --reset` | `test_lab4_schema.py` |
| незавершённая попытка обнаруживается после перезапуска | `recover()` при старте API и `school-lab recover` | `test_lab4_recovery.py`, `test_lab4_cli_recover.py` |

## 10. Изменения по файлам

| Файл | Работа |
|---|---|
| `jobs.py` | `JobAttempt`, проекция job, новые коды, разделение терминальности |
| `retry.py` | новый модуль: классификация, политика, backoff/jitter |
| `job_store.py` | порт попыток, `save_report`/`confirm_attempt`, канонический отчёт, сводка |
| `sqlite_store.py` | схема v2, триггеры, частичный уникальный индекс, `recover()` |
| `job_manager.py` | двухфазное выполнение, повторы, `FaultHook`, журналы |
| `ai.py` | `InputTooLong`, `InvalidEvidence`, критерии и защита от injection, `max_chars` у `RequirementsAnalyzer` |
| `artifacts.py` | новый модуль: проверка схемы признаков и свежести, `check_from_settings` |
| `application.py` | `CheckedArtifactAnalyzer`, передача `Settings`/манифестов в `build_registry` |
| `observability.py` | новый модуль: JSON-журнал по allowlist |
| `config.py`, `executor.py` | лимит входа и retry-параметры, их `config_hash` |
| `lab3_service.py`, `lab3_api.py` | `correlation_id`, `attempts`, `is_canonical`, `GET /stats` |
| `cli.py` | флаги retry (`--retry-interrupted`), `summary`, `recover`, `init-db --reset` |

## 11. Проверки

```bash
uv run pytest
uv run ruff check src tests
uv run mypy
```

`pytest` — 460 passed (ML-тесты ЛР 2 выполняются: `scikit-learn` установлен).
`ruff` и `mypy --strict` проходят без замечаний.
