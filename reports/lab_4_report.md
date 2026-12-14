# Отчёт по лабораторной работе 4

## «Надёжность интеллектуального сервиса и релиз» — этапы А и Б

Этап А надстраивает ЛР 3: конвейер заданий получает разделение постоянных и
временных отказов, ограниченные повторы с backoff и jitter, двухфазную запись
результата, восстановление после остановки процесса, структурированные журналы
и сводку. Доменная модель ЛР 1–2 (`Submission`, `Assignment`, `Analyzer`,
`AnalysisReport`) не менялась.

Этап Б добавляет человеческое решение по отчёту (`TeacherDecision`), защищённый
маршрут его acceptance, демонстрационный сценарий и релиз: Compose с API,
SQLite-томом и локальным MLflow, фиксацию артефактов/seed/зависимостей,
offline-stub по умолчанию и сравнение с результатом ЛР 2 с явным флагом
возможной регрессии. Траектория — **AI и MLOps**, базовый уровень.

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
    subgraph STORE["SQLite v3"]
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
  jitter; `not_before()` возвращает момент и задержку;
- `exhausts_retries(code, attempt_no)` — бюджет повторяемого кода исчерпан;
  только это состояние даёт итоговый код `retry_exhausted` (см. §7).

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

Схема v3 закрепляет инварианты:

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
| `after_compute` | вычисление завершено, отчёт не сохранён | `interrupted`; повтор при `--retry-interrupted` (или `retry_interrupted` в политике); если бюджет уже исчерпан — `retry_exhausted` |
| `after_save` | отчёт сохранён, статус не подтверждён | `confirm_attempt` без повторного запуска анализатора |

`recover()`:

1. `running` + сохранённый отчёт → `confirmed`;
2. `running` без отчёта и без отмены → `interrupted`, при разрешённой
   политике — `retried`; если `retry_interrupted` включён, но
   `max_attempts` уже достигнут, попытка закрывается кодом `retry_exhausted`;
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
| модель недоступна | повторы по политике, затем `retry_exhausted` и ручной разбор | `model_unavailable` → `retry_exhausted` |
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
просто нет. Если сбой был повторяемым и попытки закончились, итоговый код
задания — `retry_exhausted`, фактическая причина остаётся в
`job_attempts[-1].error_code`, в записи журнала `attempt_failed`, в событии
попытки и в `provenance.processing_error` диагностического отчёта
(`provenance.retry_exhausted = true`). Так «модель недоступна, повторы
исчерпаны» не выглядит как постоянная ошибка. Событие `retry_exhausted`
пишется в журнал отдельной строкой. Постоянные ошибки бюджет не исчерпывают:
они не повторяются и сохраняют собственный код.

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
| permanent не повторяются, transient — конечно | `retry.py`, `JobManager._fail`, `exhausts_retries` | `test_lab4_retry.py`, `test_lab4_attempts.py` |
| crash и повтор не создают дубль канонического отчёта | двухфазная запись, `reports_one_canonical`, `recover()` | `test_lab4_recovery.py`, `test_lab4_canonical.py` |
| по журналу видно проблемный job и причину | `observability.py`, `correlation_id` | `test_lab4_logging.py` |
| недоступность модели → явный ручной разбор | диагностический отчёт, `review_required` | `test_lab4_ai_failures.py` |
| недоверенный текст не меняет рубрику и права | `parse_feedback`, `PreparedInput` | `test_lab4_ai_failures.py` |
| ML: схема признаков и устаревший артефакт | `artifacts.py`, `CheckedArtifactAnalyzer` в `application.py` | `test_lab4_ml.py`, `test_lab4_pipeline_checks.py` |
| схема v1/v2 отвергается понятной ошибкой | `SchemaVersionError`, `init-db --reset` | `test_lab4_schema.py` |
| незавершённая попытка обнаруживается после перезапуска | `recover()` при старте API и `school-lab recover` | `test_lab4_recovery.py`, `test_lab4_cli_recover.py` |

## 10. Изменения по файлам

| Файл | Работа |
|---|---|
| `jobs.py` | `JobAttempt`, проекция job, новые коды, разделение терминальности |
| `retry.py` | классификация, политика, backoff/jitter, `exhausts_retries` → `retry_exhausted` |
| `job_store.py` | порт попыток, `save_report`/`confirm_attempt`, канонический отчёт, сводка, `recover()` |
| `sqlite_store.py` | схема v3, триггеры, частичный уникальный индекс, `recover()` |
| `job_manager.py` | двухфазное выполнение, повторы, `retry_exhausted`, `FaultHook`, журналы |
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

