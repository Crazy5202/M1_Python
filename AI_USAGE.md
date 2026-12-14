# Использование ИИ

## Инструмент и модели

- **Инструмент:** OpenCode coding agent (агентное окружение для работы с репозиторием).
- **Модель:** DeepSeek V4.1 Flash Free (OpenCode).
- **Дополнительная модель:** GLM-5.3-Flash — использовалась в отдельной сессии для ревью результатов по условиям ЛР.

## Лабораторная 1

### Что делал агент

#### Этап A

- Проектирование и создание структуры пакета в `src`-layout (`src/school_lab/`).
- Доменные модели (`models.py`), структурированные ошибки (`errors.py`).
- Разбор JSON и валидация схемы (`parser.py`), канонический JSON и SHA-256 (`hashing.py`).
- Репозиторий (`repository.py`: `Protocol` + in-memory реализация) и сервис приёма с исходами `accepted` / `duplicate` / `conflict` (`service.py`).
- Расширяемые анализаторы (`analysis.py`, `analyzers.py`), импорт корпуса (`importer.py`), manifest (`manifest.py`), конфигурация режимов ML/LLM (`config.py`).
- CLI (`cli.py`, `__main__.py`) и публичный фасад пакета (`__init__.py`).
- Настройка `pyproject.toml` (сборка, точка входа, pytest/mypy/ruff), тесты (`tests/`), наполнение `data/` и документация в `README.md`.

#### Этап Б

- Черновик контракта `AnalysisReport` / `Finding` / `Evidence` и функции
  `validate_report` по материалам ноутбука.
- Черновик `LengthAnalyzer`, `TemplateAnalyzer`, `DeclarationAnalyzer`,
  `RequirementsAnalyzer` и `StubFeedbackAnalyzer`.
- Черновик `InMemorySource` и `JSONLSource`, реестра фабрик и
  `AnalysisService`.
- Черновик контрактных тестов источников, анализаторов и отчёта, а также
  интеграционного сценария.
- Редактирование `README.md` и общего отчёта по этапам A и B
  (`reports/lab_1_report.md`).

### Что выполнено самостоятельно

- Конфигурация агентного окружения: `ai-bwrap` с ограничением агента через `bubblewrap`, подключение к внешнему API, настройка разрешений, подключение MCP-сервера для получения информации о документации.
- Конфигурация виртуального окружения (Python 3.12, `uv`, установка пакета и dev-зависимостей).
- Тестовый запуск.

### Ограничения

- `ai_declaration` является самоотчётом студента и не используется как
  обучающая метка происхождения текста.
- `RequirementsAnalyzer` проверяет только наличие подстроки `def solve`;
  это не проверка корректности алгоритма.
- `StubFeedbackAnalyzer` проверяет программную связку, а не качество модели.
- Отчёты и тесты описывают синхронную in-memory основу ЛР 1; конкурентность,
  база данных и реальные вызовы модели относятся к следующим работам.

## Лабораторная 2

### Что делал агент

#### Этап А

- Черновик моделей `CorpusRecord`, `PairLabel`, `PairScore`, `PairEvidence`;
  `CorpusRecord` оборачивает `Submission` ЛР 1, не меняя её схему.
- Детерминированный скрипт `scripts/build_lab2_corpus.py` и данные в
  `data/lab2/`: 41 сдача, 16 семейств, 169 пар, разбиение по семействам.
- `features.py` — токенизация `tokenize`, 3-граммы и исключение окон,
  пересекающихся с разрешённым шаблоном.
- `similarity.py` (Jaccard и evidence), `tfidf.py` (`TinyTfidf` на stdlib),
  `retrieval.py` (eligibility, postings, top-k).
- `evaluation.py` — split по `family_id`, порог на validation, метрики с
  abstention и диагностика ошибок.
- `lab2_feedback.py` — контракт ответа по рубрике с проверкой точных цитат и
  детерминированная заглушка.
- Подкоманды CLI `compare`, `evaluate`, `feedback`; отдельный скрипт замеров
  `scripts/measure_lab2.py` и артефакты в `reports/lab2/`.
- Тесты `tests/test_lab2_*.py`, обновление `README.md` и отчёт
  `reports/lab_2_report.md`.

