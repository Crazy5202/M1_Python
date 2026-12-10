# Отчёт по лабораторной работе 1

## «Приём работ и расширяемые анализаторы»

Работа выполнена по основной траектории **AI и MLOps** на базовом уровне с
элементами углубления: контракт анализатора вынесен в домен, источники и
анализаторы подключаются через общие интерфейсы, а версии конфигурации входят
в `config_hash` отчёта.

Отчёт объединяет результаты двух этапов:

- **этап A** — пакет, модель `Submission`, строгая валидация JSON, хеширование,
  in-memory репозиторий, приём и импорт корпуса, manifest, конфигурация ML/LLM;
- **этап B** — контракт `Analyzer`, доменный отчёт со свидетельствами,
  `LengthAnalyzer` и `TemplateAnalyzer`, два источника, реестр фабрик,
  центральный `AnalysisService` и локальная AI/MLOps-ветка без сети.

HTTP-адаптер, база данных, очередь, конкурентный запуск и реальные вызовы LLM
в объём ЛР 1 не входят.

## 1. Схема решения

```mermaid
flowchart TB
    subgraph CLI["Адаптер CLI: cli.py / __main__.py"]
        CMD["accept | import | analyze"]
    end

    subgraph WIRE["Сборка приложения: application.py"]
        APP["build_application()<br/>repository + services + registry"]
    end

    subgraph INGEST["Приём, источники и импорт, этапы A + B"]
        P["parser.py<br/>decode_json / parse_submission / parse_assignment"]
        H["hashing.py<br/>canonical_json / SHA-256"]
        SVC["service.py<br/>SubmissionService"]
        REPO["repository.py<br/>InMemorySubmissionRepository"]
        SRC["sources.py<br/>InMemorySource / JSONLSource"]
        IMP["importer.py<br/>import_source / import_submissions"]
        MAN["manifest.py<br/>build_manifest / write_manifest"]
    end

    subgraph ANALYZE["Анализ, этап B"]
        AS["analysis_service.py<br/>AnalysisService"]
        REG["registry.py<br/>AnalyzerRegistry"]
        CTR["analysis.py<br/>AnalysisContext / Evidence / Finding /<br/>AnalysisReport / validate_report"]
        ANA["analyzers.py<br/>Length / Template / Declaration"]
        AI["ai.py<br/>InputPreparer / FeedbackBuilder /<br/>Requirements / StubFeedback / LocalModelStub"]
    end

    subgraph CONFIG["Конфигурация"]
        CFG["config.py<br/>Settings / AnalysisMode"]
    end

    DATA[("data/submissions.jsonl<br/>data/invalid_submissions.jsonl<br/>data/assignments.json")]
    MJSON[("data/manifest.json")]

    CMD --> APP
    CMD --> P
    APP --> SVC
    APP --> AS
    APP --> REG
    P --> SVC
    SVC --> H
    SVC --> REPO
    AS --> REPO
    AS --> REG
    REG --> ANA
    REG --> AI
    ANA --> CTR
    AI --> CTR
    SRC --> IMP
    IMP --> SVC
    IMP --> MAN
    MAN --> MJSON
    DATA --> SRC
    DATA --> P
    CFG --> CMD
    CFG --> CTR
```

### Поток данных

1. **`accept`** — JSON-файл → `decode_json` → `SubmissionService.accept` →
   `parse_submission` → `submission_hash` → `repository.get/add` → `Acceptance`.
2. **`import`** — `JSONLSource` или `InMemorySource` → `SourceRecord` →
   `parse_submission` → `accept_submission` → `ImportResult` → при необходимости
   `manifest.json`.
3. **`analyze`** — JSONL-корпус → приём каждой сдачи → поиск `Assignment` →
   `AnalysisContext` → `AnalysisService.run_all` → фабрика из реестра →
   `analyzer.analyze` → `validate_report` → JSON-отчёты.

### Модули и этапы

