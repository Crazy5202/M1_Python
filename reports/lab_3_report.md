# Отчёт по лабораторной работе 3

## «Конкурентная обработка и состояние системы» — этап А, ограниченный исполнитель

Реализован ограниченный исполнитель поверх результатов ЛР 1–2. Синхронный
`Analyzer` и `AnalysisService` не изменены: конкурентность и управление
заданиями находятся снаружи, поэтому проектная модель не обязана становиться
async. Все лимиты, тайм-ауты, отмена и политика ошибок закрыты тестами, а
выбор потоков или процессов подтверждён измерениями
(`reports/lab3/benchmark.json`).

## 1. Что добавлено

```mermaid
flowchart TB
    subgraph CLI["CLI"]
        ANALYZE["school-lab analyze<br/>--concurrency --queue-limit<br/>--timeout --executor --show-jobs"]
    end

    subgraph MANAGER["JobManager (asyncio)"]
        SUBMIT["submit / submit_many<br/>queue_limit"]
        QUEUE[("pending jobs")]
        GATE["Semaphore<br/>concurrency_limit"]
        TIME["asyncio.timeout<br/>timeout_s"]
        CANCEL["cancel / shutdown"]
    end

    subgraph EXEC["Executor"]
        THREAD["ThreadPoolExecutor"]
        PROCESS["ProcessPoolExecutor"]
    end

    subgraph DOMAIN["Синхронный домен ЛР 1"]
        SERVICE["AnalysisService"]
        REG["AnalyzerRegistry"]
        REPORT["AnalysisReport + validate_report"]
    end

    SUBMIT --> QUEUE --> GATE --> TIME --> THREAD
    GATE --> PROCESS
    THREAD --> SERVICE
    PROCESS --> REG
    SERVICE --> REG --> REPORT
    CANCEL --> QUEUE
    CLI --> MANAGER
```

Новые модули:

| Модуль | Назначение |
|---|---|
| `src/school_lab/jobs.py` | `AnalysisJob`, `JobSpec`, `JobRequest`, статусы, коды ошибок, переходы |
| `src/school_lab/executor.py` | `ExecutionConfig`, `Executor` над потоками и процессами |
| `src/school_lab/job_manager.py` | очередь, лимиты, тайм-ауты, отмена, `collect-errors`/`fail-fast` |
| `src/school_lab/worker.py` | синхронная точка входа анализатора для пула процессов |
| `src/school_lab/lab3_bench.py` | синтетические CPU- и I/O-анализаторы для замеров |
| `tests/lab3_helpers.py` | управляемые адаптеры: задержка, ошибка, зависание, счётчики |

Изменены: `ai.py` (`LimitedModelAdapter`, `BatchConfig`, типизированные
ошибки модели), `application.py` (`build_registry(model=...)`,
`build_registry_with_limits`), `analysis_service.py` (выделена
`analyze_with_registry`), `cli.py` (флаги `analyze`), `__init__.py`
(публичный экспорт), `pyproject.toml` (`pytest-asyncio`), README и AI_USAGE.

## 2. Модель задания

`AnalysisJob` содержит `job_id`, `submission_id`, `submission_hash`,
`analyzer_id`, `config_hash`, `status`, `attempt_no`, `created_at`,
`started_at`, `finished_at`, `batch_id`, `batch_size`, `error_code`,
`error_message`. Дата-класс заморожен, изменения идут через
`transition(status)`, который проверяет допустимость перехода
(`queued → running → succeeded | failed | timed_out | cancelled`,
`queued → cancelled | rejected`).

`config_hash` — это `AnalysisContext.config_hash()` из ЛР 1: контракт
идентичности анализа не менялся. Параметры исполнения (`concurrency_limit`,
`queue_limit`, `timeout_s`, `executor`, `batch_size`,
`model_concurrency_limit`, `fail_fast`) описаны отдельным
`ExecutionConfig` с собственным `config_hash()`, который печатается в
`--show-jobs` и не смешивается с хешем отчёта.

Постановка и выполнение разделены: `submit` только регистрирует задание,
`run_pending` его исполняет. `attempt_no` в этапе А всегда `1`; повторы
временных ошибок появятся в ЛР 4.

