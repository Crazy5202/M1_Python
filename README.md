# Куценко М.Д. М8О-102СВ-26 Python

## Содержание

- [Куценко М.Д. М8О-102СВ-26 Python](#куценко-мд-м8о-102св-26-python)
  - [Содержание](#содержание)
  - [Требования](#требования)
  - [Окружение](#окружение)
  - [Архитектура](#архитектура)
  - [Доменная модель и приём сдач](#доменная-модель-и-приём-сдач)
  - [Анализаторы](#анализаторы)
    - [AI/MLOps-проверки](#aimlops-проверки)
  - [Сравнение работ](#сравнение-работ)
  - [Задания и исполнение](#задания-и-исполнение)
  - [Отказы, повторы и восстановление](#отказы-повторы-и-восстановление)
    - [Классификация ошибок](#классификация-ошибок)
    - [Backoff, jitter и управляемая генерация](#backoff-jitter-и-управляемая-генерация)
    - [Двухфазная запись результата](#двухфазная-запись-результата)
    - [Канонический отчёт](#канонический-отчёт)
    - [Восстановление после остановки](#восстановление-после-остановки)
    - [Журналы и сводка](#журналы-и-сводка)
  - [Хранение](#хранение)
  - [HTTP API](#http-api)
  - [Решение преподавателя](#решение-преподавателя)
  - [Релиз](#релиз)
    - [Провайдер модели](#провайдер-модели)
  - [CLI](#cli)
    - [Флаги `analyze`](#флаги-analyze)
  - [Конфигурация](#конфигурация)
  - [Структура репозитория](#структура-репозитория)
  - [Данные и артефакты](#данные-и-артефакты)
  - [Тесты и проверки](#тесты-и-проверки)
  - [Замеры](#замеры)
  - [Правила и ограничения](#правила-и-ограничения)

## Требования

- [uv](https://docs.astral.sh/uv/) или другой схожий пакетный менеджер
- Python 3.12 или новее

## Окружение

```bash
uv venv
source .venv/bin/activate
uv sync
```

`uv sync` создаёт `.venv`, устанавливает пакет `school-lab` из `src/` и
dev-группу: `pytest`, `pytest-asyncio`, `mypy`, `ruff`, `fastapi`, `uvicorn`,
`httpx2`.

ML и MLflow — опциональная группа; без неё сравнение работ работает в режиме
`--without-ml`:

```bash
uv sync --extra ml
```

`fastapi` и `uvicorn` также вынесены в extra-группу `api`, чтобы релизный
образ ставил их без dev-зависимостей (`--extra api --no-dev`):

## Архитектура

```mermaid
flowchart TB
    CLI["CLI: school-lab"] --> SVC["Доменные сервисы"]
    API["FastAPI /lab3_api"] --> AUTH["Bearer-токены"]
    API --> L3["Lab3Service"]
    SVC --> REPO["SubmissionRepository"]
    L3 --> REPO
    L3 --> MANAGER["JobManager"]
    SVC --> MANAGER
    MANAGER --> PORT{{"JobStore"}}
    PORT --> MEM["InMemoryJobStore"]
    PORT --> SQL["SqliteJobStore"]
    SQL --> DB[("SQLite WAL")]
    MANAGER --> EXEC["Executor: thread / process"]
    EXEC --> REG["AnalyzerRegistry"]
    REG --> ANALYZERS["length, template, declaration, ..."]
```

Слои:

| Слой | Модули | Ответственность |
|---|---|---|
| Домен | `models.py`, `parser.py`, `hashing.py`, `service.py` | сдача, разбор, хеши, accepted/duplicate/conflict |
| Анализ | `analysis.py`, `analyzers.py`, `registry.py`, `analysis_service.py` | контракт отчёта, проверка, выбор анализатора |
| Сравнение | `corpus.py`, `features.py`, `similarity.py`, `tfidf.py`, `retrieval.py`, `evaluation.py` | признаки, метрики, кандидаты, feedback |
| Исполнение | `jobs.py`, `job_store.py`, `job_manager.py`, `executor.py`, `worker.py` | очередь, лимиты, тайм-ауты, отмена, пулы |
| Хранение | `sqlite_store.py`, `job_io.py`, `report_io.py` | схема, транзакции, восстановление |
| Интерфейсы | `cli.py`, `lab2_cli.py`, `lab3_api.py`, `lab3_auth.py`, `lab3_service.py` | CLI-команды, маршруты, доступ |

Ключевая идея — порт `JobStore`: менеджер заданий не знает, где лежит
состояние. В памяти работает `InMemoryJobStore` (поведение CLI), в API —
`SqliteJobStore`. Жизненный цикл задания, лимиты и коды ошибок описаны один
раз, поэтому CLI и HTTP ведут себя одинаково.

## Доменная модель и приём сдач

`Submission` (`models.py`) — одна версия работы: `schema_version`,
`submission_id`, `student_id`, `assignment_id`, `submitted_at`, `text`, `code`,
`template_id`, `ai_declaration`. `Assignment` содержит разрешённый шаблон и
требования. `Acceptance` возвращает `accepted` или `duplicate` вместе с
`content_hash`.

Приём (`SubmissionService`):

| Ситуация | Результат |
|---|---|
| Новый `submission_id` | `accepted`, запись сохранена |
| Тот же `submission_id` и тот же хеш | `duplicate`, новая запись не создаётся |
| Тот же `submission_id`, другое содержимое | `conflict` |
| Некорректный JSON, схема, версия, часовой пояс | структурированная ошибка `code/field/message` |

Хеш считается по каноническому JSON (`hashing.py`), поэтому версия сдачи
неизменяема: её нельзя переписать под другим идентификатором.

`SubmissionRepository` — порт с двумя реализациями: `InMemorySubmissionRepository`
и `SqliteSubmissionRepository`.

Источники (`sources.py`) предоставляют одинаковый контракт
`open() -> context manager[iterator[SourceRecord]]`:

- `InMemorySource` — выдаёт глубокие копии и не изменяет исходную коллекцию;
- `JSONLSource` — сохраняет физический номер строки, закрывает файл при полном
  чтении, раннем выходе и исключении потребителя, пропускает пустые строки.

`importer.py` импортирует с частичным успехом: ошибка одной строки не
останавливает остальные, импорт атомарен на уровне одной сдачи. `manifest.py`
фиксирует `submission_id`, хеш и версию обработки для воспроизводимости.

## Анализаторы

Контракт:

```python
class Analyzer(Protocol):
    @property
    def analyzer_id(self) -> str: ...
    @property
    def analyzer_version(self) -> str: ...
    def analyze(self, submission: Submission, context: AnalysisContext) -> AnalysisReport: ...
```

`AnalysisContext` передаёт `Assignment`, режим (`ml`/`llm`) и версию
конфигурации. `AnalysisReport` содержит `report_id`, `submission_id`,
`submission_hash`, `analyzer_id`, `analyzer_version`, `config_hash`,
`findings`, `created_at`, `review_required`. Каждое `Finding` имеет `kind`,
`score`, `evidence` и объяснение; `score=None` означает отсутствие
обоснованной численной оценки.

`validate_report` проверяет связь отчёта с исходной версией сдачи и
конфигурацией, допустимость `score`, тип `review_required`, формат времени и
диапазоны `evidence`. Номера строк относятся к оригинальному `text` или `code`,
а не к нормализованному представлению.

Встроенные анализаторы:

| Идентификатор | Что делает | Ограничение |
|---|---|---|
| `length` | считает непустые строки `text` и `code` | длина не оценивает качество |
| `template` | ищет точные блочные совпадения с `allowed_template` | совпадение разрешено и не доказывает плагиат |
| `declaration` | описывает принятую AI-декларацию | требует ручной проверки без подтверждения |
| `requirements` | ищет объявление `solve` | подстрока не доказывает корректность |
| `stub-feedback` | локальная заглушка модели с тем же контрактом | реальные вызовы LLM не выполняются |

Новый анализатор подключается регистрацией фабрики в `AnalyzerRegistry`, без
изменения `AnalysisService`. `LimitedModelAdapter` ограничивает конкурентные
обращения к модели и фиксирует `batch_size`: `TimeoutError` → `model_timeout`,
недоступность → `model_unavailable`, невалидный ответ →
`invalid_model_response`. Stub и реальный адаптер используют один и тот же
`ModelAdapter.generate`, поэтому замена stub не меняет управление заданием.

### AI/MLOps-проверки

- **Слишком длинный вход.** `InputPreparer` принимает `max_chars`; превышение
  поднимает `InputTooLong` → `input_too_long` (permanent, без повторов).
  `Settings.input_max_chars` (`SCHOOL_LAB_INPUT_MAX_CHARS`) подставляется
  встроенной регистрацией: `build_registry` передаёт его в `RequirementsAnalyzer`
  и `StubFeedbackAnalyzer`, поэтому лимит действует без ручной передачи
  `max_chars`.
- **Невалидный JSON.** `parse_feedback` проверяет структуру ответа и
  отклоняет неизвестные поля; `SubmissionError` оборачивается в
  `InvalidModelResponse` → `invalid_model_response`.
- **Неверная ссылка evidence.** После разбора ответа `_with_checked_evidence`
  сверяет диапазоны строк с исходным `text`/`code` (`InvalidEvidence` →
  `invalid_evidence`); `satisfied` без evidence запрещён.
- **Рубрика и prompt injection.** `PreparedInput.as_payload` передаёт
  доверенную рубрику (`requirements`) и недоверенный текст (`untrusted`)
  раздельно. `parse_feedback(raw, rubric=...)` отклоняет критерий, которого
  нет в доверенной рубрике. Модель не может добавить критерий, изменить права
  или выставить балл: `score` всегда `None`.
- **Недостаток оснований.** Статусы критериев —
  `satisfied / not_satisfied / insufficient_evidence`; при недостатке
  оснований остаётся `insufficient_evidence` и `review_required=True`. Пустой
  список критериев в ответе модели тоже поднимает `review_required=True`:
  рубрика не проверена ни по одному пункту.
- **Нет инструментов и секретов.** Анализатор не получает доступа к
  исполнению кода сдачи или секретам: во входе модели только подготовленный
  документ, в журналах и ответах — только allowlist полей.
- **Fallback.** По решению этапа А fallback на локальный baseline не
  включается: окончательный сбой оставляет job `failed`, а диагностический
  отчёт (`processing_error`, `review_required=true`, реальный `analyzer_id`
  попытки) делает ручной разбор видимым машинно.
- **ML-артефакты.** `artifacts.py` проверяет несовместимую схему признаков
  (`feature_schema_mismatch`) и устаревший артефакт (`stale_artifact`) — обе
  ошибки постоянные. Проверка встроена в конвейер: `build_registry(settings=…,
  artifacts={analyzer_id: ArtifactManifest})` оборачивает анализатор в
  `CheckedArtifactAnalyzer`, который перед вызовом сверяет
  `feature_schema_version` и `artifact_max_age_days` из `Settings`. Без
  переданного манифеста проверка не выполняется; низкоуровневый
  `check_artifact` остаётся для точечных вызовов с явными аргументами.

## Сравнение работ

Сравнение работает по отдельному корпусу с разметкой и не меняет корпус сдач,
схему `Submission`, manifest и хеши:

| Файл | Назначение |
|---|---|
| `data/lab2/assignments.json` | задания с разрешённым шаблоном |
| `data/lab2/corpus.jsonl` | 41 сдача с `family_id`, `parent_id`, `transformation` |
| `data/lab2/pairs.jsonl` | пары с метками и частью split |
| `data/lab2/split.json` | разбиение по семействам, сид и карта сдач |

Корпус детерминированно собирается скриптом:

```bash
uv run python scripts/build_lab2_corpus.py
```

Методы и правила:

- признаки — 3-граммы токенов `tokenize`: пробелы и комментарии не влияют;
- окна, пересекающиеся со строками разрешённого шаблона, исключаются целиком;
- Jaccard возвращает `None` при пустом объединении, `0` при одном пустом
  множестве, некорректный Python даёт `invalid_source`;
- TF-IDF (`TinyTfidf` на стандартной библиотеке) обучается только на train
  сплите: словарь и IDF не видят validation и test;
- `retrieval.py` отбирает кандидатов по eligibility и top-k;
- `evaluation.py` делит по `family_id` (варианты одного семейства не попадают в
  разные части), подбирает порог на validation и считает метрики на test;
- `abstention` (`score=None`) не считается отрицательным ответом и
  показывается полями `abstention_rate`, `positive_abstentions`,
  `recall_all_positives`;
- `feedback` сначала измеримо отбирает кандидатов, затем проверяет ответ модели:
  критерии рубрики, статусы и точные цитаты строк;
- ML-классификатор (`lab2_ml.py`) использует только производные от кода
  признаки пары (`token_jaccard`, `tfidf_cosine`, `length_ratio`,
  `token_overlap`, наличие шаблона, флаги отсутствия данных) и обучается только
  на парах train; `derivation_relation`, `family_id` и `template_only` в
  признаки не входят;
- ошибки диагностируются с evidence: общие 3-граммы с диапазонами строк,
  диапазоны шаблона и число token-признаков;
- ablation `include_template` показывает, что общий разрешённый шаблон завышает
  сходство.

## Задания и исполнение

`AnalysisJob` (`jobs.py`) — устойчивая единица работы по линии анализа
`(submission_id, analyzer_id, config_hash)`. Сам job хранит идентичность,
`correlation_id`, `sequence`, `batch_id`/`batch_size` и проекцию последней
попытки (`status`, `attempt_no`, `attempt_id`, `duration_ms`,
`retry_after_s`, `error_code`). Попытки — отдельные неизменяемые записи
`JobAttempt` со своим статусом, `not_before`, `retry_after_s`,
`duration_ms` и кодом ошибки.

`config_hash` — это `AnalysisContext.config_hash()`; хеш параметров исполнения
хранится отдельно (`ExecutionConfig.config_hash()`).

Статусы:

```text
queued ──claim──> running ──> succeeded
   │                  ├────> failed
   │                  ├────> timed_out
   │                  ├────> cancelled
   │                  └────> interrupted     (после перезапуска процесса)
   ├──cancel──> cancelled
   └──overflow──> rejected                   (запись отказа, задание не создано)
```

Переходы проверяются `ensure_transition`, поэтому повторное завершение или
возврат в `running` невозможны. Терминальность попытки и задания разделена:
`attempt_is_terminal(status)` и `job_is_terminal(job)`. Запланированный
повтор возвращает задание в `queued`; история попыток при этом не меняется.

Коды ошибок: `queue_full`, `job_timeout`, `cancelled`, `interrupted`,
`model_timeout`, `model_unavailable`, `invalid_model_response`,
`invalid_evidence`, `input_too_long`, `invalid_source`,
`feature_schema_mismatch`, `stale_artifact`, `analysis_error`,
`internal_error`, `retry_exhausted`. Код `retry_exhausted` выставляется
только когда повторяемый код исчерпал бюджет `max_attempts` (или
`recovery_policy` отказался повторять `interrupted` при `retry_interrupted`,
потому что лимит уже достигнут). Тогда итоговый код задания — `retry_exhausted`,
а фактическая причина остаётся в `job_attempts[].error_code`, в журнале
`attempt_failed`, в событии и в `provenance.processing_error` диагностического
отчёта (плюс флаг `provenance.retry_exhausted = true`). Постоянные ошибки не
исчерпывают бюджет: они вообще не повторяются и сохраняют собственный код.
Коды `invalid_json` и `schema_error` — это коды ошибок разбора ответа модели;
в задании они проявляются как `invalid_model_response`, но в `retry.py`
учтены и как самостоятельные постоянные коды.

Управление (`JobManager`):

- `submit` только регистрирует задание. Переполненная очередь
  (`queue_limit`) даёт `JobQueueFull`: сдача остаётся в репозитории, отказ
  попадает в `rejected()`, задание не создаётся.
- `submit_idempotent` дополнительно дедуплицирует по ключу клиента.
- `run_pending` выполняет уже поставленные задания: `concurrency_limit`
  ограничивает число одновременно работающих анализаторов, каждый job получает
  `asyncio.timeout(timeout_s)`.
- `run_stream` — режим CLI: постановка и выполнение переплетены, окно «в
  полёте» ограничено `concurrency_limit + queue_limit`, поэтому корпус больше
  лимита обрабатывается порциями и очередь не растёт.
- `run_forever` — фоновый цикл API: сначала снимает завершённые задачи, затем
  добирает `claim_next` до лимита.
- `cancel` отменяет задание до старта или вызывает `task.cancel()` для
  запущенного; `CancelledError` пробрасывается, задание получает `cancelled`.
- `shutdown`/`ashutdown` отменяют ожидающие задания, дожидаются задач и
  останавливают пул.

Политика по умолчанию — `collect-errors`: сбой одного задания не теряет
остальные результаты. Флаг `--fail-fast` останавливает прогон на первой
ошибке. Когда повторяемый код исчерпал `max_attempts`, задание закрывается
кодом `retry_exhausted`; фактическая причина остаётся в истории попыток,
журнале и диагностическом отчёте (см. «Коды ошибок»).

`Executor` работает через `ThreadPoolExecutor` или `ProcessPoolExecutor`.
Потоки используют переданный реестр; процессы собирают реестр внутри воркера
(по строке `модуль:фабрика` либо через `build_registry`), поэтому
monkeypatch основного процесса им не виден.

## Отказы, повторы и восстановление

### Классификация ошибок

| Класс | Коды | Повтор |
|---|---|---|
| transient | `model_unavailable`, `model_timeout` | по умолчанию, до `max_attempts` |
| transient по флагу | `job_timeout`, `internal_error`, `interrupted` | `retry_job_timeout`, `retry_internal_error` и `retry_interrupted` доступны флагами CLI (`analyze` и `recover`) |
| permanent | `invalid_json`, `schema_error`, `invalid_model_response`, `invalid_evidence`, `input_too_long`, `invalid_source`, `feature_schema_mismatch`, `stale_artifact`, `analysis_error`, `queue_full`, `cancelled` | не повторяются никогда |

Классификация и политика живут в `retry.py` (`classify_error`,
`RetryPolicy`). Неизвестный код считается постоянным: повторять незнакомый
сбой опаснее, чем остановиться и показать его человеку.

### Backoff, jitter и управляемая генерация

`RetryPolicy` задаёт `max_attempts`, `base_delay_s`, `backoff_factor`,
`max_delay_s`, `jitter_ratio` и принимает внедряемые `rng` и `clock`.
Задержка экспоненциальная (`base * factor ** (attempt-1)`, с потолком) плюс
равномерный jitter; `rng` и `clock` позволяют тестам получить
детерминированные задержки и не спать по-настоящему.

Отложенная попытка хранится в `job_attempts.not_before` (а не в `sleep`),
поэтому переживает рестарт процесса. `claim_next` и `take_due_pending`
учитывают `not_before`, а `run_forever` ждёт до ближайшего срока с
прерыванием по `wake()`.

### Двухфазная запись результата

Выполнение попытки разделено на шаги:

1. `claim_attempt` → `running`;
2. вызов анализатора, замер `duration_ms`;
3. `save_report(..., canonical=True)` — только `INSERT`, без обновления;
4. `confirm_attempt` → `succeeded`;
5. при ошибке — `finish_attempt(...)` и диагностический отчёт
   (`canonical=False`).

Разрыв между шагами 3 и 4 моделирует остановку «после сохранения до
подтверждения». `save_report` идемпотентен: повторный вызов с тем же
`attempt_id` возвращает уже сохранённый отчёт. Если канонический отчёт этой
линии уже записан другой попыткой, результат текущей сохраняется как
диагностический (`is_canonical = 0`); частичный уникальный индекс
`reports_one_canonical` страхует от второго канонического отчёта при прямом
`INSERT`.

### Канонический отчёт

- один канонический отчёт на линию
  `(submission_id, analyzer_id, config_hash)`;
- отчёты неудачных попыток — диагностические: `is_canonical = 0`,
  `review_required = True`, `finding.kind = processing_error`, код причины в
  `provenance.processing_error`;
- повторный анализ с новым `config_version` создаёт новую линию с новым
  каноническим отчётом;
- триггер `reports_no_update` запрещает перезапись содержимого отчёта.

### Восстановление после остановки

`recover()` (SQLite и in-memory) обрабатывает незавершённые попытки:

1. `running` + канонический отчёт уже сохранён → `confirm_attempt` без
   повторного запуска анализатора (`RecoveryReport.confirmed`);
2. `running` без отчёта и без запроса отмены → `interrupted`; если политика
   разрешает повтор `interrupted` (флаг `--retry-interrupted` у `analyze` и
   `recover` либо `retry_interrupted` в `ExecutionConfig`/`RetryPolicy`),
   планируется новая попытка (`RecoveryReport.retried`); если повтор
   разрешён, но `max_attempts` уже достигнут, попытка закрывается кодом
   `retry_exhausted`;
3. активная попытка с запросом отмены → `cancelled`;
4. `queued` подхватывает раннер.

`recover()` выполняется автоматически в `lifespan` HTTP-приложения (`serve`).
Для файла SQLite без запуска API есть команда `school-lab recover --db …`:
она принимает те же retry-флаги (включая `--retry-interrupted`) и печатает
`RecoveryReport` (`confirmed`/`interrupted`/`cancelled`/`retried`).

`FaultHook` в `JobManager` позволяет тестам воспроизвести обе точки
остановки: `after_compute` (до сохранения) и `after_save` (до подтверждения).

### Журналы и сводка

`observability.py` пишет JSON-журнал `school_lab.jobs` по allowlist:
`correlation_id`, `job_id`, `attempt_id`, `attempt_no`, `status`,
`duration_ms`, `error_code`, `analyzer_version`, `event`. Полный текст и код
сдачи, токены, секреты и произвольные `payload` в журнал не попадают.

`correlation_id` генерируется в CLI/API (или берётся из `X-Correlation-ID`) и
хранится в задании. Сводка `store.summary()` содержит `total_jobs`,
`total_attempts`, `retries`, `by_status`, `total_duration_ms`,
`avg_duration_ms` и `failed_by_code`. Она доступна в
`school-lab summary --db`, в блоке `summary` у `analyze --show-jobs` и в
`GET /stats` (только преподаватель). Отдельная платформа мониторинга не
требуется.

## Хранение

SQLite в режиме WAL, один писатель, `BEGIN IMMEDIATE` для записи.

Схема — `SCHEMA_VERSION = 3` (этап Б ЛР 4 добавил `teacher_decisions`).
Несовместимая версия отвергается понятной ошибкой `SchemaVersionError`;
старую БД нужно пересоздать через `school-lab init-db --reset` (миграций
v1/v2→v3 нет, это осознанное решение).

| Таблица | Смысл |
|---|---|
| `submissions` | принятая версия сдачи (`payload_json` + `content_hash`) |
| `assignments` | задания для восстановления `AnalysisContext` |
| `jobs` | устойчивое задание по линии + проекция последней попытки |
| `job_attempts` | неизменяемая история попыток, `not_before`/`retry_after_s` |
| `idempotency` | ключ клиента → задание и попытка; уникален |
| `reports` | отчёты; `is_canonical`, `attempt_id`, provenance |
| `job_events` | журнал переходов с `attempt_no`, `error_code`, `duration_ms` |
| `teacher_decisions` | решения человека по отчёту, append-only история |

Инварианты закреплены в БД, а не только в коде:

- `UNIQUE(submission_id, analyzer_id, config_hash)` — одна линия анализа, один
  устойчивый `job_id`;
- `UNIQUE(job_id, attempt_no)` — попытки не перезаписываются;
- `attempts_succeeded_requires_report` и `jobs_succeeded_requires_report` —
  `succeeded` невозможен без отчёта;
- `reports_one_canonical` — ровно один канонический отчёт на линию анализа;
- `reports_no_update` — содержимое отчёта неизменно;
- `submissions_no_update` / `submissions_no_delete` — принятая сдача неизменна,
  `submission_hash` всегда соответствует сохранённому документу;
- `teacher_decisions_no_update` / `teacher_decisions_no_delete` — решение
  преподавателя неизменно, история только дополняется;
- `CHECK (outcome <> 'policy_violation' OR length(trim(rationale)) > 0)` —
  `policy_violation` без обоснования невозможен даже прямым `INSERT`;
- `UNIQUE(idempotency_key)` разрешает гонку двух одинаковых постановок:
  проигравший откатывается и читает прежнее задание.

Идемпотентность запуска:

| Ситуация | Результат |
|---|---|
| Новый ключ, очередь не полна | задание и первая попытка созданы |
| Тот же ключ и та же нагрузка | прежние задание и попытка, `replayed=true` |
| Тот же ключ, другая нагрузка | `idempotency_conflict` |
| Новая постановка по линии с каноническим отчётом | `replayed=true`, новых попыток нет |
| Новая постановка по линии без успеха | новая попытка того же `job_id`, `attempt_no = MAX + 1` |

История, отчёты и `submission_hash` читаются из того же файла, поэтому после
рестарта доступны прошлые результаты, а исходные сдачи не меняются.

## HTTP API

Приложение собирается `create_app(runtime)`; в `lifespan` выполняется
`recover()`, запускается `run_forever`, при остановке задачи отменяются и
соединение закрывается.

| Метод и путь | Кто | Успех |
|---|---|---|
| `GET /health` | без токена | `200` |
| `POST /submissions` | student | `201` accepted, `200` duplicate |
| `POST /submissions/{id}/analysis` | student-владелец | `202` первая постановка, `200` replay |
| `GET /jobs/{id}` | владелец, teacher своего задания | `200` + `attempts`, `events`, `review_required` |
| `GET /submissions/{id}/reports` | владелец, teacher своего задания | `200`, все попытки, `is_canonical`, публичное или полное `decision` |
| `POST /jobs/{id}/cancel` | student-владелец | `200` |
| `POST /reports/{id}/decisions` | teacher своего задания | `201`, решение сохранено |
| `GET /reports/{id}/decisions` | teacher своего задания | `200`, история решений |
| `GET /stats` | teacher | `200`, сводка по заданиям |

Коды ошибок: `401` без/с неверным токеном, `403` для teacher на
запись/отмену, `404` для чужого и несуществующего объекта (неотличимо), `409`
для конфликта сдачи и идемпотентности, `422` для обязательных полей, `429
queue_full` при переполненной очереди (сдача остаётся в БД).

`Idempotency-Key` обязателен: без него `422 idempotency_key_required`.
Необязательный `X-Correlation-ID` попадает в задание и все журналы; без него
идентификатор генерируется.
`analyzer_id` обязателен: без него `422 analyzer_id_required`.
Ответы строятся по whitelist-схемам: токены и секреты провайдера в них не
попадают, текст непредвиденного сбоя маскируется до имени типа исключения.

Токены — непрозрачные строки из локального `data/lab3/auth.json`:
```json
{
  "<token>": {
    "user_id": "teacher-1",
    "role": "teacher",
    "assignment_ids": ["assignment-01"]
  }
}
```

Сервер сравнивает их за постоянное время (`hmac.compare_digest`). В ответах и
в БД токен не появляется. `student_id` в теле сдачи не даёт доступа: при
несовпадении с токеном — `409 student_mismatch`.

## Решение преподавателя

`TeacherDecision` (`decisions.py`) — отдельная от `AnalysisReport` сущность.
Её создаёт только человек: анализатор не получает доступа к таблице решений,
не присваивает `outcome` и не заполняет `rationale` баллом.

```python
TeacherDecision(
    decision_id,          # идентификатор решения
    report_id,            # к какому отчёту
    teacher_id,           # кто решил (из principal, не из тела запроса)
    outcome,              # no_issue | needs_clarification | policy_violation
    rationale,            # внутреннее обоснование; обязательно для policy_violation
    student_feedback,     # публичная часть, которую видит студент
    created_at,           # tz-aware ISO
)
```

Правила:

- `policy_violation` с пустым `rationale` отклоняется доменом, HTTP (`422
  invalid_decision`) и `CHECK` в SQLite — даже прямым `INSERT`;
- два решения по одному отчёту не перезаписывают друг друга: `decisions`
  возвращает их в порядке `created_at`, `latest_decision` — последнее;
- `score` анализатора не подставляет обоснование и не влияет на решение;
- студент видит свой отчёт и `public_view` последнего решения (`outcome`,
  `student_feedback`), без `rationale` и `teacher_id`;
- чужая сдача и чужое задание неотличимы от отсутствующих (`404`).

Демонстрационный сценарий целиком:

```bash
uv run python scripts/demo_lab4b.py
# трейс: reports/lab4/demo_trace.json
```

## Релиз

```bash
# api + SQLite-том + локальный MLflow
docker compose up --build

# релизный прогон: фиксация артефактов и сравнение с ЛР 2
docker compose --profile release run --rm release

# локально, без Docker
uv run python scripts/build_lab4_release.py
uv run python scripts/compare_lab2_regression.py
```

- `Dockerfile` — `python:3.12-slim`, зависимости из `uv.lock`, запуск от
  непривилегированного пользователя, без секретов в образе. Сначала ставится
  только `--extra ml --extra api --no-dev --no-install-project` (исходников на
  слое ещё нет), затем копируются `src/`, `README.md` и остальное и выполняется
  полный `uv sync`.
- `compose.yaml` — `api` (том `sqlite-data`, healthcheck `/health`),
  `mlflow` (backend-store SQLite, том `mlflow-data`) и one-shot `release`.
- API и MLflow — изолированные процессы; SQLite — единственный writer.
- `reports/lab4/release.json` фиксирует версию пакета, sha256 `uv.lock`,
  хеши корпуса/пар/split, seed `42`, версии схемы признаков, промпта и
  обработки, манифесты артефактов и провайдер (без значения ключа).
- `reports/lab4/regression.json` пересчитывает token/TF-IDF/ML на сплите ЛР 2
  с теми же порогами; падение `f1_defined` больше `0.02` помечается
  `regressed`. Без `scikit-learn` ML-часть получает `unavailable`.

### Провайдер модели

По умолчанию релиз работает на `LocalModelStub` — офлайн, без сети. Настоящий
OpenAI-совместимый провайдер включается только конфигурацией:

```bash
SCHOOL_LAB_MODEL_PROVIDER=http
SCHOOL_LAB_MODEL_URL=https://provider.example/v1/chat/completions
SCHOOL_LAB_MODEL_NAME=gpt-4o-mini
SCHOOL_LAB_MODEL_API_KEY_ENV=MODEL_API_KEY   # имя переменной, не сам ключ
```

`HttpModelAdapter` (`ai.py`) шлёт запрос через stdlib `urllib`, проверяет
размер ответа и разбирает OpenAI-конверт; ответ проходит тот же
`parse_feedback`, что и stub. Значение ключа читается при вызове и не
попадает ни в payload, ни в журналы, ни в `Settings.provenance()`.

## CLI

Точка входа — `school-lab` (`python -m school_lab`), машинный JSON в stdout,
диагностика в stderr, код возврата `0` при успехе, `1` при доменной ошибке,
`2` при конфигурационной ошибке argparse.

| Команда | Назначение |
|---|---|
| `accept` | принять одну сдачу из JSON-файла |
| `import` | импортировать JSONL-корпус и записать manifest |
| `analyze` | выполнить анализаторы через реестр |
| `compare` | сравнить работы и сохранить пары/evidence |
| `evaluate` | подобрать порог и посчитать метрики |
| `diagnose` | построить контрольные случаи сходства |
| `feedback` | retrieval-кандидаты и проверенный ответ по рубрике |
| `summary` | сводка по заданиям из SQLite |
| `recover` | восстановить незавершённые попытки в SQLite |
| `decide` | сохранить решение преподавателя по отчёту |
| `decisions` | история решений по отчёту или сдаче |
| `init-db` | создать SQLite-схему и загрузить сдачи и задания |
| `add-user` | выпустить bearer-токен и записать его в конфиг |
| `serve` | запустить HTTP API |

Примеры:

```bash
# Приём и импорт
uv run school-lab accept --input submission.json
uv run school-lab import --source data/submissions.jsonl --manifest data/manifest.json

# Анализ и конкурентный запуск
uv run school-lab analyze --source data/submissions.jsonl \
  --assignment data/assignments.json --mode ml
uv run school-lab analyze --source data/submissions.jsonl \
  --assignment data/assignments.json \
  --analyzer length --analyzer requirements
uv run school-lab analyze --source data/submissions.jsonl \
  --assignment data/assignments.json \
  --concurrency 4 --queue-limit 64 --timeout 30 \
  --executor thread --batch-size 1 --show-jobs

# Сравнение работ
uv run school-lab compare --method token \
  --output reports/lab2/pairs_scored.jsonl
uv run school-lab compare --top-k 5
uv run school-lab evaluate --output reports/lab2/experiment.json
uv run school-lab evaluate --without-ml
uv run school-lab evaluate --mlflow
uv run school-lab diagnose --output reports/lab2/diagnostics.json
uv run school-lab feedback --submission-id lab2-sq-01-base --k 3

# Хранилище и API
uv run school-lab init-db --db data/lab3/app.db \
  --source data/submissions.jsonl --assignments data/assignments.json
uv run school-lab summary --db data/lab3/app.db
uv run school-lab recover --db data/lab3/app.db --retry-interrupted
uv run school-lab add-user --role teacher --user-id teacher-1 \
  --assignment assignment-01 --auth-config data/lab3/auth.json
uv run school-lab add-user --role student --user-id student-1 \
  --student-id student-001 --auth-config data/lab3/auth.json
uv run school-lab serve --db data/lab3/app.db \
  --auth-config data/lab3/auth.json --port 8000

# Решения преподавателя (ядро-сценарий)
uv run school-lab decide --db data/lab3/app.db \
  --report-id <report_id> --teacher-id teacher-1 \
  --outcome policy_violation --rationale "Совпадение с чужой работой"
uv run school-lab decisions --db data/lab3/app.db --report-id <report_id>
```

`init-db` идемпотентен: повторный запуск не дублирует сдачи. Флаг
`--reset` удаляет файл БД перед созданием схемы v3. `add-user`
печатает токен один раз в stdout и дописывает его в конфиг.
`summary` принимает `--correlation-id`: если он передан, значение
добавляется в выводимый JSON сводки. `recover` печатает `RecoveryReport` и
принимает retry-флаги (`--max-attempts`, `--backoff-*`, `--jitter`,
`--retry-seed`, `--retry-job-timeout`, `--retry-internal-error`,
`--retry-interrupted`).

### Флаги `analyze`

| Флаг | По умолчанию | Назначение |
|---|---|---|
| `--source` | `data/submissions.jsonl` | JSONL со сдачами |
| `--assignment` | `data/assignments.json` | задания и шаблоны |
| `--mode {ml,llm}` | из окружения | режим анализа |
| `--config-version` | из окружения | версия конфигурации |
| `--analyzer` | `length`, `template` | имя анализатора, можно повторять |
| `--executor {thread,process}` | `thread` | пул исполнителя |
| `--concurrency` | `4` | лимит одновременных анализаторов |
| `--queue-limit` | `64` | предел очереди до явного отказа |
| `--timeout` | `30` | тайм-аут задания, секунды |
| `--batch-size` | `1` | размер пакета модельных запросов |
| `--model-concurrency` | `4` | лимит обращений к модели |
| `--fail-fast` | выключен | остановка на первой ошибке |
| `--max-attempts` | `3` | число попыток для временных ошибок |
| `--backoff-base` | `0.5` | базовая задержка перед повтором, секунды |
| `--backoff-factor` | `2.0` | множитель экспоненциального backoff |
| `--backoff-max` | `30` | потолок задержки, секунды |
| `--jitter` | `0.2` | доля jitter в задержке |
| `--retry-seed` | нет | зерно jitter для воспроизводимых прогонов |
| `--retry-job-timeout` | выключен | повторять тайм-ауты |
| `--retry-internal-error` | выключен | повторять внутренние ошибки |
| `--retry-interrupted` | выключен | повторять прерванные при восстановлении попытки |
| `--correlation-id` | генерируется | идентификатор корреляции журналов |
| `--log-file` | нет | путь к JSON-журналу заданий |
| `--show-jobs` | выключен | сводка заданий и конфигурации |

Без `--show-jobs` печатается JSON-массив отчётов в детерминированном порядке
источник × анализаторы. С `--show-jobs` — объект `reports`, `jobs`,
`attempts`, `rejected`, `counts`, `summary`, `execution_config`,
`execution_config_hash`, `max_in_flight`.

## Конфигурация

Переменные окружения читает `Settings.from_env`:

| Переменная | По умолчанию | Назначение |
|---|---|---|
| `SCHOOL_LAB_MODE` | `ml` | режим `ml` или `llm` |
| `SCHOOL_LAB_PROCESSING_VERSION` | `lab1-v1` | версия обработки в manifest |
| `SCHOOL_LAB_FEATURE_SCHEMA_VERSION` | `features-1` | версия схемы признаков для ML |
| `SCHOOL_LAB_PROMPT_VERSION` | `prompt-1` | версия шаблона запроса для LLM |
| `SCHOOL_LAB_INPUT_MAX_CHARS` | `20000` | предел длины входа; передаётся встроенным `requirements`/`stub-feedback` |
| `SCHOOL_LAB_ARTIFACT_MAX_AGE_DAYS` | `180` | допустимый возраст ML-артефакта для `CheckedArtifactAnalyzer`/`check_artifact` |
| `SCHOOL_LAB_MODEL_PROVIDER` | `stub` | `stub` (офлайн) или `http` (внешний провайдер) |
| `SCHOOL_LAB_MODEL_URL` | локальный | URL OpenAI-совместимого провайдера |
| `SCHOOL_LAB_MODEL_NAME` | `gpt-4o-mini` | имя модели у провайдера |
| `SCHOOL_LAB_MODEL_TIMEOUT_S` | `30` | тайм-аут запроса к провайдеру |
| `SCHOOL_LAB_MODEL_API_KEY_ENV` | нет | **имя** переменной с ключом; само значение в конфиг не попадает |

Версия конфигурации входит в `config_hash` отчёта: для ML используется версия
схемы признаков, для LLM — версия шаблона. Режимы возвращают детерминированный
базовый результат и не обращаются к сети.

Пути к БД и токенам задаются флагами `--db` и `--auth-config`; значения по
умолчанию — `data/lab3/app.db` и `data/lab3/auth.json`.

## Структура репозитория

```text
data/
  submissions.jsonl          корректный корпус
  invalid_submissions.jsonl  ошибочные записи
  assignments.json           задания и разрешённые шаблоны
  manifest.json              идентификаторы, хеши, версия обработки
  lab2/                      корпус пар, split и задания сравнения
  lab3/                      SQLite и auth.json (создаются, в .gitignore)

src/school_lab/
  __init__.py         публичный экспорт пакета
  __main__.py         запуск через python -m school_lab
  errors.py           структурированные ошибки code/field/message
  models.py           доменные модели Submission, Assignment, Acceptance
  parser.py           JSON-разбор и явная валидация схемы
  hashing.py          канонический JSON и SHA-256
  repository.py       Protocol и in-memory репозиторий
  service.py          приём: accepted / duplicate / conflict
  sources.py          SourceRecord, InMemorySource, JSONLSource
  importer.py         импорт с частичным успехом и номерами строк
  manifest.py         построение и чтение manifest
  config.py           режимы ML / LLM и версии конфигурации
  analysis.py         Evidence, Finding, AnalysisReport, validate_report
  analyzers.py        LengthAnalyzer, TemplateAnalyzer, DeclarationAnalyzer
  registry.py         реестр фабрик анализаторов
  analysis_service.py выбор анализатора по реестру и проверка отчёта
  ai.py               InputPreparer, FeedbackBuilder, RequirementsAnalyzer, stub
  application.py      явная сборка репозитория, сервисов, реестра и проверки артефактов

  lab2_models.py      CorpusRecord, PairLabel, PairScore, PairEvidence
  corpus.py           ленивый разбор корпуса сравнения и разметки
  features.py         токены, 3-граммы, исключение шаблона
  similarity.py       Jaccard и evidence пары
  tfidf.py            TinyTfidf на стандартной библиотеке
  retrieval.py        eligibility, postings, top-k
  evaluation.py       split по семействам, порог, метрики
  lab2_feedback.py    рубрика и проверка цитат
  lab2_experiments.py конфигурация и хеши эксперимента
  lab2_ml.py          признаки пары и ML-классификатор (optional)
  lab2_mlflow.py      локальный экспорт прогона в MLflow (optional)
  lab2_diagnostics.py контрольные случаи сходства и шаблона
  lab2_cli.py         подкоманды compare, evaluate, feedback, diagnose

  jobs.py             AnalysisJob, JobSpec, статусы и коды ошибок
  job_store.py        порт JobStore и InMemoryJobStore
  job_manager.py      очередь, лимиты, тайм-ауты, отмена, collect-errors
  executor.py         пулы потоков и процессов, ExecutionConfig
  worker.py           синхронный вход анализатора для пула процессов
  lab3_bench.py       синтетические CPU/I/O анализаторы для замеров
  sqlite_store.py     схема SQLite, триггеры, транзакции, recover()
  retry.py            классификация ошибок, RetryPolicy, backoff и jitter
  observability.py    JSON-журнал заданий по allowlist полей
  artifacts.py        проверка схемы/свежести ML-артефакта, check_from_settings
  decisions.py        TeacherDecision: решение человека по отчёту
  job_io.py           JSON-представления сдач и заданий для хранилища
  report_io.py        сериализация и разбор AnalysisReport
  lab3_service.py     сценарии API и правила доступа
  lab3_auth.py        Principal и непрозрачные bearer-токены
  lab3_api.py         FastAPI-приложение
  cli.py              командная строка

tests/                        unit, контрактные и интеграционные тесты
tests/lab2_helpers.py         помощники тестов сравнения
tests/lab3_helpers.py         управляемые адаптеры: задержка, ошибка, зависание
tests/lab3b_helpers.py        барьерные адаптеры и ожидание состояний
tests/test_lab3b_*.py         тесты хранилища, идемпотентности, лимитов и API
tests/lab4_helpers.py         FakeClock, политики и управляемые анализаторы ЛР 4
tests/test_lab4_*.py          повторы, попытки, восстановление, канонический
                              отчёт, журналы, AI/ML-сбои, схема, API,
                              проверки пайплайна и CLI `recover`
tests/test_lab4b_*.py         решения преподавателя, доступ, CLI `decide`,
                              провайдер модели и stub без сети
scripts/build_lab2_corpus.py  детерминированная сборка корпуса пар
scripts/measure_lab1.py       замеры времени приёма и анализа
scripts/measure_lab2.py       замеры времени и памяти сравнения
scripts/measure_lab3.py       потоки против процессов и лаг event loop
scripts/measure_lab3b.py      sequential против concurrent на SQLite
scripts/measure_lab4.py       восстановление, backoff и двухфазная запись
scripts/demo_lab4b.py         демонстрационный сценарий этапа Б
scripts/build_lab4_release.py фиксация артефактов релиза
scripts/compare_lab2_regression.py сравнение с ЛР 2 и поиск регрессии
compose.yaml                  api + SQLite-том + MLflow + профиль release
Dockerfile                    образ API без секретов
reports/lab_1_report.md       отчёт по ЛР 1
reports/lab_2_report.md       отчёт по ЛР 2
reports/lab_3_report.md       отчёт по ЛР 3
reports/lab_4_report.md       отчёт по ЛР 4 (этапы А и Б)
reports/lab2/                 эксперимент, диагностика и mlruns
reports/lab3/benchmark.json   замеры выбора исполнителя
reports/lab3/benchmark_b.json замеры sequential против concurrent
reports/lab4/                 release, regression, benchmark и demo_trace
```

## Данные и артефакты

| Путь | Содержимое |
|---|---|
| `data/submissions.jsonl` | корректный корпус сдач |
| `data/invalid_submissions.jsonl` | записи с ошибками для проверки валидации |
| `data/assignments.json` | задания, шаблоны, требования |
| `data/manifest.json` | карта `submission_id` → хеш и версия обработки |
| `data/lab2/*` | корпус пар, метки, split, задания сравнения |
| `data/lab3/*` | SQLite и токены; создаются командами, в `.gitignore` |
| `reports/lab2/experiment.json` | порог, метрики, аблации |
| `reports/lab2/diagnostics.json` | контрольные случаи и разбор FP/FN |
| `reports/lab2/benchmark.json`, `profile.txt` | время, память, профиль |
| `reports/lab2/pairs_scored.jsonl` | размеченные пары с evidence |
| `reports/lab2/mlruns/` | локальный MLflow file-store (в `.gitignore`) |
| `reports/lab3/benchmark.json` | потоки против процессов |
| `reports/lab3/benchmark_b.json` | sequential против concurrent |
| `reports/lab4/release.json` | артефакты, seed и зависимости релиза |
| `reports/lab4/regression.json` | сравнение с ЛР 2 и флаг `regressed` |
| `reports/lab4/benchmark.json` | `recover()`, backoff и двухфазная запись |
| `reports/lab4/demo_trace.json` | трейс демонстрационного сценария |

## Тесты и проверки

```bash
uv run pytest
uv run ruff check .
uv run mypy
```

Тесты включают unit, контрактные и интеграционные сценарии:

- приём: корректная запись, повреждённый JSON, неверные типы, дубликат,
  конфликт, освобождение файла, неизменность исходной сдачи;
- анализ: диапазоны `evidence`, контракт отчёта, оба источника, оба
  анализатора там, где применим общий контракт;
- сравнение: признаки, Jaccard и граничные случаи, TF-IDF без утечки test,
  split по семействам, метрики с abstention, диагностика, ML без запрещённых
  признаков;
- исполнение: лимиты одновременности и очереди, тайм-ауты, отмена, коды ошибок
  модели, оба исполнителя, флаги CLI (`pytest-asyncio`);
- хранение: схема и триггеры, неизменность сдачи, «нет успеха без отчёта»,
  откат транзакции, `recover()`, чтение после рестарта;
- идемпотентность: replay, конфликт нагрузки, новая попытка, гонка двух
  постановок;
- API: 401/403/404/409/422/429, матрица доступа, отсутствие секретов в ответах;
- ЛР 4: классификация permanent/transient, конечное число попыток с
  детерминированными backoff и jitter, итоговый код `retry_exhausted` при
  исчерпании бюджета повторяемого кода, обе точки остановки (`after_compute`,
  `after_save`) и подтверждение сохранённого отчёта без повторного запуска,
  единственный канонический отчёт на линию, allowlist журналов и сводка,
  `input_too_long`, `invalid_evidence`, prompt injection и
  `insufficient_evidence`, несовместимая схема признаков и устаревший
  артефакт (в том числе встроенные в конвейер через `CheckedArtifactAnalyzer`),
  лимит входа из `Settings`, CLI-команда `recover`, отказ от схемы v1;
- ЛР 4 этап Б: `TeacherDecision` отдельно от отчёта, `policy_violation` без
  `rationale` отклоняется доменом, HTTP и `CHECK`, история двух решений не
  перезаписывается, анализатор не создаёт решений, студент видит
  `student_feedback` без `rationale`, чужой пользователь получает 404,
  решения переживают рестарт, stub работает без сети, HTTP-адаптер разбирает
  конверт провайдера и не раскрывает ключ.

## Замеры

```bash
# Приём и анализ: сводка корпуса и время сценариев (печатает JSON в stdout)
uv run python scripts/measure_lab1.py

# Сравнение: время, память, профиль
uv run python scripts/measure_lab2.py \
  --sizes 100,1000,5000 --repeats 3 \
  --profile-output reports/lab2/profile.txt \
  --output reports/lab2/benchmark.json

# Выбор исполнителя: потоки против процессов
uv run python scripts/measure_lab3.py \
  --output reports/lab3/benchmark.json

# Sequential против concurrent на SQLite
uv run python scripts/measure_lab3b.py \
  --output reports/lab3/benchmark_b.json

# ЛР 4: восстановление, backoff и двухфазная запись
uv run python scripts/measure_lab4.py \
  --output reports/lab4/benchmark.json
```

`measure_lab3.py` сравнивает реальные анализаторы, CPU-bound цикл и I/O-bound
ожидание, измеряет wall time, лаг event loop, накладные расходы и память.
`measure_lab3b.py` берёт 18 сдач и 36 заданий, каждый седьмой — управляемый
сбой, и сравнивает `concurrency_limit=1` с `concurrency_limit=3`.
`measure_lab4.py` замеряет `recover()` на 25/100/200 незавершённых попытках
(отдельно `confirmed` и `interrupted`), реальное ожидание backoff против
запланированных задержек и стоимость `save_report`/повторной записи/
`confirm_attempt`; результат — `reports/lab4/benchmark.json`.

## Правила и ограничения

- Код сдачи не исполняется: анализаторы работают с ним как с текстом.
- Повторный `submission_id` с тем же хешем возвращает `duplicate`, с другим
  содержимым — `conflict`; новая версия работы получает новый идентификатор.
- `ai_declaration` не используется как метка происхождения текста.
- `evidence` ссылается на исходные строки; `strip()` применяется только для
  проверки непустоты и не переписывает сохранённый текст.
- Шаблон сравнивается точным блоком строк без нормализации пробелов; конечный
  перевод строки не создаёт дополнительную строку.
- `tracemalloc` показывает память Python-объектов и не равен полному RSS;
  потоковое чтение не делает полный индекс константным по памяти.
- Реальные LLM не вызываются по умолчанию: релиз работает на
  детерминированной заглушке; `HttpModelAdapter` включается только
  `SCHOOL_LAB_MODEL_PROVIDER=http` и проверяется тестами на подменённом
  `urlopen`.
- Масштаб учебный: один процесс, один писатель SQLite, один узел API;
  горизонтальное масштабирование и очередь сообщений не поддерживаются.
- Модель доступа упрощена: роль `student`/`teacher` и статические токены;
  преподаватель видит только свои `assignment_ids`, студент — только свои
  сдачи; администратора и аудита действий нет.
- Безопасного исполнения кода сдачи нет и не планируется: анализатор не
  запускает присланный код и не получает инструментов выполнения.
- Выводы анализатора ограничены: `score` может быть `None`, критерии имеют
  статус `insufficient_evidence`, а `TeacherDecision` вводит человек —
  анализатор не присваивает `outcome` и не подставляет `rationale`.
- `rationale` — внутреннее обоснование преподавателя; студент видит только
  `student_feedback` и `outcome` последнего решения.
- Синхронный `Analyzer` нельзя прервать посреди вызова: тайм-аут и отмена
  освобождают задание, но рабочий поток или процесс дорабатывает вызов.
- Процессный исполнитель не наследует monkeypatch и изменяемое состояние
  основного процесса.
- Один процесс — один писатель SQLite; горизонтальное масштабирование не
  поддерживается (нужен внешний брокер).
- Аутентификация учебная: статические непрозрачные токены, без JWT, refresh и
  ротации.
- `data/lab3/*.db*` и `data/lab3/auth.json` в `.gitignore`.
