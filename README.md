# Массовый анализ функций: Trailmark + Lizard

Анализатор читает список функций из файла пользовательского формата
`example.yaml`. Поддерживаются C, C++, Python, Java, JavaScript, TypeScript, Go,
Ruby и Objective-C. Lizard один раз анализирует файлы всех требуемых языков,
после чего Trailmark строит по одному графу на языковую группу и извлекает
callees для всех `attack_surface_entities`. Результаты соединяются через индекс
`(файл, имя, строка)` и записываются в один YAML.

`example.yaml` не содержит локальных настроек запуска и сохраняет исходную
структуру данных. Репозиторий и путь к этому файлу задаются отдельно в
`config.yaml`:

```yaml
entities_file: example.yaml
repository_path: ../postgres

analysis:
  scope: direct
  work_dir: work
  output: results/report.yaml
  summary_output: results/summary-report.yaml
  ccn_threshold: 10
  console: true
```

## Запуск

С локальным `config.yaml`:

```bash
./trailmark-lizard-analysis/run.sh
```

С другой конфигурацией:

```bash
./trailmark-lizard-analysis/run.sh --config /path/to/config.yaml
# или
./trailmark-lizard-analysis/run.sh /path/to/config.yaml
```

Все относительные пути разрешаются относительно `config.yaml`.

## Несколько функций

Обрабатываются все элементы списка, включая одинаковые имена:

```yaml
attack_surface_entities:
  - source_file_name: src/first.c
    method_name: first_function
    parametrs: ''
    source_coordinates: []
    language: C/C++
  - source_file_name: src/second.c
    method_name: second_function
    parametrs: ''
    source_coordinates: []
    language: C/C++
```

`source_file_name` используется для разрешения одноимённых функций в разных
файлах. Порядок `targets` в общем отчёте совпадает с порядком сущностей во
входном файле.

## Форматы entities по языкам

Для свободной функции достаточно файла, имени и языка:

```yaml
- source_file_name: src/query.c
  method_name: execute_query
  parametrs: const char *query
  source_coordinates:
    - start: 100
      end: 180
      bodyOffsetX: ''
  language: C
```

Для C++, Python, Java, JavaScript, TypeScript и Ruby метод класса можно уточнить
через `container_name` (также принимается `class_name`):

```yaml
- source_file_name: src/Parser.cpp
  container_name: Parser
  method_name: parse
  parametrs: const std::string &input
  source_coordinates: []
  language: C++
```

Objective-C принимает selector непосредственно в `method_name`:

```yaml
- source_file_name: src/Handler.m
  container_name: Handler
  method_name: 'doThing:withValue:'
  parametrs: 'id thing, int value'
  source_coordinates: []
  language: Objective-C
```

Go использует `pkg + receiver_type + method_name`:

```yaml
- source_file_name: internal/server/server.go
  pkg: server
  receiver_type: Server
  method_name: Start
  parametrs: context.Context
  source_coordinates: []
  language: Go
```

`pkg` может быть как именем package, так и import path: для проверки package
используется последний компонент. Для Go поля `pkg` и `receiver_type`
обязательны. Значение `C/C++` также поддерживается: конкретный parser выбирается
по расширению `source_file_name`.

Разрешение цели выполняется последовательно по языку, файлу, контейнеру или Go
receiver, имени, координатам и количеству параметров. Пустые необязательные поля
не участвуют в фильтрации.

Исходное дерево разбирается Trailmark один раз для каждой языковой группы. Все промежуточные файлы
сохраняются в локальном каталоге `analysis.work_dir` и остаются доступными после
завершения:

```text
work/
├── entities.json
├── lizard-index.json
├── trailmark-report.json
├── trailmark-report-c.json
├── trailmark-report-python.json
└── trailmark-reports/
    ├── c/...
    └── python/...
```

Итоговые отчёты сохраняются в `results/` согласно `analysis.output` и
`analysis.summary_output`. Все эти пути относительны к `config.yaml`, поэтому
в конфигурации по умолчанию и рабочие файлы, и результаты находятся внутри
`trailmark-lizard-analysis`.

Lizard запускается первым и один раз обрабатывает файлы языков из entities.
Полный индекс используется всеми целями текущего запуска. CCN, NLOC, токены,
параметры и nesting depth рассчитываются Lizard непосредственно.

Встроенный `IO.cross_file_process` Lizard повторно обходит накопленные функции
после каждого файла и плохо масштабируется на большие репозитории. Скрипт
использует те же IO-токены Lizard, но агрегирует fan-in/fan-out за два глобальных
прохода. Вызов по имени засчитывается в fan-in только при единственном
определении этого имени в проекте; неоднозначные C-имена не угадываются.

Общий `report.yaml` содержит:

- исходную сущность и её индекс;
- статус обработки;
- CCN и остальные Lizard-метрики целевой функции (`role: target`);
- метрики callees, unresolved proxy и несовпадения Trailmark/Lizard;
- общую статистику успешных и неуспешных целей.

В секции `tools` общего отчёта записано число языковых запусков Trailmark,
перечень языков, `runs: 1` для Lizard, а также количество файлов и функций в
полном Lizard-индексе.

## Сводка по CCN

Кроме подробного `results/report.yaml` создаётся сводный файл из
`analysis.summary_output`. В него попадают уникальные target/callee-функции из
результатов всех entities, для которых выполняется строгое условие:

```text
CCN > analysis.ccn_threshold
```

При `ccn_threshold: 10` функция с CCN 10 не включается, а функция с CCN 11
включается. Если одна функция достижима из нескольких entities, она присутствует
в сводке один раз; поля `entity_indices`, `roles` и `trailmark_ids` показывают,
из каких результатов она была получена.