## 3. Очередь, лимиты, тайм-ауты, отмена

- **Очередь.** `queue_limit` проверяется при постановке. Переполнение даёт
  `JobQueueFull` с кодом `queue_full`, задание не создаётся, отказ
  сохраняется в `rejected()`. Сдача уже принята в репозиторий до постановки
  и остаётся в нём — это проверяет отдельный тест.
- **Обратное давление.** CLI использует `run_stream`: источник заданий
  ленивый, постановка и выполнение переплетены, окно «в полёте» ограничено
  `concurrency_limit + queue_limit`. Корпус больше лимита не отклоняется
  целиком, а обрабатывается порциями; `max_in_flight` в `--show-jobs`
  подтверждает границу. Прямой `submit` сверх лимита всё равно даёт
  `queue_full`.
- **Конкуренция.** `Semaphore(concurrency_limit)` ограничивает число
  одновременно работающих заданий. Тестовый анализатор со счётчиком
  подтверждает `max_active <= concurrency_limit` и фактическое достижение
  лимита при достаточной нагрузке.
- **Тайм-аут.** Каждое задание обёрнуто `asyncio.timeout(timeout_s)`.
  Истечение даёт `timed_out` и `job_timeout`, остальные задания продолжают
  работу.
- **Отмена.** `cancel(job_id)` для ожидающего задания сразу ставит
  `cancelled`; для запущенного вызывает `task.cancel()`. В обработчике
  `CancelledError` фиксируется статус и исключение **пробрасывается
  дальше**, а не глотается. Тест отменяет внешнюю задачу `run_pending` и
  проверяет, что `CancelledError` доходит до вызывающего кода.
- **Остановка.** `shutdown()` отменяет ожидающие задания и
  `shutdown(wait=True, cancel_futures=True)`. `ashutdown()` дополнительно
  отменяет управляемые задачи и дожидается их. Тесты проверяют, что после
  остановки нет заданий в `queued`/`running` и пул освобождён.

Политика ошибок по умолчанию — **`collect-errors`**: сбой одного задания не
теряет остальные результаты, успешные отчёты сохраняются. `fail_fast=True`
(`--fail-fast`) прекращает прогон на первой ошибке. Обе политики
документированы в README.

## 4. Исполнители

`Executor` создаёт `ThreadPoolExecutor` или `ProcessPoolExecutor` с
`max_workers = concurrency_limit` и ждёт результат через
`asyncio.wrap_future`, поэтому CPU-анализ не блокирует event loop.

- **Потоки** используют переданный реестр и подходят для адаптеров с
  внешними вызовами (сон, сеть, локальная заглушка).
- **Процессы** получают реестр, собранный внутри воркера. Фабрика реестра
  передаётся строкой `модуль:функция`, что сериализуется и не требует
  pickle для лямбд и замыканий.

Ограничение, о котором нужно помнить: синхронный адаптер нельзя прервать
извне посреди вызова — тайм-аут и отмена освобождают управляющее задание,
но рабочий поток/процесс дорабатывает свой вызов сам. Для CPU-цикла это
означает, что процесс продолжает считать после отмены, пока не завершится.
Реальное прерывание внешнего вызова потребует адаптера с собственным
тайм-аутом, что выходит за этап А.

## 5. Модельный адаптер и batch

`LimitedModelAdapter` оборачивает любой `ModelAdapter` и ограничивает
конкурентные обращения через `BoundedSemaphore`; снаружи остаётся тот же
`generate(payload)`. Поэтому замена заглушки на настоящий адаптер не
меняет управление заданием.

- `BatchConfig(batch_size, model_concurrency_limit)` фиксирует конфигурацию
  пакета; `config_hash()` входит в параметры исполнения, а `batch_id` и
  `batch_size` записываются в задание при постановке — для `submit`, а не
  только для `submit_many`.
- Коды различаются: `TimeoutError` → `model_timeout`, `ConnectionError`
  или `ModelUnavailable` → `model_unavailable`, невалидный ответ
  (`InvalidModelResponse`, подкласс `AnalysisFailure`) →
  `invalid_model_response`, прочие ошибки анализатора → `analysis_error`.