#### Этап Б

- `lab2_ml.py` — признаки пары (`token_jaccard`, `tfidf_cosine`,
  `length_ratio`, `token_overlap`, наличие шаблона, флаги отсутствия данных) и
  `StandardScaler` + `LogisticRegression`; обучение только на train-парах.
- `lab2_mlflow.py` — локальный file-store `reports/lab2/mlruns`: теги хешей,
  параметры, метрики `validation.*` / `test.*` и артефакты прогона.
- `lab2_diagnostics.py` и подкоманда `diagnose` — контрольные случаи: копия,
  форматирование, переименование, независимое решение, общий шаблон, пустой и
  некорректный исходник, self-match и повторная версия.
- `evaluation.error_examples` расширен evidence (общие 3-граммы с диапазонами
  строк), диапазонами шаблона и числом token-признаков; добавлена разбивка
  метрик по семействам.
- В `evaluate` добавлены ML-ветка, ablation `include_template`, флаги
  `--without-ml` / `--mlflow` и параметры MLflow; в `measure_lab2.py` —
  `cProfile`, `--profile-output` и отдельные замеры пиковой памяти чтения и
  индекса.
- Тесты `tests/test_lab2_ml.py`, `test_lab2_mlflow.py`,
  `test_lab2_diagnostics.py`, `test_lab2_acceptance.py`; дополнены проверки
  невалидного вывода модели.
- Обновлены `README.md`, `AI_USAGE.md` и `reports/lab_2_report.md`.

### Что выполнено самостоятельно

- Архитектурные решения по встраиванию фукционала ЛР 2 в существующий функционал ЛР 1.
- Обзор результатов выполнения, корректирование бенчмаркинга.
- Конфигурация optional-группы `ml` (`uv sync --extra ml`).

### Ограничения

- Корпус синтетический; TF-IDF и ML обучаются только на train.
- Малый test-набор (11 пар): различия методов не претендуют на статистическую
  значимость.
- ML-гиперпараметры не подбирались под test; результат логистической
  регрессии — честный baseline, а не оптимум.
- MLflow-логирование проверено на реальном пакете и на fake-модуле в тестах;
  MLflow-сервер не поднимался (используется file-store).
- Реальные внешние LLM не вызываются; LLM-ветка проверяется локальной
  заглушкой.
- Замеры выполняет `scripts/measure_lab2.py`; время и память измеряются
  отдельно, `tracemalloc` не заменяет измерение полного RSS.

## Лабораторная 3

### Этап А

#### Что делал агент

- Модель задания `jobs.py`: `AnalysisJob` с `job_id`, `submission_id`,
  `submission_hash`, `analyzer_id`, `config_hash`, `status`, `attempt_no`,
  временными метками и полями batch; проверяемые переходы статусов;
  отдельные коды ошибок задания.
- `executor.py` — `ExecutionConfig` с `concurrency_limit`, `queue_limit`,
  `timeout_s`, `batch_size`, `model_concurrency_limit`, `fail_fast` и
  `Executor` над `ThreadPoolExecutor` / `ProcessPoolExecutor`.
- `job_manager.py` — разделение постановки и выполнения, ограниченная
  очередь с явным `queue_full`, семафор конкуренции, `asyncio.timeout`,
  отмена до старта и во время, `collect-errors`/`fail-fast`, корректная
  остановка пула.
- `worker.py` — импортируемая точка входа для пула процессов (реестр
  собирается внутри воркера).
- `ai.py` — `LimitedModelAdapter` с лимитом конкурентных обращений и
  фиксированным `BatchConfig`; типизированные ошибки `model_timeout`,
  `model_unavailable`, `invalid_model_response`.
- `application.py` — `build_registry(model=...)` и
  `build_registry_with_limits`; `analysis_service.py` — выделенная
  `analyze_with_registry`; `cli.py` — флаги `analyze` (`--executor`,
  `--concurrency`, `--queue-limit`, `--timeout`, `--batch-size`,
  `--model-concurrency`, `--fail-fast`, `--show-jobs`).
