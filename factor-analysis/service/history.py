"""Import and export a bounded collection of calculator snapshots."""

from collections import defaultdict
from decimal import Decimal
from io import BytesIO
import hashlib
import json
from pathlib import PurePosixPath
import re
import shutil
from zipfile import BadZipFile, ZIP_DEFLATED, ZipFile

from .integration import (CODES, curve_metadata, discount_flows, read_rows, save_curves, summarize, write_rows)
from .valuation import FILES, METHOD, load_snapshot, report_date, verify_snapshot_source

PROJECTION = 'curves/cbkey1m.csv'
MAX_ARCHIVE = 16_000_000
MAX_EXPANDED = 96_000_000
MAX_DATES = 240
FORMAT = 'spectrum-snapshots-v1'
DAY = re.compile(r'\d{4}-\d{2}-\d{2}')


def classify(value):
    if value == 'synthetic':
        return 'synthetic'
    if value == 'bank':
        return 'bank'
    return 'external'


def pack(folder, periods, provenance, scenario='parallel_up'):
    buffer = BytesIO()
    with ZipFile(buffer, 'w', compression=ZIP_DEFLATED, compresslevel=4) as archive:
        expanded = 0
        dates = []
        for period in periods:
            day = report_date(period['date']).isoformat()
            snapshot = load_snapshot(folder, day)
            verify_snapshot_source(snapshot, period)
            dates.append({key: snapshot.source[key] for key in ('date', 'runId', 'sha256', 'fileSha256')})
            projection = folder / day / PROJECTION
            names = list(FILES)
            if projection.is_file():
                names.append(PROJECTION)
                if (period.get('projection') or {}).get('source') == 'demo_reconstructed':
                    dates[-1]['demoProjection'] = True
                dates[-1]['projectionSha256'] = hashlib.sha256(projection.read_bytes()).hexdigest()
            for name in names:
                entry = folder / day / name
                expanded += entry.stat().st_size
                if expanded > MAX_EXPANDED:
                    raise ValueError('История слишком велика для ZIP. Выгрузите файлы по датам.')
                archive.write(entry, f'{day}/{name}')
        manifest = json.dumps({'format': FORMAT, 'method': METHOD, 'portfolioSource': classify(provenance), 'dates': dates, 'scenario': scenario}).encode()
        if expanded + len(manifest) > MAX_EXPANDED:
            raise ValueError('История слишком велика для ZIP. Выгрузите файлы по датам.')
        archive.writestr('manifest.json', manifest)
    result = buffer.getvalue()
    if len(result) > MAX_ARCHIVE:
        raise ValueError('История слишком велика для ZIP. Выгрузите файлы по датам.')
    return result