| Модуль | Роль | Этап |
|---|---|---|
| `models.py` | `Submission`, `AIDeclaration`, `Assignment`, `Acceptance` | A |
| `errors.py` | структурированная `SubmissionError(code, field, message)` | A |
| `parser.py` | разбор JSON и явная проверка схемы сдачи и задания | A |
| `hashing.py` | канонический JSON и SHA-256 | A |
| `repository.py` | `Protocol` репозитория и in-memory реализация | A |
| `service.py` | приём: `accepted` / `duplicate` / `conflict` | A |
| `importer.py` | импорт с частичным успехом и номерами строк | A |
| `manifest.py` | идентификаторы, хеши и версия обработки | A |
| `config.py` | режимы `ml`/`llm`, версии признаков и промпта | A |
| `sources.py` | `SourceRecord`, `InMemorySource`, `JSONLSource` | B |
| `analysis.py` | контракт отчёта, `Evidence`, `Finding`, `validate_report` | B |
| `analyzers.py` | `LengthAnalyzer`, `TemplateAnalyzer`, `DeclarationAnalyzer` | B |
| `registry.py` | реестр фабрик анализаторов | B |
| `analysis_service.py` | выбор анализатора по реестру и проверка отчёта | B |
| `ai.py` | подготовка входа, feedback, requirements и stub модели | B |
| `application.py` | явная сборка репозитория, сервисов и реестра | A + B |
| `cli.py`, `__main__.py` | команды `accept`, `import`, `analyze` | A + B |

## 2. Выполненные требования

### 2.1. Этап A — приём и валидация

- Пакет оформлен в `src`-layout (`src/school_lab/`), публичные функции
  аннотированы; доменный слой не читает `stdin` и не обращается к HTTP.
- `Submission` и `AIDeclaration` — неизменяемые dataclass-модели; входной
  JSON-объект не изменяется.
- `parser.py` проверяет обязательный и точный набор полей, строковые типы,
  непустые `submission_id`/`student_id`/`assignment_id`, timestamp с
  обязательным часовым поясом и согласованность AI-декларации.
- Отдельно различаются `invalid_json`, `schema_error`, `unsupported_version` и
  `conflict`; каждая ошибка содержит `code`, `field` и `message`.
- Повторный `submission_id` с тем же хешем возвращает `duplicate`; тот же
  идентификатор с другим содержимым даёт `conflict` и не перезаписывает
  исходную запись. Новая версия работы получает новый `submission_id`.
- `hashing.py` строит канонический JSON (сортировка ключей, без пробелов,
  `ensure_ascii=False`, `allow_nan=False`) и SHA-256 от него.
- Импорт JSONL обрабатывает файл построчно, сохраняет физические номера строк и
  продолжает работу после повреждённой записи, накапливая `accepted`,
  `duplicates` и `issues`.
- Manifest содержит версию manifest, версию обработки, источник, число сдач и
  для каждой записи — идентификаторы, `content_hash`, `code_hash` и
  `source_line`.
- `config.py` задаёт режим `ml`/`llm` и версии `features-1`/`prompt-1`; оба
  режима возвращают детерминированный базовый результат без сети.
- `ai_declaration` не используется как обучающая метка происхождения текста.

### 2.2. Этап B — контракты и расширения

#### Контракт анализа

`src/school_lab/analysis.py` содержит:

- `AnalysisContext` — `Assignment`, режим `ml`/`llm`, `config_version`;
- `Evidence` — сдача, поле `text`/`code`, включительный диапазон строк;
- `Finding` — вид `similarity`/`rubric_feedback`/`processing_error`,
  `score: float | None`, свидетельства и объяснение;
- `AnalysisReport` — `report_id`, `submission_id`, `submission_hash`,
  `analyzer_id`, `analyzer_version`, `config_hash`, `findings`,
  `created_at`, `review_required`;
- `Analyzer` — структурный `Protocol` с `analyzer_id`, `analyzer_version`
  и `analyze(submission, context)`;
- `validate_report` — проверка связи отчёта с исходной сдачей и
  конфигурацией, типа `review_required`, формата времени, `score` и
  диапазонов `evidence`.

Контракт синхронный. Конкурентный адаптер относится к ЛР 3.

#### Анализаторы

- `LengthAnalyzer` считает непустые строки `text` и `code`, возвращает
  `rubric_feedback` со `score=None`. Свидетельства ссылаются на исходные
  номера строк.
- `TemplateAnalyzer` ищет точные блочные совпадения с разрешённым шаблоном,
  возвращает `similarity` со `score=None` и пояснением, что совпадение
  разрешено и не является основанием санкции.