- `scripts/measure_lab3.py` и `lab3_bench.py` — сравнение потоков и
  процессов на реальной, CPU-bound и I/O-bound нагрузке; артефакт
  `reports/lab3/benchmark.json`.
- Тесты `tests/test_lab3_*.py` и управляемые адаптеры
  `tests/lab3_helpers.py`; отчёт `reports/lab_3_report.md`, обновления
  `README.md` и `pyproject.toml` (`pytest-asyncio`).

#### Что выполнено самостоятельно

- Решение оставить доменную модель синхронной и вынести конкурентность в
  менеджер заданий.
- Выбор политики ошибок по умолчанию (`collect-errors`) и формы вывода CLI.
- Интерпретация замеров и выбор `thread` исполнителем по умолчанию при
  доступном `process`.
- Проверка прогонов, чтение отчёта и корректировка формулировок.

### Этап Б: durable-состояние и HTTP API

#### Что делал агент

- `src/school_lab/job_store.py` — порт `JobStore`, `InMemoryJobStore`,
  `IdempotencyPayload`, `RecoveryReport`; перевод `JobManager` на порт без
  изменения семантики этапа А.
- `src/school_lab/sqlite_store.py` — схема, триггеры неизменности сдачи и
  «нет успеха без отчёта», транзакция «отчёт + статус», `recover()`.
- `src/school_lab/report_io.py`, `job_io.py` — round-trip отчёта и
  документов сдачи.
- `src/school_lab/lab3_auth.py`, `lab3_service.py`, `lab3_api.py` — токены,
  правила доступа, пять маршрутов, маскировка внутренних ошибок.
- `job_manager.run_forever`/`wake`, подкоманды `init-db`, `add-user`,
  `serve`, скрипт `scripts/measure_lab3b.py`.
- Тесты `tests/test_lab3b_*.py`, помощники `tests/lab3b_helpers.py`
  (`GateAnalyzer`, `BlockingAnalyzer`), артефакт
  `reports/lab3/benchmark_b.json`.

#### Что выполнено самостоятельно

- Выбор варианта durable-слоя: порт `JobStore` вместо параллельного слоя, чтобы
  жизненный цикл задания и коды ошибок существовали в одном месте.
- Скрытие объектов: чужой и несуществующий объект неотличимы (404).
- Replay отвечает 200 с `replayed=true`, первая постановка — 202.
- `Idempotency-Key` и `analyzer_id` обязательны; отменять может только
  владелец работы.
- Маскировка текста непредвиденных ошибок до имени типа, чтобы сообщение
  провайдера модели не попало в ответ.
- Интерпретация замеров sequential/concurrent и вывод о выигрыше на
  I/O-bound нагрузке.

## Лабораторная 4

### Этап А: отказы и восстановление

#### Что сделал агент

- `src/school_lab/retry.py` — `ErrorClass`, `classify_error`, `RetryPolicy`
  с backoff, jitter и внедряемыми `rng`/`clock`.
- `src/school_lab/jobs.py` — `JobAttempt`, проекция попытки в `AnalysisJob`,
  `attempt_is_terminal`/`job_is_terminal`, новые коды ошибок.
- `src/school_lab/job_store.py` и `sqlite_store.py` — порт и SQLite-схема v2:
  `job_attempts`, двухфазные `save_report`/`confirm_attempt`, частичный
  уникальный индекс канонического отчёта, `not_before`, `recover()` по
  сохранённому отчёту, `SchemaVersionError`.
- `src/school_lab/job_manager.py` — двухфазное выполнение, повтор transient
  ошибок, `FaultHook` для точек `after_compute`/`after_save`, запись журналов.
- `src/school_lab/observability.py` и `artifacts.py` — JSON-журнал по
  allowlist и проверка схемы/свежести ML-артефакта.
- `src/school_lab/ai.py` — `InputTooLong`, `InvalidEvidence`, критерии
  `satisfied/not_satisfied/insufficient_evidence`, доверенная рубрика и защита
  от prompt injection.
- CLI/API: `summary`, `init-db --reset`, флаги retry, `correlation_id`,
  `GET /stats`, `attempts` и `is_canonical` в ответах.
- Тесты `tests/test_lab4_*.py`, помощники `tests/lab4_helpers.py`, обновление
  тестов ЛР 3 под модель «одна линия — один job».

