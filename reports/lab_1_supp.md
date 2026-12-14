# Дополнение к отчёту по лабораторной работе 1

Отвечает на вопросы по защите.

---

## 1. Дополнительный анализатор полноты AI-декларации без правки центрального сервиса

### 1.1. Идея

`AnalysisService` не знает классов анализаторов: он получает имя, берёт фабрику
из `AnalyzerRegistry` и проверяет отчёт на границе
(`src/school_lab/analysis_service.py`, 38–45). Поэтому новый анализатор — это:

1. класс со свойствами `analyzer_id` / `analyzer_version` и методом
   `analyze(submission, context)`;
2. одна строка `registry.register(...)` в `build_registry()`
   (`src/school_lab/application.py`, 27–37).

`analysis_service.py`, `analysis.py` и `cli.py` при этом не меняются.

### 1.2. Реализация

```python
from school_lab import AnalysisContext, AnalysisReport, Finding, Submission, make_report


class DeclarationCompletenessAnalyzer:
    """Проверяет, что при used=True декларация заполнена непустыми значениями."""

    analyzer_id = "declaration-completeness"
    analyzer_version = "1.0"

    def analyze(
        self,
        submission: Submission,
        context: AnalysisContext,
    ) -> AnalysisReport:
        declaration = submission.ai_declaration
        missing = tuple(
            name
            for name, value in (("tool", declaration.tool), ("purpose", declaration.purpose))
            if value is None or not value.strip()
        )

        if not declaration.used:
            kind, review_required = "rubric_feedback", False
            explanation = "ИИ не заявлен: обязательные поля декларации не требуются."
        elif missing:
            kind, review_required = "processing_error", True
            explanation = "При used=True пусты поля: " + ", ".join(missing) + "."
        else:
            kind, review_required = "rubric_feedback", not declaration.verified_by_student
            explanation = (
                f"Декларация заполнена. Инструмент: {declaration.tool}; "
                f"цель: {declaration.purpose}."
            )

        finding = Finding(kind=kind, score=None, evidence=(), explanation=explanation)
        return make_report(
            submission,
            context,
            self.analyzer_id,
            self.analyzer_version,
            (finding,),
            review_required=review_required,
        )
```

Подключение:

```python
registry.register("declaration-completeness", DeclarationCompletenessAnalyzer)
```

### 1.3. Проверенный результат

```
declaration False
declaration-completeness False
length False
requirements False
stub-feedback True
template False
processing_error | При used=True пусты: tool, purpose. | review: True
('declaration', 'declaration-completeness', 'length', 'requirements', 'stub-feedback', 'template')
```

Первые строки — `run_all` по всем шести зарегистрированным анализаторам для
корректной сдачи `sub-001`: новый анализатор появился в выдаче без правки
`AnalysisService`. Последние две строки — модель с `used=True, tool=None,
purpose=None`: анализатор вернул `processing_error`, `review_required=True`.

### 1.4. Важная оговорка о месте такой проверки

Этот анализатор — **вторая линия защиты, а не основной контроль**. `parser.py`
(191–196) уже отвергает `used=True` с пустыми `tool`/`purpose` ошибкой
`schema_error`, поэтому через `accept`/`import` такая сдача не проходит:

```bash
$ school-lab accept --input decl.json
{"code": "schema_error", "field": "ai_declaration", "message": "Инструмент и цель применения ИИ обязательны"}
$ echo $?
1
```

Строка 11 в `data/invalid_submissions.jsonl` — ровно этот случай. Сценарий
`processing_error` достижим только для `Submission`, собранной в обход парсера
(прямой конструктор, будущий адаптер из БД, тест). Смысл анализатора в том, что
он не ломает инвариант и одинаково ведёт себя с любым источником модели, а также
помечает `review_required` для ручной проверки.

---

## 2. Где выполняется валидация и почему аннотации её не заменяют

### 2.1. Три разных уровня

| Уровень | Где | Что проверяет | Чем отвечает |
|---|---|---|---|
| Разбор и схема сдачи | `parser.py`: `decode_json`, `parse_submission`, `parse_assignment` | валидность JSON, точный набор полей, типы (`type(x) is bool`, `type(x) is int`), непустые идентификаторы, часовой пояс, согласованность декларации | `SubmissionError(code, field, message)` |
| Приём | `service.py`: `accept` / `accept_submission` | повтор `submission_id`: тот же хеш → `duplicate`, другой → `conflict` | `SubmissionError("conflict", ...)` или `Acceptance` |
| Выход плагина | `analysis.py`: `validate_report`; вызов — `analysis_service.py`, 40 | `AnalysisReport` нужного типа, связь с `submission_id` и `submission_hash`, `config_hash`, `review_required: bool`, ISO-время с зоной, `score` — конечное число 0–1 или `None`, диапазоны `evidence` внутри исходного текста | `AnalysisFailure` |