`pytest` — 509 passed (ML-тесты ЛР 2 выполняются: `scikit-learn` установлен).
`ruff` и `mypy --strict` проходят без замечаний.

## 12. Этап Б: решение преподавателя

### 12.1 Модель

`TeacherDecision` (`decisions.py`) — отдельная от `AnalysisReport` сущность,
создаётся только человеком.

| Поле | Смысл |
|---|---|
| `decision_id` | идентификатор решения |
| `report_id` | отчёт, к которому относится решение |
| `teacher_id` | кто решил (из аутентифицированного principal) |
| `outcome` | `no_issue` / `needs_clarification` / `policy_violation` |
| `rationale` | внутреннее обоснование; обязательно для `policy_violation` |
| `student_feedback` | публичная часть для студента |
| `created_at` | tz-aware ISO |

Правила и инварианты:

- анализатор не получает доступа к решению и не присваивает `outcome`;
  `score` никогда не подставляет `rationale`;
- `policy_violation` с пустым `rationale` отклоняется доменом
  (`InvalidDecision`), HTTP (`422 invalid_decision`) и `CHECK` в SQLite;
- решения append-only: `teacher_decisions_no_update` /
  `teacher_decisions_no_delete`, два решения по одному отчёту — история;
- схема БД `v3`; старая БД отвергается `SchemaVersionError`.

### 12.2 Доступ

| Маршрут | Кто | Результат |
|---|---|---|
| `POST /reports/{id}/decisions` | teacher своего задания | `201`, решение |
| `GET /reports/{id}/decisions` | teacher своего задания | `200`, история |
| `GET /submissions/{id}/reports` | владелец, teacher | `decision`: полное или публичное |

Студент в `GET /submissions/{id}/reports` получает `outcome` и
`student_feedback` последнего решения; `rationale` и `teacher_id` ему не
отдаются. Чужая сдача и чужое задание неотличимы от отсутствующих (`404`),
студент на запись решения получает `403`.

### 12.3 Демонстрационный сценарий

`scripts/demo_lab4b.py` выполняет полный сценарий на временной БД:

1. студент отправляет работу и AI-декларацию (`sub-016`, `assignment-03`);
2. анализ выполняется stub-анализатором `stub-feedback`;
3. преподаватель читает отчёт и основания;
4. пустой `rationale` при `policy_violation` отклоняется (`422`);
5. сохраняется `policy_violation` с обоснованием;
6. второе решение `needs_clarification` сохраняется как история;
7. студент получает свой отчёт и публичную обратную связь;
8. чужой студент и чужой преподаватель получают `404`;
9. канонический отчёт остаётся один.

Трейс: `reports/lab4/demo_trace.json`.

### 12.4 Релиз

- `Dockerfile` — `python:3.12-slim`,
  `uv sync --frozen --extra ml --extra api --no-dev`, запуск от
  непривилегированного пользователя, без секретов в слоях.
- `compose.yaml` — `api` (том `sqlite-data`, healthcheck `/health`),
  `mlflow` (SQLite backend-store, том `mlflow-data`) и one-shot `release`;
  процессы изолированы, SQLite — единственный writer.
- Провайдер модели: `stub` по умолчанию (без сети). `HttpModelAdapter`
  включается `SCHOOL_LAB_MODEL_PROVIDER=http`; ключ берётся из переменной,
  *имя* которой задаёт `SCHOOL_LAB_MODEL_API_KEY_ENV`, и не попадает в логи,
  ответы и `Settings.provenance()`.
- `scripts/build_lab4_release.py` → `reports/lab4/release.json`: версия
  пакета, sha256 `uv.lock` и `pyproject.toml`, хеши корпуса/пар/split, seed
  `42`, версии схемы, промпта и обработки, манифесты артефактов, режим
  релиза.
- `scripts/compare_lab2_regression.py` → `reports/lab4/regression.json`:
  пересчёт token/TF-IDF/ML на сплите ЛР 2 с теми же порогами; падение
  `f1_defined` больше `0.02` помечается `regressed`. Без `scikit-learn`
  ML-часть — `unavailable`, а не падение.
- `scripts/measure_lab4.py` → `reports/lab4/benchmark.json`: восстановление,
  реальный backoff и стоимость двухфазной записи (§12.6).

### 12.5 Соответствие приёмке этапа Б