#### Доработка после проверки (агент)

- `src/school_lab/application.py` — `CheckedArtifactAnalyzer` оборачивает
  анализатор и перед вызовом проверяет манифест артефакта; `build_registry`,
  `build_registry_with_limits` и `build_application` принимают `settings` и
  `artifacts`. Теперь `feature_schema_mismatch` и `stale_artifact` возникают в
  конвейере, а не только в юнит-тестах.
- `src/school_lab/artifacts.py` — `check_from_settings` и протокол
  `ArtifactManifestSource`; проверка берёт `feature_schema_version` и
  `artifact_max_age_days` из `Settings`.
- `src/school_lab/ai.py` — `RequirementsAnalyzer(max_chars=...)`; пустой
  `criteria` в ответе модели теперь даёт `review_required=true`
  («рубрика не проверена»). `build_registry` передаёт `Settings.input_max_chars`
  в `requirements` и `stub-feedback`.
- `src/school_lab/cli.py` — подкоманда `recover` (вызывает
  `SqliteJobStore.recover` с retry-политикой и печатает `RecoveryReport`) и
  флаг `--retry-interrupted` в `analyze`/`recover`.
- Тесты `tests/test_lab4_pipeline_checks.py` (лимит входа и проверка артефакта
  в конвейере) и `tests/test_lab4_cli_recover.py` (команда `recover` и флаг);
  исправлены `test_missing_criteria_makes_review_required` и мёртвый ассерт.

#### Что выполнено самостоятельно

- Выбор варианта представления попыток: устойчивый `job_id` по линии анализа
  и отдельная таблица `job_attempts`.
- Решение о каноническом отчёте на линии
  `(submission_id, analyzer_id, config_hash)`.
- Отказ от fallback на локальный baseline в пользу `review_required` и
  диагностического `processing_error`.
- Отказ от миграции v1→v2: старая БД отвергается понятной ошибкой.
- Политика повторов по умолчанию: только недоступность/тайм-аут модели, три
  попытки; тайм-аут задания, внутренняя ошибка и прерывание — по флагам
  (`--retry-interrupted` доступен в `analyze` и `recover`).
- Восстановление незавершённых попыток вынесено в CLI-команду `recover`, чтобы
  требование «после перезапуска обнаружьте попытку» выполнялось и без HTTP API.
- Проверка сценариев остановки, чтение отчёта и корректировка формулировок.

### Ограничения

- Реальные LLM не вызываются: модельный слой проверяется детерминированной
  заглушкой и fake-адаптерами с управляемыми ошибками.
- Синхронный адаптер нельзя прервать посреди вызова; тайм-аут и отмена
  освобождают управляющее задание, но рабочий поток/процесс дорабатывает
  вызов.
- Процессный исполнитель не наследует monkeypatch основного процесса.
- SQLite — один писатель; многопроцессный запуск API не поддерживается.
- В модели ЛР 4 задание — линия анализа, поэтому несколько заданий одного
  анализатора требуют разных сдач; повтор одной сдачи даёт новую попытку того
  же `job_id`. Это заметно поменяло тесты ЛР 3 (`submission_variant`).
- Fallback на локальный baseline не реализован: окончательный сбой требует
  ручного разбора в соответствии с выбранным вариантом приёмки.
- Проверка артефакта включается только при явной передаче манифеста в
  `build_registry(artifacts=...)`: реестр по умолчанию (`artifacts=None`)
  артефакт не проверяет, потому что реального обученного артефакта в этапе А нет.
- `tracemalloc` показывает память Python-объектов, а не полный RSS.

### Этап Б: релиз и ручной разбор

#### Что сделал агент

- `src/school_lab/decisions.py` — `TeacherDecision` и `InvalidDecision`
  отдельно от `AnalysisReport`; `policy_violation` требует непустой
  `rationale`, `public_view()` отдаёт студенту только `outcome` и
  `student_feedback`.
- `src/school_lab/sqlite_store.py` — схема `v3`: таблица `teacher_decisions`,
  триггеры `teacher_decisions_no_update`/`_no_delete`, `CHECK` на outcome и
  `rationale`; методы `save_decision`, `decision`, `decisions_for_report`,
  `latest_decision`, `decisions_for_submission`, `report_meta`.
