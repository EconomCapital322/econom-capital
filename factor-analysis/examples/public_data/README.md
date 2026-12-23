# Повторение проверки открытых данных

[Сравнение до и после упрощения](../../docs/simplification.md) · [Исходное исследование, первоисточники и оговорки](../../docs/real-data-audit.md) · [Результаты по датам](metrics.csv)

Скрипты запускаются из `factor-analysis`. Всё, включая исходные выгрузки и небольшие образцы, создаётся в игнорируемом Git каталоге `.local/open-data/`. Не добавляйте его в коммиты. Регистрация и токены не требуются. Код не обращается к закрытым архивам Ginnie Mae или Freddie Mac и не меняет рабочую область «Спектра».

## Запуск

Нужны Python 3.12, CMake и компилятор C++, curl, tar с поддержкой RAR (Windows tar или bsdtar), Node.js и Chromium. В работающем проекте можно использовать готовый `cfcore` через `SPECTRUM_CFCORE` и браузер через `SPECTRUM_CHROME`. Команды подготовки для отдельного окружения PowerShell приведены ниже. На Windows с MinGW для конфигурации CMake можно указать `-G "MinGW Makefiles"` при создании пустого каталога сборки.

```powershell
py -3.12 -m venv .local/audit
$python = ".local/audit/Scripts/python.exe"
& $python -m pip install -r requirements.txt openpyxl==3.1.5
cmake -S ../calculator -B ../calculator/build -DCMAKE_BUILD_TYPE=Release
cmake --build ../calculator/build --config Release --target cfcore_cli -j 2
npm install --no-save --package-lock=false playwright@1.62.1
npx playwright install chromium
```

Далее выполните по порядку. Команды для Python на Linux используют тот же модуль с интерпретатором из `.local/audit/bin/python`.

```powershell
$env:OPENBLAS_NUM_THREADS = '1'
$env:OMP_NUM_THREADS = '1'
$env:SPECTRUM_LLM_ENABLED = '0'
$env:PYTHONUTF8 = '1'
node examples/public_data/ffiec.mjs
& $python -m examples.public_data.download
& $python -m examples.public_data.rates
& $python -m examples.public_data.usd
& $python -m examples.public_data.experiment cbr
& $python -m examples.public_data.experiment ffiec
& $python -m examples.public_data.export
& $python -m unittest discover -s tests -p test_public_data.py -v
git diff --no-index --ignore-space-at-eol examples/public_data/inputs.sha256 .local/open-data/inputs.sha256
git diff --no-index --ignore-space-at-eol examples/public_data/metrics.csv .local/open-data/metrics.csv
```

- `ffiec.mjs` выбирает в открытой форме CDR четыре квартала Call Reports (TSV) за каждый год 2001–2026. Сохранены исходные ZIP. `download.py` загружает остальные файлы и составляет `manifest.json` с адресами, размерами и SHA-256. Повторный запуск использует кэш. Для нового среза используйте отдельную копию проекта. Поставщики могут пересматривать ряды и заменять файлы по прежним адресам. Разницу контрольных сумм нужно проверить до сравнения результатов.
- `rates.py` сверяет опубликованные ставки и веса сроков. `usd.py` принимает именно открытый образец марта 2026 г. с одним кредитом на пул, формирует позиции и снимки в памяти. В `gnma-usd.csv` сохраняются поля образца без адресов и с явным кодом USD. Это промежуточный файл. Штатный C++ принимает только RUB. В него передаются отдельные тестовые графики на единицу номинала через `ann-coefficients.csv`. Для оценки в USD применяется масштаб к потокам и кривая ФРС.
- `banks.py` сохраняет два входных CSV. Для каждого `experiment.py` запускает штатный `service.attribution.analyze`, повторяет обучение с изменёнными контрольными ответами для проверки утечки и считает ошибки двух моделей, медианы и переноса предыдущего значения. Полная диагностика находится в `*-audit.json`, численные итоги в `*-results.json`. Отдельная проверка не используется для выбора алгоритма.
- `export.py` оставляет в локальном каталоге только агрегаты в файле `metrics.csv` и отпечатки входов в `inputs.sha256`. Значения `median`, `linear`, `extra`, `carry` обозначают медиану, Ridge, Extra Trees и перенос последнего значения. Строки с датой и `pooled` оценивают уровни. В строках `change` рассчитаны разности на общих ID, их прогнозируемая сумма и остаток. Суммы даны в тысячах единиц указанной валюты. Незначительные отличия в последних цифрах возможны из-за версии библиотек и округления.
- Новые тесты запускаются офлайн на маленьких искусственных строках формата. Эти строки не участвуют ни в одном эксперименте.

## Как загрузить данные в интерфейс

В «Данных и источниках» выберите универсальный CSV-анализ и один файл. Укажите дату `date`, ID `bank` и агрегацию «Сумма». Оставьте автоматический отбор. Чтобы воспроизвести результаты отчёта, задайте указанные даты вручную.

| Файл в `.local/open-data/` | Цель | Единицы | Отчётный интервал |
|---|---|---|---|
| `cbr.csv` | `42.2:2` | тыс. ₽ | 01.06.2026–01.11.2026 |
| `ffiec.csv` | `RCON6636` | тыс. USD | 30.06.2025–30.09.2026 |

Для быстрой проверки импорта есть `cbr-small.csv` и `ffiec-small.csv`. Берутся первые 40 ID по строковой сортировке в начале последних десяти дат. В проверенном срезе получилось 384 и 385 строк. В этих файлах можно выбрать последние две даты. Результаты малой выборки будут отличаться. Загружать их в режим ML структуры баланса нельзя, поскольку единица наблюдения здесь — организация за период.