- `DeclarationAnalyzer` описывает принятую AI-декларацию и запрашивает
  ручную проверку, если студент не подтвердил результат.
- `RequirementsAnalyzer` — локальная эвристика наличия объявления `solve`.
- `StubFeedbackAnalyzer` — локальная заглушка модели; ответ проверяется
  функцией `parse_feedback` до создания отчёта.

#### Источники и импорт

- `InMemorySource` выдаёт глубокие копии и не изменяет исходную коллекцию.
- `JSONLSource` читает файл построчно, сохраняет физические номера строк,
  превращает повреждённую строку в `SourceRecord.error` и продолжает чтение.
- Файл закрывается при полном чтении, раннем выходе и исключении
  потребителя.
- `import_source` обрабатывает все записи, накапливая `accepted`,
  `duplicates` и `issues`. Импорт атомарен на уровне одной сдачи.

#### Реестр и центральный сервис

`AnalyzerRegistry` хранит фабрики и проверяет уникальность имени, известность
имени и совпадение имени с `analyzer_id`. `AnalysisService` выбирает
анализатор по реестру, не содержит ветвления по конкретным классам и
проверяет отчёт на границе. Третий анализатор подключается регистрацией.

#### AI/MLOps

- `InputPreparer` отделяет подготовку входа от model-adapter.
- `FeedbackBuilder` формирует доменное наблюдение из проверенного ответа.
- `FeatureInputPreparer` фиксирует `features-1`, `PromptInputPreparer` —
  `prompt-1`.
- `config_hash` учитывает задание, режим и версию конфигурации; `--mode`
  выбирает соответствующую версию (`features-1` для ML, `prompt-1` для LLM).
- `LocalModelStub` не обращается к сети.
- `ai_declaration` не используется как обучающая метка происхождения текста.

### 2.3. Тесты

Набор содержит **171 тест**: unit, контрактные и интеграционные сценарии.
Проверены валидный импорт, повреждённый JSON, неверные типы, неизвестное поле,
дубликат, конфликт, отказ анализатора, чужая конфигурация,
`score=True`/`NaN`/`1.5`, строка 0 и выход за границы `evidence`, закрытие
файла при раннем выходе и исключении, неизменность исходной сдачи и
подключение анализатора только через реестр.

## 3. Команды проверки

```bash
uv sync
uv run pytest
uv run ruff check .
uv run mypy
```

Ручные сценарии:

```bash
uv run school-lab accept --input submission.json

uv run school-lab import \
  --source data/submissions.jsonl \
  --manifest data/manifest.json

uv run school-lab analyze \
  --source data/submissions.jsonl \
  --assignment data/assignments.json \
  --analyzer length --analyzer template
```

Запуск измерений:

```bash
uv run python scripts/measure_lab1.py
```

## 4. Измерения

### 4.1. Условия

Замеры выполнены скриптом `scripts/measure_lab1.py` на корпусе
`data/submissions.jsonl`. Скрипт не изменяет данные: manifest не записывается,
репозиторий остаётся in-memory.

Среда запуска: Linux 6.2.15, Python 3.10.11 (в среде проверки не было
интерпретатора 3.12; для совместимости использованы шимы `StrEnum` и
`datetime.UTC`). Замер выполнен 10.12.2026 в 18:49 MSK. Код и тесты
рассчитаны на Python 3.12+ и от версии интерпретатора не зависят. Время
указано в миллисекундах, перед серией выполняется прогрев; для каждой строки
таблицы приведены минимум, медиана, 95-й процентиль и максимум по указанному
числу повторов.

### 4.2. Сводные показатели

| Показатель | Значение |
|---|---|
| Сдач в корпусе | 18 |
| Принято при первом импорте | 18 |
| Ошибок при первом импорте | 0 |
| Дубликатов при повторном импорте | 18 |
| Принято при повторном импорте | 0 |
| Отчётов `length` + `template` | 36 |
| Свидетельств `evidence` в отчётах | 86 |
| Виды наблюдений | `rubric_feedback`, `similarity` |
| `config_hash`, режим `ml`, `features-1` | `5182e46245359e581f8430c474acdbc44fd10220f03fb40d257b19e5d0605320` |
| `config_hash`, режим `llm`, `prompt-1` | `72d266030594c460c653626cf8d0061b697984e9b4f51782119f839fd1b15088` |
| `content_hash` первой сдачи | `7608f657e205978dccc55617a6dacfb06295412a294506646f7608e45e720ec0` |
| Тестов в наборе | 171, все пройдены |