| Требование | Где закрыто | Тесты |
|---|---|---|
| `TeacherDecision` отдельно от отчёта | `decisions.py`, схема v3 | `test_lab4b_decisions.py` |
| анализатор не создаёт решения | нет доступа к хранилищу решений | `test_lab4b_api.py`, `test_lab4b_store.py` |
| `policy_violation` требует rationale | домен, HTTP, `CHECK` | `test_lab4b_decisions.py`, `test_lab4b_store.py`, `test_lab4b_api.py` |
| два решения — история, не перезапись | append-only таблица и триггеры | `test_lab4b_store.py`, `test_lab4b_api.py` |
| чужой не читает отчёт и не решает | `_visible_report`, 404/403 | `test_lab4b_api.py` |
| разрешённая обратная связь | `public_view` | `test_lab4b_api.py` |
| Core-решение из CLI | `decide`, `decisions` | `test_lab4b_cli.py` |
| релиз без сети, провайдер конфигурацией | `stub` по умолчанию, `HttpModelAdapter` | `test_lab4b_release.py` |
| фиксация артефактов/seed/зависимостей | `release.json` | `scripts/build_lab4_release.py` |
| возможная регрессия против ЛР 2 | `regression.json`, флаг `regressed` | `scripts/compare_lab2_regression.py` |

### 12.6 Измерения

```bash
uv run python scripts/measure_lab4.py
uv run python scripts/demo_lab4b.py
uv run python scripts/build_lab4_release.py
uv run python scripts/compare_lab2_regression.py
```

`measure_lab4.py` (seed 42, БД во временном каталоге) даёт три замера; полный
результат — `reports/lab4/benchmark.json`.

**Восстановление (`recover()` после «падения» процесса).** Медиана по 5
прогонам, стоимость на одно незавершённое задание почти не зависит от размера:

| Попыток `running` | Отчёт сохранён → `confirmed` | Отчёта нет → `interrupted` |
|---|---|---|
| 25 | 3.5 мс (140 мкс/задание) | 3.0 мс (121 мкс) |
| 100 | 13.9 мс (139 мкс) | 12.2 мс (122 мкс) |
| 200 | 28.2 мс (141 мкс) | 24.3 мс (122 мкс) |

Рост линейный (≈0.14 мс на задание), анализатор повторно не вызывается ни в
одном прогоне — это проверяют `assert` внутри скрипта и тесты
`test_lab4_recovery.py`.

**Backoff и jitter.** Политика `max_attempts=6`, `base=0.05 с`, `factor=2`,
потолок `0.4 с`, без jitter. Запланированные задержки
`[0.05, 0.1, 0.2, 0.4, 0.4]` (сумма 1.15 с) и фактическое время прогона
**1.167 с**: delayed retry действительно ждёт `not_before`, потолок задержки
работает, лишних попыток нет (`attempts = calls = 6`, `retries = 5`,
статус `succeeded`).

**Двухфазная запись (200 повторов).** `save_report` INSERT — 0.062 мс
(p95 0.084 мс); повторная запись того же отчёта — 0.033 мс (p95 0.045 мс),
то есть идемпотентный путь вдвое дешевле и не создаёт нового отчёта;
`confirm_attempt` — 0.079 мс (p95 0.108 мс). Все 200 линий получили ровно
один канонический отчёт.

`compare_lab2_regression.py` на текущем окружении (с `scikit-learn`) даёт
`delta_f1 = 0.0` для token, TF-IDF и ML: тот же сплит, те же пороги, тот же
seed, поэтому регрессии нет (`regressed: false`). Если `scikit-learn` нет,
ML-часть фиксируется как `unavailable`, а token и TF-IDF считаются всегда —
это факт, а не маскировка: `reports/lab4/regression.json` содержит статус
модели.

### 12.7 Известные ограничения этапа Б

- Масштаб учебный: один узел API, один писатель SQLite; горизонтального
  масштабирования и внешней очереди нет.
- Модель доступа упрощена: статические токены и роли `student`/`teacher`, без
  администратора, аудита, JWT и ротации.
- Безопасного исполнения кода сдачи нет: анализатор не запускает присланный
  код и не имеет инструментов выполнения.
- Границы выводов анализатора: `score` может быть `None`, критерии —
  `insufficient_evidence`, итоговое `outcome` вводит человек; ML-качество
  измерено на малом синтетическом корпусе.
- `rationale` — внутреннее обоснование; публикуется только
  `student_feedback`, поэтому полнота обратной связи зависит от преподавателя.
- MLflow и `scikit-learn` — optional-зависимости (`uv sync --extra ml`); без них
  соответствующие шаги помечаются `unavailable`.