- Задания группируются по `batch_id` (`<submission_id>:batch-N`) по
  `batch_size` последовательных заданий одной сдачи; внутри пакета модельные
  вызовы идут последовательно, пакеты ограничены `model_concurrency_limit`.

## 6. CLI

`analyze` расширен флагами; формат вывода по умолчанию не изменился —
JSON-массив отчётов в порядке источник × анализаторы, поэтому тесты ЛР 1
проходят без правок.

| Флаг | По умолчанию |
|---|---|
| `--executor {thread,process}` | `thread` |
| `--concurrency` | `4` |
| `--queue-limit` | `64` |
| `--timeout` | `30` |
| `--batch-size` | `1` |
| `--model-concurrency` | `4` |
| `--fail-fast` | выключен |
| `--show-jobs` | выключен |

`--show-jobs` добавляет объект с `reports`, `jobs`, `rejected`, `counts`,
`execution_config`, `execution_config_hash` и `max_in_flight`. Код возврата:
`0` — все задания успешны; `1` — есть ошибки, тайм-ауты, отмены или отказы;
`2` — конфигурационная ошибка argparse.

## 7. Замеры: потоки против процессов

Команда:

```bash
uv run python scripts/measure_lab3.py \
  --output reports/lab3/benchmark.json
```

Окружение: Python 3.15.2, x86_64, `concurrency=4`, 12 сдач, по 3 повтора,
медиана. Нагрузки: `real` (`length` + `template`), `cpu` (чистый
Python-цикл), `sleep` (имитация внешнего вызова). Время включает старт пула,
поэтому у процессов первый прогон дороже.

| Нагрузка | Потоки, с | Процессы, с | Отношение поток/процесс | Лаг loop, потоки | Лаг loop, процессы |
|---|---:|---:|---:|---:|---:|
| `real` (24 задания) | 0.0245 | 0.0238 | 1.03 | 10.6 мс | 11.9 мс |
| `cpu` (12 заданий) | 5.0418 | 0.1160 | **43.46** | 472.5 мс | 12.1 мс |
| `sleep` (12 заданий) | 0.0780 | 0.0859 | 0.91 | 10.3 мс | 15.8 мс |

Пик `tracemalloc` на установившихся прогонах — 0.06–0.21 МБ; первый
прогон процесса поднимается до 0.57 МБ из-за старта пула. Процессы
ожидаемо чуть дороже по памяти из-за копии интерпретатора, но в этих
размерах разница незначима.

**Вывод и выбор по умолчанию.**

- На CPU-bound нагрузке потоки проигрывают в десятки раз (GIL), а лаг
  event loop достигает сотен миллисекунд. Здесь нужны процессы.
- На реальных коротких анализаторах ЛР 1 время почти одинаковое, но
  процессный пул добавляет стоимость старта и сериализации.
- На I/O-bound нагрузке потоки выигрывают: нет затрат на старт процессов.

Поэтому **по умолчанию выбран `thread`**: реальные анализаторы ЛР 1
короткие и часто I/O-подобные, а процессный пул дороже в запуске. Процессы
доступны флагом `--executor process` и рекомендуются для тяжёлого
CPU-анализа. Это осознанный компромисс, а не утверждение, что потоки
универсально быстрее.

## 8. Тесты

Добавлено 60 тестов; всего в наборе 291 (все проходят).

| Файл | Что проверяет |
|---|---|
| `tests/test_lab3_jobs.py` | поля задания, хеши, `attempt_no`, переходы, ошибки, сериализация |
| `tests/test_lab3_limits.py` | `concurrency_limit` по счётчику, предсказуемый `queue_full`, сохранение сдачи, batch, обратное давление `run_stream`, fail-fast и падение источника, конфигурация |
| `tests/test_lab3_timeout_cancel.py` | тайм-аут → `timed_out`, изоляция тайм-аута, отмена до старта и во время, проброс `CancelledError`, `shutdown` без активных задач |
| `tests/test_lab3_model.py` | лимит обращений к модели, `batch_size`, различие кодов `model_timeout`/`model_unavailable`/`invalid_model_response`, одинаковое управление для stub и реального адаптера, `collect-errors`/`fail-fast` |
| `tests/test_lab3_executor.py` | thread/process на реальном реестре, одинаковые наблюдения, отсутствие блокировки event loop |
| `tests/test_lab3_cli.py` | совместимость вывода, `--show-jobs`, процессный исполнитель, граница окна очереди, `--fail-fast` |