### 4.3. Время выполнения

| Сценарий | Повторов | min, мс | медиана, мс | p95, мс | max, мс |
|---|---:|---:|---:|---:|---:|
| `decode_json`, одна запись | 2000 | 0,0070 | 0,0086 | 0,0091 | 0,0348 |
| `parse_submission`, одна запись | 2000 | 0,0078 | 0,0091 | 0,0097 | 0,0217 |
| `submission_hash`, одна сдача | 2000 | 0,0234 | 0,0249 | 0,0281 | 0,0467 |
| `SubmissionService.accept`, одна новая сдача | 1000 | 0,0371 | 0,0384 | 0,0419 | 0,0620 |
| `import_source(InMemorySource)`, 18 сдач | 300 | 1,0780 | 1,1018 | 1,1258 | 1,3309 |
| `import_source(JSONLSource)`, 18 сдач | 300 | 0,9836 | 1,0016 | 1,0712 | 1,6253 |
| `AnalysisService`: `length` + `template`, 18 сдач | 300 | 5,7558 | 5,8658 | 5,9717 | 6,7327 |
| `AnalysisService`: все 5 анализаторов, 18 сдач | 200 | 14,1569 | 14,4732 | 15,2017 | 15,6216 |
| Полный цикл: сборка + импорт + анализ | 150 | 6,8738 | 7,1142 | 7,4965 | 7,6339 |
| CLI `import`, 18 сдач | 50 | 1,8892 | 1,9372 | 2,0553 | 2,3017 |
| CLI `analyze`, 18 сдач × 2 анализатора | 50 | 11,1585 | 11,6964 | 12,3692 | 12,7374 |

### 4.4. Наблюдения

- Разбор одной записи и её валидация занимают около `0,009 мс`; хеширование —
  около `0,025 мс`. В `accept` хеш составляет заметную часть времени, но
  абсолютные значения малы.
- Импорт 18 сдач занимает около `1,0–1,1 мс`, то есть порядка `55–60 мкс` на
  запись. `JSONLSource` немного быстрее `InMemorySource`, потому что не делает
  глубоких копий.
- Анализ 18 сдач двумя анализаторами даёт 36 отчётов примерно за `5,9 мс`
  (`≈0,16 мс` на отчёт). Подключение всех пяти анализаторов увеличивает время
  до `≈14,5 мс` (90 отчётов).
- Полный цикл «сборка приложения + импорт + анализ» укладывается примерно в
  `7,1 мс`. CLI-команды медленнее внутренних вызовов, потому что включают
  разбор аргументов, повторное чтение JSONL, приём сдач и сериализацию
  результата.
- Корпус мал (18 сдач), замеры синхронные и однопоточные; это проверка
  порядка величин, а не оценка производительности промышленной системы.

## 5. Известные ограничения

- `RequirementsAnalyzer` проверяет только подстроку `def solve` и не
  доказывает корректность алгоритма.
- `StubFeedbackAnalyzer` проверяет программную связку, а не качество модели;
  реальные LLM-провайдеры не вызываются.
- `TemplateAnalyzer` выполняет точное сравнение блоков строк; нечёткое
  сходство, AST-анализ и переименование переменных не обнаруживаются.
- Хранилище in-memory; состояние исчезает при завершении процесса.
- Проверка `get` + `add` не атомарна относительно других процессов.
- Runtime-проверка отчёта не защищает от произвольного кода стороннего
  плагина: Python-плагин выполняется с правами процесса.
- Импорт атомарен на уровне одной сдачи, а не всего файла; ошибка строки не
  откатывает уже принятые записи.
- Контракт анализа синхронный; конкурентность, база данных, очередь и
  HTTP-адаптер относятся к следующим работам.
- В режимах `ml`/`llm` возвращается детерминированный базовый результат;
  версии `features-1`/`prompt-1` фиксируют контракт, а не качество модели.