То есть вход валидируется до домена, а результат стороннего кода — на границе
приложения, потому что код анализатора не является доверенным.

### 2.2. Почему аннотации недостаточны

Аннотации — это метаданные для статического анализа; интерпретатор их не
исполняет. Файл с включённым `from __future__ import annotations` хранит их
просто строками:

```
returned: 42
bool is int: True False
annotations are strings: {'r': "'object'", 'return': "'AnalysisReport'"}
```

Функция, объявленная как возвращающая `AnalysisReport`, вернула `42`, и вызов
прошёл без единой ошибки. Практические следствия:

- `-> AnalysisReport` не мешает стороннему анализатору вернуть словарь, `None`
  или объект с чужим `submission_id`; именно поэтому `validate_report`
  проверяет `isinstance` и связь с хешем сдачи.
- `bool` наследуется от `int`, поэтому `score=True` формально «число»; отсюда
  явная проверка `type(value) in (int, float)` и `math.isfinite`.
- аннотация `int` для `evidence.start_line` не запрещает `0` или отрицательное
  значение; отсюда проверка `1 <= start <= end <= len(lines)`.
- `mypy --strict` в проекте ловит ошибки типов **до** запуска, но он не
  запускается у пользователя и не видит данные из JSON во время выполнения.
  Статическая проверка и runtime-проверка дополняют друг друга, но не заменяют.

Ограничение прямо зафиксировано в §5 основного отчёта: runtime-проверка не
защищает от произвольного кода плагина, потому что Python-плагин исполняется с
правами процесса.

---

## 3. Какие исключения видит пользователь

Пользователь взаимодействует с пакетом через CLI (`school-lab`), и там
исключения превращаются в JSON в `stderr` с кодом возврата `1`
(`cli.py`, `main`, 174–216). Различаются три категории:

1. **`SubmissionError`** → `{"code", "field", "message"}` дословно из домена.
   Возможные коды (`errors.py`): `invalid_json`, `schema_error`,
   `unsupported_version`, `conflict`.
2. **`AnalysisFailure`** → `{"code": "analysis_error", "field": "analysis", ...}`.
   Пример (проверено):

   ```bash
   $ school-lab analyze --source ok.jsonl --assignment data/assignments.json --analyzer nosuch
   {"code": "analysis_error", "field": "analysis", "message": "Неизвестный анализатор: nosuch"}
   ```

   Сюда же попадают отказ `validate_report`, несовпадение `analyzer_id`,
   `AnalysisFailure` из `parse_feedback` и отказ самого анализатора.
3. **`ValueError` / `OSError`** (нераспознанный режим, версия конфигурации,
   отсутствующий файл) → `{"code": "cli_error", "field": "cli", ...}`.

Ключевая особенность импорта: плохие строки **не** дают исключения наружу. Они
собираются в `ImportResult.issues` с физическим `line_number`, а успешные
записи принимаются (`importer.py`, 63–96). Поэтому `import` возвращает `0` даже
при ошибках в данных — смотрите на `issues` и `accepted`:

```json
{
  "accepted": 0,
  "duplicates": 0,
  "issues": [
    {"line_number": 1, "code": "invalid_json", "field": "json", "message": "Ошибка JSON около столбца 1"},
    {"line_number": 2, "code": "invalid_json", "field": "student_id", "message": "Повтор ключа в JSON-объекте не допускается"},
    {"line_number": 3, "code": "invalid_json", "field": "json", "message": "Нестандартное значение не допускается: NaN"},
    {"line_number": 4, "code": "schema_error", "field": "schema_version", "message": "Ожидается целое число; bool не допускается"},
    {"line_number": 5, "code": "unsupported_version", "field": "schema_version", "message": "Поддерживается версия схемы 1"},
    {"line_number": 6, "code": "schema_error", "field": "code", "message": "Ожидается строка без преобразования типа"},
    {"line_number": 7, "code": "schema_error", "field": "submitted_at", "message": "Часовой пояс обязателен"},
    {"line_number": 8, "code": "schema_error", "field": "student_id", "message": "Ожидается непустая строка"},
    {"line_number": 9, "code": "schema_error", "field": "unknown", "message": "Неизвестное поле не допускается"},
    {"line_number": 10, "code": "schema_error", "field": "text/code", "message": "Текст или код должны быть непустыми"},
    {"line_number": 11, "code": "schema_error", "field": "ai_declaration", "message": "Инструмент и цель применения ИИ обязательны"}
  ],
  "manifest": null
}
```