Ключевые тестовые адаптеры (`tests/lab3_helpers.py`) умеют управляемо
задерживаться, возвращать ошибку и зависать — это прямое требование
задания.

## 9. Соответствие приёмке

| Требование этапа А | Как закрыто | Проверка |
|---|---|---|
| `AnalysisJob` со всеми полями | `jobs.py`, `AnalysisJob.to_dict()` | `test_lab3_jobs.py` |
| Постановка отделена от выполнения | `submit` vs `run_pending` | `test_lab3_limits.py`, `test_lab3_cli.py` |
| Медленный адаптер: задержка, ошибка, зависание | `SlowAnalyzer`, `SlowModel` | все тесты ЛР 3 |
| `concurrency_limit` соблюдается | семафор + счётчик | `test_concurrency_limit_is_enforced` |
| Очередь не растёт без ограничения | `queue_limit` + `JobQueueFull`, окно `run_stream` | `test_queue_limit_rejects_explicitly`, `test_run_stream_*` |
| Отказ не удаляет сдачу | заказ до постановки, отказ отдельно | `test_rejected_submission_stays_in_repository` |
| Тайм-аут задания | `asyncio.timeout` → `timed_out` | `test_timeout_marks_job_timed_out` |
| Отмена до старта и во время | `cancel()` + `task.cancel()` | `test_cancel_*` |
| `CancelledError` не проглатывается | `raise` в обработчике | `test_cancelled_error_is_not_swallowed_by_manager` |
| CPU-анализ не блокирует loop | executor + тест лага | `test_event_loop_is_not_blocked_by_cpu_analysis` |
| Выбор потоков/процессов обоснован | замеры и таблица | `reports/lab3/benchmark.json`, раздел 7 |
| Лимит обращений к модели | `LimitedModelAdapter` | `test_limited_adapter_limits_parallel_model_calls` |
| Batch фиксирован | `BatchConfig`, `batch_id`, `batch_size` | `test_batch_configuration_is_fixed_on_jobs` |
| Разные коды timeout/недоступность/невалидный ответ | `JobErrorCode` | `test_lab3_model.py` |
| Замена stub не меняет управление | общий `ModelAdapter` | `test_stub_and_real_adapter_share_job_control` |
| После остановки нет задач | `shutdown`/`ashutdown` | `test_shutdown_*` |
| Один провал не теряет остальные | `collect-errors` по умолчанию | `test_collect_errors_keeps_successful_results` |
| Политика fail-fast документирована | README + `--fail-fast` | `test_fail_fast_propagates_failure` |

## 10. Ограничения

- Реальные LLM не вызываются: используется детерминированная заглушка и
  fake-адаптеры с управляемыми ошибками.
- Синхронный адаптер нельзя прервать посреди вызова; отмена освобождает
  управляющее задание, но рабочий поток/процесс дорабатывает вызов.
- Процессный исполнитель не видит monkeypatch и изменяемое состояние
  основного процесса: реестр собирается в воркере заново.
- `tracemalloc` показывает память Python-объектов, а не полный RSS.
- Повторы временных ошибок (`attempt_no > 1`) и восстановление состояния
  после перезапуска — предмет ЛР 4.

## 11. Проверки

```bash
uv sync --extra ml
uv run pytest                 # 291 passed
uv run ruff check .           # All checks passed
uv run mypy                   # Success: no issues found in 37 source files
uv run python scripts/measure_lab3.py --output reports/lab3/benchmark.json
uv run school-lab analyze --source data/submissions.jsonl \
  --assignment data/assignments.json \
  --concurrency 4 --queue-limit 16 --timeout 5 --executor thread --show-jobs
```
