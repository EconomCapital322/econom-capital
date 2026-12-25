# Типизированный конвейер Arrow / Parquet

Команды ниже выполняются из каталога `calculator`. Для расширенной сборки установите PyArrow 26 и передайте CMake `-DCFCORE_WITH_ARROW=ON`.

## Связь нормализатора с ядром

В расширенной сборке запуск нормализатора с `--cfcore` без кривых создаёт `normalized_deals.parquet`
и передаёт этот файл ядру. Числа и даты читаются непосредственно как `int64`,
`int32`, `float64`, `date32`; финансовые значения не переводятся обратно в текст.
Поля сложных графиков остаются строками согласно существующему контракту INP-14
и разбираются общими с CSV функциями. Нули и null различаются.

Для передачи без промежуточного нормализованного файла используется Arrow IPC
stream через stdin дочернего процесса. Это потоковая сериализация с копированием
через канал, **не zero-copy через общую память**. Нормализация завершается до
передачи; исходный нормализованный Polars DataFrame остаётся в памяти Python.
Дополнительные порции транспорта ограничены 16 384 строками, канал создаёт
обратное давление. Переписывание самой нормализации в streaming не входит в эту работу.

```bash
# Явный выбор Parquet: нормализатор → Parquet → ядро → Parquet
./cf data/input/test_deals_mai.csv --transfer parquet --flows-format parquet

# Прямая передача без normalized_deals.*: нормализатор → Arrow IPC pipe → ядро
./cf data/input/test_deals_mai.csv --transfer arrow

# Явный совместимый CSV-путь
./cf data/input/test_deals_mai.csv --transfer csv --flows-format csv
```

Каждый запуск `./cf` создаёт уникальный каталог в `out/cli/`. Он печатает реальный
путь выбранного результата. Отказы сделок и карантин сохраняют прежнюю семантику;
тестовая банковская выборка содержит известные отклонения и может вернуть код 2.

Прямой CLI нормализатора:

```bash
.venv/bin/python -m normalizer bank.csv --output-dir out/bank-parquet \
  --cfcore build/core/cfcore
.venv/bin/python -m normalizer bank.csv --output-dir out/bank-stream \
  --cfcore build/core/cfcore --arrow-stream
```

Без `--cfcore` прежний default нормализатора — экспорт `both`. С `--cfcore` —
`parquet`; с `--arrow-stream` без явного `--format` нормализованный файл не создаётся.
`--format csv` сохраняет старый путь. `--format both` экспортирует оба входа, но ядру
передаётся CSV, а денежные потоки по умолчанию остаются CSV для совместимости.
`--format arrow` создаёт Arrow IPC file. Независимо от транспорта выход задаётся
`--flows-format csv|parquet|arrow`, сжатие Parquet — `--parquet-compression none|snappy|zstd`.

## Нативный CLI ядра

```bash
# Существующий синтетический CSV можно считать сразу с быстрым бинарным выходом
./build/core/cfcore --input out/synthetic_1m/deals.csv \
  --output-dir out/synthetic_1m/parquet_run --threads 8 --flows-format parquet

# Типизированный вход и выход
./build/core/cfcore --input deals.parquet --output-dir out/parquet-run \
  --threads 8 --flows-format parquet --parquet-compression zstd

# Arrow IPC file для обмена с аналитическим приложением
./build/core/cfcore --input deals.arrow --output-dir out/arrow-run \
  --threads 8 --flows-format arrow
```

У нативного CLI default по-прежнему CSV, чтобы старые команды и проверяющие программы
продолжали работать. `--input-format auto|csv|parquet|arrow|arrow-stream` управляет входом;
по умолчанию формат определяется по расширению. Для stdin требуется `--input -
--input-format arrow-stream`. `--no-flows` отключает подробный файл любого формата.
`--features` печатает JSON с возможностями сборки.

Сводка, ошибки, бакеты, trace и events сохраняют существующие CSV-контракты.
В манифест добавлены `input_format`, `flows_format`, `parquet_compression`.

## Формат денежных потоков

| Колонка | Arrow type |
|---|---|
| `instrument_id` | int64 |
| `payment_date` | date32 |
| `cash_flow_type` | dictionary<int8, utf8>: PRINCIPAL / INTEREST |
| `amount` | float64 |
| `rate_used` | float64 |
| `year_fraction` | float64 |

