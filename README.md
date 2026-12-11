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

src/school_lab/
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

tests/                unit, контрактные и интеграционные тесты
scripts/build_lab2_corpus.py  детерминированная сборка корпуса ЛР 2
scripts/measure_lab1.py       замеры времени ЛР 1
scripts/measure_lab2.py       замеры времени и памяти ЛР 2
reports/lab_1_report.md       отчёт по этапам A и B
reports/lab_2_report.md       отчёт по ЛР 2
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
