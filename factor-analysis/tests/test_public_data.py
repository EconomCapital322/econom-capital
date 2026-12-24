"""Tiny artificial format fixtures. No downloaded records or network calls."""
import csv
from collections import Counter
from datetime import date
from decimal import Decimal as D
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from examples.public_data import banks, usd


class BankFiles(unittest.TestCase):
    def test_stale_reporting_dates_are_not_carried_forward(self):
        counts = Counter()
        records = [['20230601', '17', '42.2', '2', '5000'],
                   ['20230701', '19', '42.2', '2', '7000']]
        with patch.object(banks.subprocess, 'check_output', side_effect=[b'072023B1.DBF\n', b'']), \
                patch.object(banks, 'dbf', return_value=records):
            day, data = banks.cbr_month(Path('101-20230701.rar'), counts)
        self.assertEqual(date(2023, 7, 1), day)
        self.assertEqual({'19': {'42.2:2': D('7000')}}, data)
        self.assertEqual(1, counts['staleAccountRows'])

    def test_no_current_features_or_imputed_observations(self):
        old = {key: D(i+1) for i, key in enumerate(banks.CBR)}
        new = {key: D(900+i) for i, key in enumerate(banks.CBR)}
        reports = [(date(2023, 6, 1), {'1': old, '2': {**old, '407:2': None}}),
                   (date(2023, 7, 1), {'1': new, '2': new, '3': new})]
        with TemporaryDirectory() as tmp, patch.object(banks, 'cbr_month', side_effect=reports):
            for m in ['06', '07']:
                (Path(tmp) / f'101-2023{m}01.rar').touch()
            text, target, carry, totals, meta = banks.panel('cbr', Path(tmp))
        row, = csv.DictReader(StringIO(text))
        self.assertEqual(row[target], '900')
        self.assertEqual(row['lag_45.2:1'], '2')
        self.assertNotIn('lag_' + target, row)
        self.assertEqual(carry, {('2023-07-01', '1'): 1.0})
        self.assertEqual(totals['2023-07-01'], 900)
        self.assertEqual(meta['incomplete'], 1)

    def test_ffiec_joins_horizontal_parts_and_detects_duplicates(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / 'ffiec-2025.zip'
            def part(number, key, value):
                with ZipFile(path, 'a') as z:
                    z.writestr(f'Subset of Schedules {number}.txt',
                               f'Date\tIDRSSD\t{key}\n\t\tDescription\n2025-03-31\t7\t{value}\n')
            part(1, 'RCON6636', '123')
            part(2, 'RCON0071', '')
            self.assertEqual(banks.ffiec_year(path)[date(2025, 3, 31)],
                             {'7': {'RCON6636': D(123), 'RCON0071': None}})
            part(3, 'RCON6636', '123')
            with self.assertRaisesRegex(ValueError, 'duplicate'):
                banks.ffiec_year(path)


class Disclosure(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / 'sample.txt'
        fields = [''] * 76
        for i, value in {0: 'M', 1: '000000001', 2: 'TEST', 4: 'PN', 5: '4', 6: '20250301',
                         7: '20260615', 17: '100', 18: '1', 28: '80', 32: '000001', 37: '20250401',
                         38: '20260601', 39: '6', 43: '20250301', 54: '100', 68: '35', 73: '202603'}.items():
            fields[i] = value
        self.row = '|'.join(fields) + '\n'
        self.path.write_text(self.row + 'N|test\n', encoding='ascii')

    def test_distinct_upb_and_rpb_and_no_duplicate_nonlevel_position(self):
        pairs, counts = usd.read_sample(self.path)
        pair, = pairs.values()
        self.assertEqual(pair['sequence'], '000001')
        self.assertEqual(counts['N'], 1)
        self.assertEqual(pair['loan'].balance, 100)
        self.assertEqual(pair['paper'].balance, 80)
        flows = list(usd.linked_projection(pair))
        self.assertEqual(sum(f[1] for f in flows[::2]), 100)
        self.assertEqual(sum(f[1] for f in flows[1::2]), 80)
        self.assertEqual(flows[0][1], D('34.5'))
        self.assertEqual(flows[1][1], D('27.6'))

    def test_wrong_month_and_repeated_pool_rejected(self):
        for text in [self.row * 2, self.row.replace('202603', '202605')]:
            self.path.write_text(text, encoding='ascii')
            with self.assertRaises(ValueError):
                usd.read_sample(self.path)

    def test_usd_zero_yield_and_endpoints(self):
        p = (5, 0, 0, 0, 1, 2)
        self.assertAlmostEqual(float(usd.df(p, 2)), 0.9048374180359595)
        p = (3, 1, 2, 1, 1, 2)
        for t, endpoint in [(0.01, 1), (35, 30)]:
            self.assertEqual(usd.annual_yield(p, t), usd.annual_yield(p, endpoint))
        self.assertEqual(usd.independent_bucket(date(2026, 4, 1), usd.OPEN), '1d')
        self.assertEqual(usd.independent_bucket(date(2026, 4, 30), usd.OPEN), '1m')
        self.assertEqual(usd.independent_bucket(date(2026, 5, 1), usd.OPEN), '3m')
