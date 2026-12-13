# Куценко М.Д. М8О-102СВ-26 Python

# Лабораторная 1 — Приём работ и расширяемые анализаторы

Основа системы онлайн-школы: приём студенческих сдач, строгая валидация,
неизменяемые версии работ, in-memory репозиторий, два взаимозаменяемых
источника, отчёты анализаторов со свидетельствами и реестр фабрик.

## Требования

- [uv](https://docs.astral.sh/uv/) или другой схожий пакетный менеджер
- Python 3.12 или новее

## Конфигурация виртуального окружения

```bash
uv venv
source .venv/bin/activate
uv sync
```

`uv sync` создаёт `.venv`, устанавливает пакет `school-lab` из `src/`
и development-группу: `pytest`, `mypy`, `ruff`.

ML и MLflow — опциональная группа; без неё ЛР 2 работает в режиме
`--without-ml`:

```bash
uv sync --extra ml
```

## Запуск тестов и проверок

```bash
uv run pytest
uv run ruff check .
uv run mypy
```

Тесты включают unit, контрактные и интеграционные сценарии: импорт,
повреждённый JSON, неверные типы, дубликат, конфликт, отказ анализатора,
освобождение файла, диапазоны `evidence` и неизменность исходной сдачи.
Для ЛР 3 добавлены асинхронные тесты (`pytest-asyncio`): лимиты
одновременности и очереди, тайм-ауты, отмена, коды ошибок модели, оба
исполнителя и флаги CLI. Тесты этапа Б проверяют SQLite-хранилище,
идемпотентность, восстановление после рестарта и HTTP-контракт.

## Команды CLI

Принять одну сдачу из JSON-файла:

```bash
uv run school-lab accept --input submission.json
```

Импортировать JSONL-корпус и записать manifest:

```bash
uv run school-lab import \
  --source data/submissions.jsonl \
  --manifest data/manifest.json
```

Запустить анализаторы через реестр `length` и `template` (по умолчанию):

```bash
uv run school-lab analyze \
  --source data/submissions.jsonl \
  --assignment data/assignments.json \
  --mode ml
```

Запуск с выбором конкретных анализаторов:

```bash
uv run school-lab analyze \
  --source data/submissions.jsonl \
  --assignment data/assignments.json \
  --analyzer length --analyzer requirements
```

Конкурентный запуск с явными лимитами и сводкой заданий (ЛР 3):

```bash
uv run school-lab analyze \
  --source data/submissions.jsonl \
  --assignment data/assignments.json \
  --concurrency 4 --queue-limit 64 --timeout 30 \
  --executor thread --batch-size 1 --show-jobs
```

Альтернативный запуск через модуль:

```bash
uv run python -m school_lab --help
```

CLI печатает машинный JSON в stdout, диагностику — в stderr и возвращает
`0` при успехе либо `1` при доменной или конфигурационной ошибке.

## Конфигурация анализа

Переменные окружения читает `Settings.from_env`:

| Переменная | По умолчанию | Назначение |
|---|---|---|
| `SCHOOL_LAB_MODE` | `ml` | режим `ml` или `llm` |
| `SCHOOL_LAB_PROCESSING_VERSION` | `lab1-v1` | версия обработки в manifest |
| `SCHOOL_LAB_FEATURE_SCHEMA_VERSION` | `features-1` | версия схемы признаков для ML |
| `SCHOOL_LAB_PROMPT_VERSION` | `prompt-1` | версия шаблона запроса для LLM |

Версия конфигурации входит в `config_hash` отчёта. Для ML используется
версия схемы признаков, для LLM — версия шаблона запроса. Режимы пока
возвращают детерминированный базовый результат и не обращаются к сети.

## Структура

```text
data/
  submissions.jsonl          корректный корпус
  invalid_submissions.jsonl  ошибочные записи
  assignments.json           задания и разрешённые шаблоны
  manifest.json              идентификаторы, хеши, версия обработки
  lab2/                      корпус пар, split и задания ЛР 2
  lab3/                      SQLite и auth.json (создаются, в .gitignore)

src/school_lab/
  __init__.py         публичный экспорт пакета
  errors.py           структурированные ошибки code/field/message
  models.py           доменные модели Submission, Assignment, Acceptance
  parser.py           JSON-разбор и явная валидация схемы
  hashing.py          канонический JSON и SHA-256
  repository.py       Protocol и in-memory репозиторий
  service.py          приём: accepted / duplicate / conflict
  sources.py          SourceRecord, InMemorySource, JSONLSource
  importer.py         импорт с частичным успехом и номерами строк
  config.py           режимы ML / LLM и версии конфигурации
  analysis.py         Evidence, Finding, AnalysisReport, validate_report
  analyzers.py        LengthAnalyzer, TemplateAnalyzer, DeclarationAnalyzer
  registry.py         реестр фабрик анализаторов
  analysis_service.py выбор анализатора по реестру и проверка отчёта
  ai.py               InputPreparer, FeedbackBuilder, RequirementsAnalyzer, stub
  jobs.py             AnalysisJob, JobSpec, статусы и коды ошибок
  executor.py         пулы потоков и процессов, ExecutionConfig
  job_store.py        порт JobStore и InMemoryJobStore
  job_manager.py      очередь, лимиты, тайм-ауты, отмена, collect-errors
  application.py      явная сборка репозитория, сервисов и реестра
  manifest.py         построение и чтение manifest
  cli.py              командная строка
  __main__.py         запуск через python -m school_lab
  lab2_models.py      CorpusRecord, PairLabel, PairScore, PairEvidence
  corpus.py           ленивый разбор корпуса ЛР 2 и разметки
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
  lab2_cli.py         подкоманды ЛР 2 (compare, evaluate, feedback, diagnose)
  worker.py           синхронный вход анализатора для пула процессов
  lab3_bench.py       синтетические CPU/I/O анализаторы для замеров
  sqlite_store.py     схема SQLite, триггеры, транзакции, recover()
  job_io.py           JSON-представления сдач и заданий для хранилища
  report_io.py        сериализация и разбор AnalysisReport
  lab3_service.py     сценарии этапа Б и правила доступа
  lab3_auth.py        Principal и непрозрачные bearer-токены
  lab3_api.py         FastAPI-приложение этапа Б

tests/                        unit, контрактные и интеграционные тесты
tests/lab2_helpers.py         помощники тестов ЛР 2
tests/lab3_helpers.py         управляемые адаптеры: задержка, ошибка, зависание
tests/lab3b_helpers.py        барьерные адаптеры и ожидание состояний этапа Б
tests/test_lab3b_*.py         тесты хранилища, идемпотентности, лимитов и API
scripts/build_lab2_corpus.py  детерминированная сборка корпуса ЛР 2
scripts/measure_lab1.py       замеры времени ЛР 1
scripts/measure_lab2.py       замеры времени и памяти ЛР 2
scripts/measure_lab3.py       потоки против процессов и лаг event loop
scripts/measure_lab3b.py      sequential против concurrent на SQLite
reports/lab_1_report.md       отчёт по этапам A и B
reports/lab_2_report.md       отчёт по ЛР 2
reports/lab_3_report.md       отчёт по ЛР 3, этапы A и Б
reports/lab2/                 эксперимент, диагностика и mlruns ЛР 2
reports/lab3/benchmark.json   результаты замеров ЛР 3, этап А
reports/lab3/benchmark_b.json результаты замеров ЛР 3, этап Б
```

## Контракт анализатора

```python
class Analyzer(Protocol):
    @property
    def analyzer_id(self) -> str: ...
    @property
    def analyzer_version(self) -> str: ...
    def analyze(self, submission: Submission, context: AnalysisContext) -> AnalysisReport: ...
```

`AnalysisContext` передаёт `Assignment`, режим и версию конфигурации.
`AnalysisReport` содержит `report_id`, `submission_id`, `submission_hash`,
`analyzer_id`, `analyzer_version`, `config_hash`, `findings`, `created_at`
и `review_required`. Каждое `Finding` имеет `kind`, `score`, `evidence` и
объяснение. `score=None` означает отсутствие обоснованной численной оценки.

`validate_report` проверяет связь отчёта с исходной версией сдачи и
конфигурацией, допустимость `score`, тип `review_required`, формат времени
и диапазоны `evidence`. Номера строк относятся к оригинальному `text` или
`code`, а не к нормализованному представлению.

## Источники

`InMemorySource` и `JSONLSource` предоставляют одинаковый контракт
`open() -> context manager[iterator[SourceRecord]]`. Записи сохраняют
физический номер строки и содержат либо разобранный объект, либо `invalid_json`.
`InMemorySource` выдаёт глубокие копии и не изменяет исходную коллекцию.
`JSONLSource` закрывает файл при полном чтении, раннем выходе и исключении
потребителя. Пустые физические строки пропускаются.

## Анализаторы

- `LengthAnalyzer` (`length`) — считает непустые строки `text` и `code`,
  возвращает `rubric_feedback` со `score=None` и свидетельства по строкам.
  Длина не оценивает качество решения.
- `TemplateAnalyzer` (`template`) — ищет точные блочные совпадения с
  `allowed_template`, возвращает `similarity` со `score=None` и отдельным
  пояснением, что совпадение разрешено. Совпадение не доказывает плагиат.
- `DeclarationAnalyzer` (`declaration`) — описывает принятую AI-декларацию;
  требует ручной проверки, если студент не подтвердил результат.
- `RequirementsAnalyzer` (`requirements`) — локальная эвристика наличия
  объявления `solve`; поиск подстроки не доказывает корректность алгоритма.
- `StubFeedbackAnalyzer` (`stub-feedback`) — локальная заглушка модели с тем
  же контрактом отчёта; реальные вызовы LLM не выполняются.

Новый анализатор подключается регистрацией фабрики в `AnalyzerRegistry`,
без изменения `AnalysisService`.

## Правила

- Код сдачи не исполняется: анализаторы работают с ним как с текстом.
- Повторный `submission_id` с тем же хешем возвращает `duplicate`.
- Повторный `submission_id` с другим содержимым даёт `conflict`.
- Новая версия работы получает новый `submission_id`.
- Ошибка одной строки JSONL не останавливает импорт остальных строк.
- `ai_declaration` не используется как метка происхождения текста.
- Импорт атомарен на уровне одной сдачи, а не всего файла.
- `evidence` ссылается на исходные строки; `strip()` применяется только
  для проверки непустоты, но не переписывает сохранённый текст.
- Шаблон сравнивается точным блоком строк без нормализации пробелов;
  конечный перевод строки не создаёт дополнительную строку.

## Лабораторная 2 — сравнение работ

ЛР 2 дополняет систему и **не изменяет** корпус, схему `Submission`, manifest
и хеши ЛР 1. Данные и разметка лежат отдельно в `data/lab2/`:

| Файл | Назначение |
|---|---|
| `data/lab2/assignments.json` | задания с разрешённым шаблоном |
| `data/lab2/corpus.jsonl` | 41 сдача с `family_id`, `parent_id`, `transformation` |
| `data/lab2/pairs.jsonl` | пары с метками и частью split |
| `data/lab2/split.json` | разбиение по семействам, сид и карта сдач |

Корпус детерминированно собирает скрипт:

```bash
uv run python scripts/build_lab2_corpus.py
```

### Команды

Сравнить пары и сохранить evidence:

```bash
uv run school-lab compare \
  --method token \
  --output reports/lab2/pairs_scored.jsonl
```

Для TF-IDF нужен `--split`: словарь и IDF обучаются только на train.

Top-k кандидатов вместо всех пар:

```bash
uv run school-lab compare --top-k 5
```

Выбрать порог на validation и оценить test (token, TF-IDF и ML):

```bash
uv run school-lab evaluate --output reports/lab2/experiment.json
```

ML/MLflow — опциональная группа зависимостей:

```bash
uv sync --extra ml                 # scikit-learn + mlflow
uv run school-lab evaluate --without-ml            # только token и TF-IDF
uv run school-lab evaluate --mlflow                # записать прогон в MLflow
uv run school-lab diagnose --output reports/lab2/diagnostics.json
```

По умолчанию MLflow пишет в локальный `reports/lab2/mlruns` (каталог в
`.gitignore`); путь и имя эксперимента задаются `--mlflow-tracking-uri` и
`--mlflow-experiment`.

Измерить этапы, профиль и расход памяти отдельным скриптом
(артефакты `reports/lab2/benchmark.json` и `reports/lab2/profile.txt`):

```bash
uv run python scripts/measure_lab2.py \
  --sizes 100,1000,5000 --repeats 3 \
  --profile-output reports/lab2/profile.txt \
  --output reports/lab2/benchmark.json
```

Retrieval-кандидаты и проверенный ответ по рубрике:

```bash
uv run school-lab feedback --submission-id lab2-sq-01-base --k 3
```

### Представление и правила

- Признаки — 3-граммы токенов `tokenize`; пробелы и комментарии не влияют.
- Окна, пересекающиеся со строками разрешённого шаблона, исключаются целиком;
  токены не удаляются и заново не склеиваются.
- Jaccard возвращает `None` при пустом объединении, `0` при одном пустом
  множестве; некорректный Python даёт `invalid_source`.
- Разбиение выполняется по `family_id`, поэтому варианты одного семейства не
  попадают в разные части; порог подбирается на validation, метрики — на test.
- `abstention` (`score = None`) не считается отрицательным ответом и
  показывается отдельными полями `abstention_rate`, `positive_abstentions`,
  `recall_all_positives`.
- `feedback` сначала измеримо отбирает кандидатов, затем проверяет ответ модели:
  критерии рубрики, статусы и точные цитаты строк.
- ML-классификатор (`lab2_ml.py`) использует только производные от кода признаки
  пары (`token_jaccard`, `tfidf_cosine`, `length_ratio`, `token_overlap`,
  наличие шаблона, флаги отсутствия данных) и обучается только на парах train.
  `derivation_relation`, `family_id` и `template_only` в признаки не входят.
- Ошибки диагностируются с evidence: для каждой FP/FN пары сохраняются общие
  3-граммы с диапазонами строк, диапазоны шаблона и число token-признаков.
- Ablation `include_template` пересчитывает token-метод с шаблоном внутри
  признаков и показывает, что общий разрешённый шаблон завышает сходство.
- `scripts/measure_lab2.py` измеряет этапы корпуса и масштабирование индекса
  отдельными прогонами времени и памяти; `tracemalloc` показывает память
  Python-объектов и не равен полному RSS процесса.
- Потоковое чтение не делает полный индекс константным по памяти: индекс
  `submission_id → признаки` растёт с числом документов и признаков.

Подробный отчёт: `reports/lab_2_report.md`; машинные артефакты — в
`reports/lab2/`.

## Лабораторная 3 — ограниченный исполнитель

ЛР 3 добавляет конкурентное выполнение, не превращая доменную модель в
async. Синхронные `Analyzer` и `AnalysisService` не меняются; асинхронность
находится снаружи, в менеджере заданий.

### Задание и его жизненный цикл

`AnalysisJob` (`jobs.py`) фиксирует `job_id`, `submission_id`,
`submission_hash`, `analyzer_id`, `config_hash`, `status`, `attempt_no`,
временные метки, `batch_id`/`batch_size` и код ошибки. `config_hash` — это
`AnalysisContext.config_hash()` из ЛР 1; хеш параметров исполнения хранится
отдельно (`ExecutionConfig.config_hash()`).

Статусы: `queued → running → succeeded | failed | timed_out | cancelled |
interrupted`, а также `rejected` для явного отказа в постановке. Переходы
проверяются `ensure_transition`, поэтому повторное завершение или возврат в
`running` невозможны. `interrupted` появляется только после перезапуска
процесса (этап Б). `attempt_no` растёт при повторном запуске анализа после
терминальной ошибки — каждая попытка хранится отдельно.

Коды ошибок задания: `queue_full`, `job_timeout`, `cancelled`,
`interrupted`, `model_timeout`, `model_unavailable`,
`invalid_model_response`, `analysis_error`, `internal_error`.

### Постановка, лимиты и отмена

- `JobManager.submit` только регистрирует задание. При заполненной очереди
  (`queue_limit`) постановка отклоняется `JobQueueFull`, сдача в репозитории
  остаётся нетронутой, отказ попадает в `rejected()`.
- `JobManager.run_stream` — режим CLI: постановка и выполнение переплетены.
  Окно «в полёте» ограничено `concurrency_limit + queue_limit`; когда оно
  занято, ленивый источник приостанавливается. Поэтому корпус больше лимита
  обрабатывается порциями, очередь не растёт, а `max_in_flight` в
  `--show-jobs` подтверждает границу. Прямой `submit` сверх лимита
  по-прежнему даёт `queue_full`.
- `JobManager.run_pending` выполняет уже поставленные задания:
  `concurrency_limit` ограничивает число одновременно работающих
  анализаторов, каждый job получает `asyncio.timeout(timeout_s)`.
- `cancel(job_id)` отменяет задание до старта или вызывает `task.cancel()`
  для запущенного. `CancelledError` пробрасывается, а задание получает
  статус `cancelled` с кодом `cancelled`.
- `shutdown()`/`ashutdown()` отменяют ожидающие задания, дожидаются задач и
  останавливают пул, поэтому после остановки не остаётся задач, которыми
  исполнитель уже не управляет.

Политика ошибок по умолчанию — `collect-errors`: сбой одного задания не
теряет остальные результаты, и все успешные отчёты печатаются. Флаг
`--fail-fast` останавливает прогон на первой ошибке.

### Исполнители и модельный адаптер

`Executor` работает через `ThreadPoolExecutor` или `ProcessPoolExecutor`.
Потоки используют переданный реестр; процессы собирают реестр внутри
воркера (по строке `модуль:фабрика` либо `build_registry`). `LimitedModelAdapter`
ограничивает конкурентные обращения к модели и фиксирует `batch_size`
в `BatchConfig`; `TimeoutError` → `model_timeout`, недоступность →
`model_unavailable`, невалидный ответ → `invalid_model_response`.

`StubFeedbackAnalyzer` и реальный адаптер используют один и тот же
`ModelAdapter.generate`, поэтому замена stub не меняет управление заданием.

### Флаги `analyze`

| Флаг | По умолчанию | Назначение |
|---|---|---|
| `--executor {thread,process}` | `thread` | пул исполнителя |
| `--concurrency` | `4` | лимит одновременных анализаторов |
| `--queue-limit` | `64` | предел очереди до явного отказа |
| `--timeout` | `30` | тайм-аут задания, секунды |
| `--batch-size` | `1` | размер пакета модельных запросов |
| `--model-concurrency` | `4` | лимит обращений к модели |
| `--fail-fast` | выключен | остановка на первой ошибке |
| `--show-jobs` | выключен | сводка заданий и конфигурации |

Без `--show-jobs` вывод остаётся прежним: JSON-массив отчётов в детерминированном
порядке источник × анализаторы. С `--show-jobs` печатается объект `reports`,
`jobs`, `rejected`, `counts`, `execution_config`, `execution_config_hash` и
`max_in_flight`. Код возврата `0` — все задания успешны; `1` — есть ошибки,
тайм-ауты, отмены или отказы; `2` — конфигурационная ошибка argparse.

`analyze` использует `JobManager.run_stream`: сдача принимается лениво, а
постановка приостанавливается, пока окно `concurrency_limit + queue_limit`
занято. Поэтому корпус из 18 сдач при `--queue-limit 16` не отклоняется
целиком, и `--queue-limit` ограничивает именно очередь, а не размер корпуса.

### Замеры

```bash
uv run python scripts/measure_lab3.py \
  --output reports/lab3/benchmark.json
```

Скрипт сравнивает потоки и процессы на реальных анализаторах, CPU-bound
цикле и I/O-bound ожидании, измеряет wall time, лаг event loop, накладные
расходы и память. Результаты и обоснование выбора исполнителя —
в `reports/lab_3_report.md`.


## Лабораторная 3, этап Б — durable-хранилище и HTTP API

Этап Б добавляет постоянное состояние и сетевой интерфейс, не меняя домен.
`JobManager` теперь работает через порт `JobStore`: в памяти
(`InMemoryJobStore` — поведение этапа А) или в SQLite
(`SqliteJobStore`). Жизненный цикл задания, лимиты и коды ошибок описаны
один раз, поэтому CLI и API ведут себя одинаково.

### Хранение

SQLite в режиме WAL, один писатель, `BEGIN IMMEDIATE`. Схема:

| Таблица | Смысл |
|---|---|
| `submissions` | принятая версия сдачи (`payload_json` + `content_hash`) |
| `assignments` | задания для восстановления `AnalysisContext` |
| `jobs` | задания, попытки и переходы статусов |
| `idempotency` | ключ клиента → задание; уникален |
| `reports` | отчёты анализаторов и provenance |
| `job_events` | журнал переходов для `GET /jobs/{id}` |

Ограничения закреплены в БД:

- `jobs_succeeded_requires_report` — статус `succeeded` невозможен без
  строки в `reports`. Отчёт и финальный статус пишутся одной транзакцией,
  поэтому промежуточного «готово, но без результата» состояния нет.
- `submissions_no_update` / `submissions_no_delete` — принятая сдача
  неизменна; `submission_hash` всегда соответствует сохранённому документу.
- `UNIQUE(submission_id, analyzer_id, config_hash, attempt_no)` — каждая
  попытка отдельная; `UNIQUE(idempotency_key)` разрешает гонку двух
  одинаковых постановок.

### Восстановление после перезапуска

При старте приложения `recover()`:

1. `running` без запроса отмены → `interrupted` (код `interrupted`), попытка
   закрыта, повтора нет;
2. `running`/`queued` с запросом отмены → `cancelled`;
3. остальные `queued` подхватываются раннером.

История, отчёты и `submission_hash` читаются из того же файла, поэтому
после рестарта доступны прошлые результаты, а исходные сдачи не меняются.

### Маршруты

| Метод и путь | Кто | Успех |
|---|---|---|
| `GET /health` | без токена | `200` |
| `POST /submissions` | student | `201` accepted, `200` duplicate |
| `POST /submissions/{id}/analysis` | student-владелец | `202` первая постановка, `200` replay |
| `GET /jobs/{id}` | владелец, teacher своего задания | `200` (+ `events`) |
| `GET /submissions/{id}/reports` | владелец, teacher своего задания | `200` (все попытки) |
| `POST /jobs/{id}/cancel` | student-владелец | `200` |

Коды ошибок: `401` без/с неверным токеном, `403` для teacher на
запись/отмену, `404` для чужого и несуществующего объекта (неотличимо),
`409` для конфликта сдачи и идемпотентности, `422` для обязательных полей,
`429 queue_full` при переполненной очереди (сдача остаётся в БД).
`Idempotency-Key` обязателен: без него `422 idempotency_key_required`.
`analyzer_id` обязателен: без него `422 analyzer_id_required`.

### Аутентификация

Токены — непрозрачные строки из локального `data/lab3/auth.json`:
`{"<token>": {"user_id": ..., "role": "student|teacher", "student_id": ...,
"assignment_ids": [...]}}`. Сервер сравнивает их за постоянное время
(`hmac.compare_digest`). В ответах и в БД токен не появляется.
`student_id` в теле сдачи не даёт доступа: при несовпадении с токеном —
`409 student_mismatch`.

### Команды

```bash
uv sync --extra api                     # fastapi + uvicorn + httpx2
uv run school-lab init-db --db data/lab3/app.db \
  --source data/submissions.jsonl --assignments data/assignments.json
uv run school-lab add-user --role teacher --user-id teacher-1 \
  --assignment assignment-01 --auth-config data/lab3/auth.json
uv run school-lab add-user --role student --user-id student-1 \
  --student-id student-001 --auth-config data/lab3/auth.json
uv run school-lab serve --db data/lab3/app.db \
  --auth-config data/lab3/auth.json --port 8000
```

`init-db` идемпотентен: повторный запуск не дублирует сдачи. `add-user`
печатает токен один раз в stdout и дописывает его в конфиг.

### Замеры

```bash
uv run python scripts/measure_lab3b.py \
  --output reports/lab3/benchmark_b.json
```

Сравниваются `sequential` (`concurrency_limit=1`) и `concurrent`
(`concurrency_limit=3`, `queue_limit=8`) на одинаковых 18 сдачах,
36 заданиях, каждый седьмой — управляемый сбой. Результаты и вывод — в
`reports/lab_3_report.md`.

### Ограничения

- Один процесс — один писатель SQLite; горизонтальное масштабирование не
  поддерживается (нужен внешний брокер).
- Синхронный `Analyzer` нельзя прервать посреди вызова: отмена освобождает
  задание, поток дорабатывает в фоне.
- Внешняя модель может отсутствовать: baseline и stub идут через один
  `ModelAdapter`, provenance фиксирует версии и `mlflow_run_id` (nullable).
- Аутентификация учебная: статические токены, без JWT, refresh и ротации.
- `data/lab3/*.db*` и `data/lab3/auth.json` в `.gitignore`.