Колонки non-nullable; метаданные содержат `cfcore.schema=cashflows-v1` и режим
округления сумм. Без `--round-money` хранятся полные значения double: CSV выводит
10 знаков после точки, поэтому сравнение с текстом учитывает его округление.
Сжатие без потерь; перехода на float32 нет. Порядок платежей сохраняется.

Расчётная порция остаётся 16 384 сделки. Writer переводит результат в Arrow batches
по максимум 65 536 платежей (около 2,3 МиБ полезных числовых данных). Для Parquet
row group ограничен 262 144 платежами. Default — Zstd level 1; доступны Snappy и
отсутствие сжатия. Arrow IPC file пишется без сжатия как ориентир бинарной записи.
Для `amount` отключён словарь и используется BYTE_STREAM_SPLIT: это перестановка
байтов float64 без потери точности, которая избегает построения большого словаря
сумм и помогает сжатию. Для остальных колонок сохранён стандартный выбор кодирования.

Parquet кодирует колонки параллельно через адаптер к нашему общему `TaskPool`.
Задачи расчёта, prefetch, CSV-форматирования и Parquet-кодирования используют
одну FIFO-очередь и N рабочих потоков. Отдельный глобальный Arrow CPU pool не
включается; reader также декодирует внутри одной задачи prefetch. Координаторы
выполняют упаковку массивов, объединение и файловые операции, поэтому N не является
жёсткой CPU quota процесса. Parquet writer вызывается координатором, вне пула;
вложенное ожидание из его же исполнителя недопустимо.

Один предыдущий вывод может перекрываться с текущим расчётом. На весь портфель
Arrow Table не собирается. Исходные числовые результаты расчётной порции всё ещё
накапливаются в `vector<CashFlow>` и перекладываются в Arrow-колонки; прямого
zero-copy из AoS здесь нет. Это оставляет отдельную возможность дальнейшего
снижения копирования. Полное потребление памяти выше размера одного Arrow batch.

Typed writer пишет `*.partial`, проверяет footer/Close и только после успеха
переименовывает файл. Обработанная ошибка удаляет partial и не затирает предыдущий
готовый файл. В начале повторного расчёта удаляется старый манифест, новый публикуется
после завершения. При SIGKILL/power loss partial может остаться; `fsync` не вызывается.
Один каталог вывода должен принадлежать одному запуску.

## Сборка

Автовыбор включает Arrow на macOS/Linux при наличии PyArrow 26 в выбранном Python. Проверено с Arrow/PyArrow 26.0.1. CMake сначала
ищет Arrow/Parquet 26+ shared/static targets. На macOS/Linux при их отсутствии
использует заголовки и нативные библиотеки PyArrow из `.venv`, без запуска Python
внутри расчёта. Нормализатор фиксирует PyArrow 26.x; установленное окружение нужно
сохранять, пока бинарник связан с библиотеками wheel.

```bash
.venv/bin/python -m pip install -e "./cf-normalizer[dev]"
cmake -S . -B build -DCMAKE_BUILD_TYPE=Release -DCFCORE_WITH_ARROW=ON -DPython3_EXECUTABLE="$PWD/.venv/bin/python"
cmake --build build -j8
./build/core/cfcore --features
```

Другой интерпретатор можно задать `-DCFCORE_PYARROW_PYTHON=/path/to/python`.
На Windows нужны нативные Arrow/Parquet CMake packages (например, предоставленные
менеджером зависимостей); wheel fallback реализован для macOS/Linux.
Минимальная совместимая сборка только с CSV доступна через
`-DCFCORE_WITH_ARROW=OFF`. В ней бинарные форматы дают явную ошибку, а `--features`
возвращает false. Старые команды с явным `--format csv` продолжают работать.

## Проверки и замеры

Интеграционные тесты сравнивают все комбинации CSV/Parquet/IPC file/IPC stream
на входе и CSV/Parquet/IPC file на выходе для трёх расчётных политик. Проверяются
порядок строк, нули/null, точность double, округление, пустой вход, отсутствие flows,
несколько порций, ошибки строк и схем, усечённый stream и сохранность прошлых файлов.

```bash
ctest --test-dir build --output-on-failure
CFCORE_BIN="$PWD/build/core/cfcore" .venv/bin/python -m pytest cf-normalizer/tests -q
```
