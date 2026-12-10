# Лабораторная 1A — приём работ и расширяемые анализаторы

Основа системы онлайн-школы: приём студенческих сдач, строгая валидация,
неизменяемые версии работ, in-memory репозиторий и сменные анализаторы.

## Требования

[uv](https://docs.astral.sh/uv/) или другой схожий пакетный менеджер

## Конфигурация виртуального окружения

```bash
uv venv
source .venv/bin/activate
uv sync
```

`uv sync` создаёт `.venv`, устанавливает пакет `school-lab` из `src/`
и development-группу: `pytest`, `mypy`, `ruff`.

## Запуск тестов и проверок

```bash
uv run pytest
uv run ruff check .
uv run mypy
```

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

Запустить базовые анализаторы:

```bash
uv run school-lab analyze \
  --source data/submissions.jsonl \
  --assignment data/assignments.json \
  --mode ml
```

Альтернативный запуск через модуль:

```bash
uv run python -m school_lab --help
```

## Структура

```text
data/
  submissions.jsonl          корректный корпус
  invalid_submissions.jsonl  ошибочные записи
  assignments.json            задания и разрешённые шаблоны
  manifest.json               идентификаторы, хеши, версия обработки

src/school_lab/
  errors.py       структурированные ошибки
  models.py       доменные модели
  parser.py       JSON-разбор и валидация схемы
  hashing.py      канонический JSON и SHA-256
  repository.py   Protocol и in-memory репозиторий
  service.py      приём: accepted / duplicate / conflict
  config.py       режимы ML / LLM
  analysis.py     контракт анализаторов и отчёт
  analyzers.py    подсчёт строк и сравнение с шаблоном
  manifest.py     построение и чтение manifest
  importer.py     импорт JSONL с продолжением после ошибок
  cli.py          командная строка

tests/            поведенческие и контрактные тесты
```

## Правила

- Код сдачи не исполняется: анализаторы работают с ним как с текстом.
- Повторный `submission_id` с тем же хешем возвращает `duplicate`.
- Повторный `submission_id` с другим содержимым даёт `conflict`.
- Новая версия работы получает новый `submission_id`.
- Ошибка одной строки JSONL не останавливает импорт остальных строк.
- `ai_declaration` не используется как метка происхождения текста.