- `src/school_lab/job_store.py` — те же методы в порту и `InMemoryJobStore`.
- `src/school_lab/lab3_service.py` и `lab3_api.py` — `decide`/`decisions`,
  маршруты `POST/GET /reports/{id}/decisions`, публичная часть решения в
  `GET /submissions/{id}/reports`, `extra="forbid"` для тела.
- `src/school_lab/cli.py` — подкоманды `decide` и `decisions` (ядро-сценарий).
- `src/school_lab/config.py` — `ModelProvider`, `model_url`, `model_name`,
  `model_timeout_s`, `model_api_key_env` (только имя переменной),
  `Settings.provenance()`.
- `src/school_lab/ai.py` — `HttpModelAdapter` на stdlib `urllib`: проверка
  размера, разбор OpenAI-конверта, ошибки `ModelUnavailable`/
  `InvalidModelResponse`.
- `src/school_lab/application.py` — `build_model_adapter(settings)`: stub по
  умолчанию, http по конфигурации.
- `scripts/demo_lab4b.py` — демонстрационный сценарий и трейс;
  `scripts/build_lab4_release.py` — фиксация релиза;
  `scripts/compare_lab2_regression.py` — сравнение с ЛР 2.
- `Dockerfile`, `compose.yaml`, `docker/entrypoint.sh`, `.dockerignore` —
  релиз: API, SQLite-том, локальный MLflow, профиль `release`.
- Тесты `tests/test_lab4b_*.py` и обновление `tests/test_lab4_schema.py` под
  схему `v3`; README и отчёт ЛР 4 дополнены этапом Б.

#### Доработка после оценки (агент)

- `src/school_lab/retry.py` — `retries_enabled` и `exhausts_retries`:
  повторяемый код, исчерпавший `max_attempts`, даёт итоговый код
  `retry_exhausted`; постоянные коды бюджет не исчерпывают.
- `src/school_lab/job_manager.py` — `_fail` выставляет `retry_exhausted`,
  пишет отдельное журнальное событие `retry_exhausted`, а диагностический
  отчёт сохраняет фактическую причину в `processing_error` и флаг
  `retry_exhausted`; `recover()` в обоих хранилищах закрывает прерванную
  попытку кодом `retry_exhausted`, если `retry_interrupted` включён, но лимит
  уже достигнут.
- `scripts/measure_lab4.py` — замеры `recover()` на 25/100/200 попытках,
  реального ожидания backoff и стоимости двухфазной записи; результат —
  `reports/lab4/benchmark.json`, таблицы добавлены в §12.6 отчёта.
- Тесты: `test_retry_exhausted_keeps_diagnostic_reports` обновлён под новый
  итоговый код, добавлены проверки `exhausts_retries` и исчерпания при
  восстановлении; README и отчёт приведены в соответствие (схема `v3`,
  `--extra api`, реальный `submission_id` демо-сценария).

#### Что выполнено самостоятельно

- Решение о том, что `rationale` остаётся внутренним обоснованием, а студент
  получает отдельное поле `student_feedback` (публичная часть).
- Выбор append-only истории решений вместо `UNIQUE(report_id)`.
- Решение не менять заданную схему полей задания, а расширить её только
  публичным `student_feedback`.
- Отказ от сетевого провайдера по умолчанию: релиз обязан работать в stub.
- Порог регрессии `f1_defined` (`0.02`) и принцип «ML-часть помечается
  `unavailable`, а не имитируется».
- Формулировки ограничений: масштаб, модель доступа, отсутствие исполнения
  кода и границы выводов анализатора.

#### Ограничения этапа Б

- Внешний провайдер проверяется тестами на подменённом `urlopen`, без реальной
  сети и реальных ключей.
- MLflow и `scikit-learn` — optional-зависимости: в окружении без них
  соответствующие шаги и тесты помечаются `unavailable`/`skipped`.
- Docker-образ не собирался в этом окружении: `compose.yaml` проверен
  `docker compose config`; сборка требует доступного Docker-демона.
- Аудит действий преподавателя и административная роль не реализованы.

