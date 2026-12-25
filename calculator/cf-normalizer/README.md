# CF Normalizer

Python-модуль для преобразования банковских сделок из CSV в формат C++-ядра `cfcore`.

## Установка

Требуется Python 3.11+.

```bash
python -m pip install -e ".[dev]"
```

## Запуск

Из каталога `cf-normalizer`:

```bash
python -m normalizer tests/data/тестовые_сделки_МАИ.csv --output-dir out
```

Результаты в `out/`:

| Файл | Содержимое |
|---|---|
| `normalized_deals.csv` | Вход для `cfcore` с разделителем `;` в [формате v3](../docs/extended-terms.md) |
| `normalized_deals.parquet` | Те же поля с типами и `null` |
| `warnings.csv` | Предупреждения по полям договоров и источникам ставки |
| `errors.csv` | Отказы нормализатора и расчётного ядра с указанием этапа |
| `quarantine.csv` | Отклонённые сделки: `deal_id,reason_code` |

Доступные параметры:

| Параметр | Назначение |
|---|---|
| `--format` | `csv`, `parquet`, `arrow`, `both`; default без ядра — both, с ядром — parquet при наличии поддержки Arrow, иначе csv |
| `--cfcore PATH` | Запуск C++-ядра после нормализации |
| `--arrow-stream` | Arrow IPC напрямую в stdin ядра, без нормализованного файла |
| `--flows-format` | csv, parquet или arrow для денежных потоков |
| `--parquet-compression` | none, snappy, zstd; default Zstd level 1 |
| `--projection PATH` | Прогноз CBKEY1M в долях единицы, CSV `date,value` |
| `--fixings PATH` | CSV истории ставки `date,value` |
| `--threads N` | Число потоков C++-ядра |

Запуск с ядром:

```bash
python -m normalizer tests/data/тестовые_сделки_МАИ.csv --output-dir out --cfcore /path/to/cfcore --fixings /path/to/key_rate.csv
```

Ядро читает CSV, Parquet и Arrow IPC. Для оценки с `--curves-url` по умолчанию используется CSV. При `--format both` ядру передаётся CSV. Для сборки с Arrow без кривых по умолчанию используются Parquet на входе и для денежных потоков; `--arrow-stream` передаёт IPC через stdin без промежуточного нормализованного файла. `--format csv` сохраняет прежний путь. Результаты ядра записываются в `out/core/`. [Подробная инструкция](../docs/arrow-parquet-pipeline.md).

Для v3 с ядром [прогноз CBKEY1M](../docs/extended-terms.md#прогноз-cbkey1m) строится автоматически по исходным точкам API кривых или КБД Банка России на дату отчёта. Чтобы воспроизвести результат, передайте сохранённый CSV через --projection.

Для сделок `FLOAT` при `--fixings` поле `base_indicator_rate` оставляется пустым; без `--fixings` сохраняется исходное значение.

## Python API

```python
from normalizer.reader import read_csv
from normalizer.processor import normalize_deals

result = normalize_deals(read_csv("tests/data/тестовые_сделки_МАИ.csv"), contractual_v3=True)
# result.deals, result.quarantine, result.warnings, result.portfolio_keys
```

`normalize_deals(..., use_external_fixings=True)` по умолчанию использует режим внешней истории ставки. Запись файлов выполняет `normalizer.writer`.

## Тесты

```bash
python -m pytest tests/ -q
```

Для интеграционных тестов задайте `CFCORE_BIN` с путём к собранному ядру. По умолчанию тест МАИ использует файл ставок из репозитория.

Для расчёта ручного JSON добавьте `--manual` к команде запуска с `--cfcore`. Портфельный режим принимает флаги `--events`, `--trace-deal ID`, `--no-flows` и `--excel-etalon`. [Команды и примеры для Windows и POSIX](../docs/cf-integration.md)

## Спецификации

- [Контракт CSV/Parquet и правила обработки](docs/INP-14-data-contract-v1.md)
- [Эталонные результаты и интеграционные тесты](docs/INP-4-golden-tests.md)
- [JSON-схема 29 полей](contracts/normalized-deals-v1.json)
