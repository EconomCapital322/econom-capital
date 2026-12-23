"""Convert official bank-level filings to generic CSV panels, preserving missing observations."""
from __future__ import annotations

import csv
import io
import shutil
import struct
import subprocess
import zipfile
import zlib
from collections import Counter, defaultdict
from datetime import date
from decimal import Decimal
from pathlib import Path

TAR = shutil.which('bsdtar') or 'tar'
ROOT = Path(__file__).resolve().parents[2] / '.local' / 'open-data'
# No contemporaneous fields, totals or components of the target are supplied to the model.
CBR = ('42.2:2', '45.2:1', '20.0:1', '407:2', '42.1:2', '301:1', '102:2', '604:1', '458:1')
FFIEC = ('RCON6636', 'RCONB529', 'RCON0081', 'RCON0071', 'RCON1773', 'RCON3210')


def dbf(data):
    """Read the fixed-width B1 table only. Ignore deleted rows and DBF field padding."""
    count, start, size = struct.unpack_from('<IHH', data, 4)
    if start < 33 or (start - 33) % 32 or data[start - 1] != 13 or start + count * size > len(data):
        raise ValueError('Invalid or truncated DBF')
    fields, offset = {}, 1
    for i in range(32, start - 1, 32):
        key = data[i:i+11].split(b'\0')[0].decode('ascii')
        width = data[i+16]
        fields[key] = slice(offset, offset + width)
        offset += width
    if offset != size:
        raise ValueError('Invalid record size')
    for i in range(start, start + count * size, size):
        if data[i:i+1] == b'*':
            continue
        row = data[i:i+size]
        if row[fields['PLAN']].decode('cp866') != 'А':
            continue
        yield [row[fields[k]].strip(b' \0').decode('cp866')
               for k in ('DT', 'REGN', 'NUM_SC', 'A_P', 'IITG')]


def cbr_month(archive, counts):
    stamp = archive.stem.split('-')[1]
    names = subprocess.check_output([TAR, '-tf', archive]).decode().splitlines()
    name, = [s for s in names if s.lower().endswith('b1.dbf') and len(s) == 12]
    data = subprocess.check_output([TAR, '-xOf', archive, name])
    banks = defaultdict(dict)
    for dt, regn, account, side, total in dbf(data):
        if dt != stamp:
            counts['staleAccountRows'] += 1
            continue
        if not regn.isdigit():
            raise ValueError((archive, dt, regn))
        key = account + ':' + side
        if key in CBR or account == 'ITGAP':
            if key in banks[regn]:
                raise ValueError(('duplicate', regn, key))
            banks[regn][key] = Decimal(total) if total else None
    if not banks:
        raise ValueError('Empty B1')
    return date.fromisoformat(stamp), banks


def ffiec_year(archive):
    reports = defaultdict(dict)
    year = int(archive.stem.split('-')[1])
    with zipfile.ZipFile(archive) as z:
        # The schedules are horizontal splits, not extra observations.
        for member in z.namelist():
            if 'subset of schedules' not in member.lower() or not member.endswith('.txt'):
                continue
            with io.TextIOWrapper(z.open(member), encoding='latin1', newline='') as f:
                rows = csv.reader(f, delimiter='\t')
                header = next(rows)
                next(rows)  # MDRM descriptions
                if header[1] != 'IDRSSD':
                    raise ValueError(header[:2])
                keys = [(i, key) for i, key in enumerate(header) if key in FFIEC]
                if not keys:
                    continue
                for row in rows:
                    if not row:
                        continue
                    day = date.fromisoformat(row[0])
                    bank = row[1].strip()
                    if day.year != year or not bank.isdigit():
                        raise ValueError((day, bank))
                    if day > date(2026, 9, 30):
                        continue
                    fields = reports[day].setdefault(bank, {})
                    for i, name in keys:
                        if name in fields:
                            raise ValueError(('duplicate', bank, day, name))
                        fields[name] = Decimal(row[i]) if row[i].strip() else None
    if not reports:
        raise ValueError(archive)
    return reports


def panel(source, root=ROOT):
    if source not in ('cbr', 'ffiec'):
        raise ValueError(source)
    us = source == 'ffiec'
    fields, step = (FFIEC, 3) if us else (CBR, 1)
    files = sorted(root.glob('ffiec-*.zip' if us else '101-*.rar'))
    calendar_keys, counts, previous, carry, sample = [], Counter(), {}, {}, []
    institutions, selected = set(), set()
    for path in files:
        annual = ffiec_year(path) if us else dict([cbr_month(path, counts)])
        for day, book in sorted(annual.items()):
            if calendar_keys:
                last = calendar_keys[-1]
                if (day.year - last.year) * 12 + day.month - last.month != step:
                    raise ValueError(('gap', last, day))
            calendar_keys.append(day)
            counts['sourceRows'] += len(book)
            institutions.update(book)
            for bank, items in sorted(book.items()):
                if not us:
                    a, b = (items.get('ITGAP:' + side) for side in ['1', '2'])
                    if None not in (a, b):
                        counts['balanceChecks'] += 1
                        counts['unequalTotals'] += a != b
                # Fixed bank-ID rule set before fitting. The app allows 20,000 rows per CSV.
                if us and zlib.crc32(bank.encode('ascii')) % 48:
                    continue
                selected.add(bank)
                old = previous.get(bank)
                if old is None:
                    counts['noPrior'] += 1
                    continue
                value = items.get(fields[0])
                if value is None or any(old.get(k) is None for k in fields[1:]):
                    counts['incomplete'] += 1
                    continue
                sample.append([day.isoformat(), bank, value, *(old[k] for k in fields[1:])])
                if old.get(fields[0]) is not None:
                    carry[day.isoformat(), bank] = float(old[fields[0]])
            previous = book
    if not sample:
        raise ValueError('No complete bank observations')
    columns = ['date', 'bank', fields[0], *['lag_' + k for k in fields[1:]]]
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator='\n')
    writer.writerow(columns)
    writer.writerows(sample)
    text = buf.getvalue()
    (root / f'{source}.csv').write_text(text, encoding='utf-8-sig', newline='')
    # A local 10-date extract for manual import, never used to fit the published results.
    dates = sorted({row[0] for row in sample})
    first = dates[-min(10, len(dates))]
    cohort = {row[1] for row in sample if row[0] == first}
    keep = set(sorted(cohort)[:40])
    with (root / f'{source}-small.csv').open('w', encoding='utf-8-sig', newline='') as f:
        out = csv.writer(f)
        out.writerow(columns)
        out.writerows(row for row in sample if row[0] >= first and row[1] in keep)
    # Exact panel totals for independent reconciliation.
    totals = defaultdict(Decimal)
    for day, _, value, *_ in sample:
        totals[day] += value
    meta = dict(counts, sources=len(files), first=str(calendar_keys[0]), last=str(calendar_keys[-1]),
                dates=len(calendar_keys), banks=len(institutions), sampledBanks=len(selected),
                panelRows=len(sample), panelBanks=len({r[1] for r in sample}), panelDates=len(totals))
    return text, fields[0], carry, totals, meta