Это вывод `import` по первым 11 строкам `data/invalid_submissions.jsonl`. Выбор
«исключение или запись в `issues`» — часть контракта: одиночная команда
`accept` и `analyze` падают громко, пакетный `import` деградирует до частичного
успеха с номерами строк.

---

## 4. Кто управляет ресурсом

Владелец ресурса — **источник**, а не потребитель и не итератор.

- `JSONLSource.open()` (`sources.py`, 53–60) сам открывает файл и оборачивает его
  во внутренний `with handle:`. Поэтому файл закрывается при полном чтении,
  раннем `break`/раннем выходе и при исключении потребителя;
  `last_closed` фиксирует факт закрытия. Это проверяют
  `test_jsonl_source_closes_file_on_early_exit` и
  `test_jsonl_source_closes_file_on_consumer_error`.
- `_records` — генератор. После `break` он остаётся приостановленным на `yield`,
  но это не открывает файл заново: дескриптор принадлежит `with handle`, а не
  генератору. Повторное использование итератора после выхода из контекста
  контрактом запрещено.
- `InMemorySource` (`sources.py`, 26–43) владеет глубокой копией коллекции:
  исходный список не меняется, потребитель получает независимые объекты.
- `SubmissionRepository` владеет состоянием сдач; в ЛР 1 это in-memory словарь,
  и его жизненный цикл совпадает с процессом.
- Команда `analyze` (`cli.py`, 70) оборачивает весь проход в
  `with JSONLSource(...).open() as records`, поэтому исключение анализатора
  внутри цикла тоже закрывает файл.

Правило, которое стоит проговаривать на защите: **открытие и закрытие — в одном
месте, в контекстном менеджере источника; потребитель получает только итератор
записей и не закрывает ничего.** Если источник принимает уже открытый поток
(например, `StringIO`), то закрытие остаётся обязанностью вызывающего кода, и
это отличие обязано быть явно записано в контракте — иначе ресурсное поведение
нельзя считать одинаковым.

---

## 5. Успешный и конфликтный импорт

### 5.1. Успешный импорт

Файл — одна корректная запись `sub-001`.

```bash
$ school-lab import --source ok.jsonl
{
  "accepted": 1,
  "duplicates": 0,
  "issues": [],
  "manifest": null
}
```

Трассировка в коде:

```
accepted: [1]
issues: []
stored sub-001 hash: 7608f657e205978dccc55617a6dacfb06295412a294506646f7608e45e720ec0
line-1 hash:         7608f657e205978dccc55617a6dacfb06295412a294506646f7608e45e720ec0
```

Запись разобрана, хеш в репозитории совпадает с хешем исходной строки; строка 1
попала в `accepted`. Тот же хеш приведён в §4.2 основного отчёта.

### 5.2. Конфликтный импорт

Файл из трёх строк: строка 1 — `sub-001`; строка 2 — тот же `sub-001`, но
изменён оператор в коде (`x >= 0` → `x > 0`); строка 3 — другая сдача `sub-002`.

```bash
$ school-lab import --source conflict.jsonl
{
  "accepted": 2,
  "duplicates": 0,
  "issues": [
    {
      "line_number": 2,
      "code": "conflict",
      "field": "submission_id",
      "message": "Для новой версии требуется новый ID"
    }
  ],
  "manifest": null
}
```

Трассировка:

```
accepted: [1, 3]
issues: [{'line_number': 2, 'code': 'conflict', 'field': 'submission_id',
          'message': 'Для новой версии требуется новый ID'}]
stored sub-001 hash: 7608f657e205978dccc55617a6dacfb06295412a294506646f7608e45e720ec0
```

Хеши двух версий:

```
original 7608f657e205978dccc55617a6dacfb06295412a294506646f7608e45e720ec0
modified b1b6153a31a84063e82dd6f459facdb135580647e57ea49c9a85d479b5b198be
```

Что здесь важно:

- конфликт распознан по **другому хешу при занятом `submission_id`**
  (`service.py`, 19–31), а не по времени или номеру строки;
- строка 2 не перезаписала исходную запись: в репозитории остался прежний хеш;
- импорт продолжился, строка 3 принята — частичный успех, атомарность на уровне
  одной сдачи;
- сообщение прямо указывает правильный выход: новая версия работы получает
  новый `submission_id`;
- изменённый файл сам по себе корректен по схеме — ошибка именно доменная, не
  `schema_error`. Это подтверждает, что проверка схемы и проверка идентичности
  версии разделены.