def unpack(raw, folder, update):
    if len(raw) > MAX_ARCHIVE:
        raise ValueError('Импортируйте ZIP размером до 16 МБ.')
    try:
        with ZipFile(BytesIO(raw)) as archive:
            entries = defaultdict(set)
            seen = set()
            members = archive.infolist()
            if len(members) > MAX_DATES * (len(FILES) + 3) + 1:
                raise ValueError('В ZIP слишком много файлов или каталогов.')
            files = [entry for entry in members if not entry.is_dir()]
            if len(files) > MAX_DATES * (len(FILES) + 1) + 1 or sum(entry.file_size for entry in files) > MAX_EXPANDED:
                raise ValueError(f'В ZIP допускается не более {MAX_DATES} дат и 96 МБ распакованных данных.')
            for member in files:
                name = member.filename
                if name in seen or member.flag_bits & 1:
                    raise ValueError('В ZIP повторяются файлы или используется шифрование.')
                seen.add(name)
                if name == 'manifest.json':
                    continue
                day, _, relative = name.partition('/')
                if not DAY.fullmatch(day) or relative not in (*FILES, PROJECTION) or str(PurePosixPath(name)) != name:
                    raise ValueError('Структура ZIP должна содержать отчётные даты и только совместимые файлы.')
                report_date(day)
                entries[day].add(relative)
            if not 2 <= len(entries) <= MAX_DATES or any(paths - {PROJECTION} != set(FILES) for paths in entries.values()):
                raise ValueError('В ZIP нужны два или более полных снимка. Посмотрите пример в README.')
            manifest = json.loads(archive.read('manifest.json')) if 'manifest.json' in seen else {}
            if not isinstance(manifest, dict) or (manifest and (manifest.get('format') != FORMAT or manifest.get('method') != METHOD)):
                raise ValueError('Неизвестная версия истории или методики.')
            scenario = manifest.get('scenario', 'parallel_up')
            if scenario not in CODES or scenario == 'base':
                raise ValueError('Некорректный стрессовый сценарий в истории.')
            checks = {}
            if manifest:
                dates = manifest.get('dates')
                if not isinstance(dates, list) or any(not isinstance(item, dict) or not isinstance(item.get('date'), str) for item in dates):
                    raise ValueError('Проверьте даты в манифесте истории.')
                checks = {item['date']: item for item in dates}
                if len(checks) != len(dates) or set(checks) != set(entries):
                    raise ValueError('Список дат в манифесте не совпадает с файлами.')
            for day, paths in entries.items():
                digest = checks.get(day, {}).get('projectionSha256')
                if PROJECTION in paths or digest is not None:
                    if PROJECTION not in paths or hashlib.sha256(archive.read(f'{day}/{PROJECTION}')).hexdigest() != digest:
                        raise ValueError(f'{day}. Не совпадает контрольная сумма прогноза CBKEY1M.')
                for part in paths:
                    target = folder / day / part
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(archive.read(f'{day}/{part}'))
    except (BadZipFile, RuntimeError, UnicodeError, NotImplementedError) as error:
        raise ValueError('ZIP повреждён или использует неподдерживаемый формат.') from error

    dataset, periods, ids = [], [], set()
    for i, day in enumerate(sorted(entries)):
        update(i, len(entries), f'{day} · проверка выгрузок калькулятора и кривых')
        snapshot = load_snapshot(folder, day)
        if day in checks:
            expected = checks[day]
            if not {'runId', 'sha256'} <= expected.keys():
                raise ValueError(f'{day}. В манифесте нет Run ID или контрольной суммы кривых.')
            verify_snapshot_source(snapshot, expected)
        root = folder / day
        inputs = root / FILES[0]
        core = root / 'core'
        contracts = {row['deal_id']: row for row in read_rows(inputs, ';')}
        flows = read_rows(root / FILES[1])
        saved_pv = (root / FILES[3]).read_bytes()
        curves = json.loads((root / FILES[-1]).read_bytes(), parse_float=Decimal)
        discount_flows(core, inputs, curves, 'all')
        (root / FILES[3]).write_bytes(saved_pv)
        try:
            rows, metrics = summarize(report_date(day), contracts, curves, core, flows, scenario)
        except (KeyError, TypeError, ValueError) as error:
            raise ValueError(f'{day}. Входной файл не соответствует нормализованной схеме калькулятора v1.') from error
        dataset.extend(rows)
        if len(dataset) > 20_000:
            raise ValueError('Суммарно во всех снимках допускается до 20 000 сделок × дат.')
        ids.update(contracts)
        periods.append({**metrics, **snapshot.source, **curve_metadata(curves), 'deals': len(contracts), 'flowRows': len(flows),
                        'curveSource': 'fixture' if curves.get('source') == 'synthetic_fixture' else 'imported'})
        if PROJECTION in entries[day] and checks[day].get('demoProjection') is True:
            periods[-1]['projection'] = {'indicator': 'CBKEY1M', 'source': 'demo_reconstructed',
                                         'sha256': checks[day]['projectionSha256']}
    write_rows(folder / 'dataset.csv', dataset, dataset[0].keys())
    return {'source': 'historical', 'portfolioSource': classify(manifest.get('portfolioSource')), 'periods': periods,
            'scenario': scenario, 'uniqueDeals': len(ids), 'snapshotCount': len(dataset), 'method': METHOD}


def revalue(source, destination, workspace, day, curves, raw, update):
    """Use the existing contracts and CF, and discount one dated snapshot again."""
    periods = workspace["periods"]
    scenario = workspace.get("scenario", "parallel_up")
    for index, period in enumerate(periods):
        selected = period["date"]
        update(index, len(periods), f"{selected} · сохраняем исходные договоры и платежи")
        verify_snapshot_source(load_snapshot(source, selected), period)
        shutil.copytree(source / selected, destination / selected)
    root = destination / day.isoformat()
    inputs, core = root / FILES[0], root / "core"
    update(len(periods) - 1, len(periods), f"{day:%d.%m.%Y} · дисконтирование по выбранному запуску")
    link = save_curves(root / "curves", curves, raw, "all")
    discount_flows(core, inputs, curves, "all")
    contracts = {row["deal_id"]: row for row in read_rows(inputs, ";")}
    flows = read_rows(root / FILES[1])
    rows, metrics = summarize(day, contracts, curves, core, flows, scenario)
    snapshot = load_snapshot(destination, day.isoformat())
    updated = {**metrics, **snapshot.source, **curve_metadata(curves), "sha256": link["sha256"], "curveSource": "pinned"}
    dataset = [row for row in read_rows(source / "dataset.csv") if row["date"] != day.isoformat()]
    dataset.extend(rows)
    dataset.sort(key=lambda row: row["date"])
    write_rows(destination / "dataset.csv", dataset, rows[0].keys())
    return {**{key: value for key, value in workspace.items() if key != "datasetSha256"}, "id": destination.name, "periods": [
        {**p, **updated} if p["date"] == day.isoformat() else p for p in periods
    ]}
