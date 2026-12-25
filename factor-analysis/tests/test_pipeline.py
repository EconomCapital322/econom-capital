import base64
from argparse import Namespace
from contextlib import redirect_stdout
import csv
from datetime import date, timedelta
from decimal import Decimal, localcontext
from email.message import Message
from io import BytesIO, StringIO
import json
import math
import os
from pathlib import Path
from shutil import copytree
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import MagicMock, patch
from zipfile import ZIP_DEFLATED, ZipFile

from examples import assistant_conversations
from examples.serve_demo import BUNDLE, restore_market
from service import server
from service.assistant_agent import Reader
from service.assistant_privacy import policy
from service.cash_details import balance_report, calculate_cash_details
from service.explanations import analysis_sources, explain
from service.history import pack, unpack
from service.integration import CODES, core_path, portfolio_history, read_rows, run, summarize, write_rows
from service.reporting import export
from service.valuation import FILES, TOLERANCE, analyze_valuation, load_snapshot
from normalizer.curves import CurvesError
from normalizer.discounting import discount_flows

SETTINGS = {'valuationDate': '2026-10-30', 'periods': 4, 'count': 24, 'monthly': 4, 'seed': '4317',
            'liabilityShare': 30, 'demoCurves': True}


class RequestTest(unittest.TestCase):
    def test_disconnect_while_sending_a_response(self):
        for stage in ('end_headers', 'wfile.write'):
            with self.subTest(stage=stage):
                handler = MagicMock()
                handler.close_connection = False
                target = handler.end_headers if stage == 'end_headers' else handler.wfile.write
                target.side_effect = ConnectionAbortedError()
                server.Handler.send_data(handler, 200, b'{}', 'application/json')
                self.assertTrue(handler.close_connection)

    def test_payload_rejects_nonstandard_json_constants(self):
        handler = object.__new__(server.Handler)
        for raw in (b'{"count":NaN}', b'{"count":Infinity}', b'{"count":-Infinity}',
                    b'{"rate":1e999}', b'{"settings":{"rate":-1e999}}'):
            with self.subTest(raw=raw):
                handler.headers = Message()
                handler.headers['Content-Type'] = 'application/json'
                handler.headers['Content-Length'] = str(len(raw))
                handler.rfile = BytesIO(raw)
                with self.assertRaisesRegex(ValueError, 'JSON'):
                    handler.payload()


class PipelineTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            core_path()
        except ValueError:
            if os.environ.get('SPECTRUM_REQUIRE_CORE_IN_TESTS') == '1':
                raise
            raise unittest.SkipTest('Build cfcore or set SPECTRUM_CFCORE for integration tests.')
        cls.tmp = TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        cls.data = Path(cls.tmp.name)
        cls.update = staticmethod(lambda *_: None)
        with patch.object(server, 'DATA', cls.data):
            cls.workspace = server.save_integration(SETTINGS, cls.update)
        cls.folder = cls.data / cls.workspace['id']

    def test_offline_fixture_runs_actual_cpp_and_all_scenarios(self):
        work = self.workspace
        self.assertEqual([item['deals'] for item in work['periods']], [24, 28, 32, 36])
        self.assertTrue(all(item['curveSource'] == 'fixture' and len(item['scenarios']) == 7 for item in work['periods']))
        report = work['report']
        self.assertEqual(report['mode'], 'valuation')
        self.assertEqual(report['status'], 'verified')
        snapshot = load_snapshot(self.folder, report['after'])
        self.assertEqual(snapshot.source['curveProvenance'], 'synthetic')
        self.assertIn('LIABILITY', snapshot.sides.values())
        self.assertTrue(any(value < 0 for value in snapshot.actual['base'].values()))
        self.assertAlmostEqual(report['change'], math.fsum([report['cash'], report['discount'], report['additions'], report['exclusions']]), places=6)
        self.assertTrue(all(item.get('sha256') for item in report['sources']))
        self.assertTrue(all(set(s['fileSha256']) == set(FILES) for s in report['snapshotSources']))
        with patch.dict(os.environ, {'SPECTRUM_LLM_ENABLED': '0'}):
            answer = explain(work, 'Как повлияло изменение кривой?')
        self.assertEqual(answer['analysisId'], report['analysisId'])
        self.assertTrue(any('дисконтирования' in item['text'] for item in answer['facts']))

    def test_stress_delta_survives_cancellation_in_portfolio_buckets_and_panel(self):
        day = date(2026, 10, 30)
        source = self.folder / day.isoformat()
        curves = json.loads((source / FILES[-1]).read_bytes())
        contract = read_rows(source / FILES[0], ';')[0]
        # A cent of change is below one binary64 step at either gross level.
        with TemporaryDirectory() as output:
            core = Path(output)
            rows = [{'instrument_id': key, 'curveCode': code, 'bucketLabel': '1y',
                     'payment_date': '2027-10-30', 'present_value': value}
                    for code in CODES for key, value in (
                        ('A', '900000000000000.01' if code == 'base' else '900000000000000.00'),
                        ('B', '-900000000000000.00'))]
            for name in ('discounted_deal_summary.csv', 'discounted_cashflows.csv'):
                write_rows(core / name, rows, rows[0].keys())
            panel, metrics = summarize(day, {'A': contract, 'B': contract}, curves, core, [], 'parallel_up')
        scenarios = {item['code']: item for item in metrics['scenarios']}
        self.assertEqual(scenarios['base']['pv'], .01)
        self.assertEqual(scenarios['parallel_up']['delta'], -.01)
        self.assertEqual(math.fsum(row['value'] for row in metrics['bucketDeltas']['parallel_up']), -.01)
        self.assertEqual(Decimal(str(panel[0]['stress_delta'])), Decimal('-.01'))

    def test_local_conversation_replay_uses_the_current_workspace_folder(self):
        args = Namespace(live=False, runs_dir=self.data, mode='fast', jobs=2, case=None, baseline=False)
        output = StringIO()

        def cases(work):
            return [(name, work, 'Почему изменился NPV?', 'analysis', {}) for name in ('first', 'second')], {}

        with patch.dict(os.environ), patch.object(server, 'DATA', self.data), redirect_stdout(output), \
                patch.object(assistant_conversations, 'conversation_cases', side_effect=cases):
            server.publish(self.folder, self.workspace)
            assistant_conversations.run(args)
        rows = [json.loads(line) for line in output.getvalue().splitlines()]
        self.assertEqual(sorted(row['index'] for row in rows), [1, 2])
        for row in rows:
            answer = row['answer']
            self.assertEqual(answer['analysisId'], self.workspace['report']['analysisId'])
            self.assertTrue(answer['facts'][0]['sources'])

    def test_history_roundtrip_and_switches_scenario_without_cpp(self):
        work = self.workspace
        raw = pack(self.folder, work['periods'], 'synthetic', 'parallel_down')
        folder = self.data / 'roundtrip'
        folder.mkdir()
        with patch('service.integration.run', side_effect=AssertionError('Should not invoke C++ again')):
            details = unpack(raw, folder, self.update)
            self.assertEqual(details['portfolioSource'], 'synthetic')
            self.assertEqual(details['scenario'], 'parallel_down')
            last = details['periods'][-1]
            target = next(x['delta'] for x in last['scenarios'] if x['code'] == 'parallel_down')
            values = read_rows(folder / 'dataset.csv')
            self.assertAlmostEqual(sum(float(r['stress_delta']) for r in values if r['date'] == last['date']),
                                   target, places=6)
            self.assertEqual(details['periods'][-1]['sha256'], work['periods'][-1]['sha256'])
            with patch.object(server, 'DATA', self.data):
                panel = server.extract_csv(server.text_of(folder))
                for code in CODES[1:]:
                    imported = server.compute(folder, panel, {'id': folder.name, **details},
                                              {'mode': 'valuation', 'target': 'stress_delta', 'scenario': code})
                    report = imported['report']
                    self.assertEqual(report['scenario'], code)
                    expected = next(line['delta'] for line in work['periods'][-1]['scenarios'] if line['code'] == code)
                    self.assertAlmostEqual(report['end'], expected, places=6)

    def test_explicit_bank_import_takes_precedence_over_the_manifest(self):
        raw = pack(self.folder, self.workspace['periods'], 'synthetic')
        with TemporaryDirectory() as name, patch.object(server, 'DATA', Path(name)):
            imported = server.import_history(base64.b64encode(raw).decode(), self.update, provenance='bank')
            request = {'kind': 'structure', 'workspaceId': imported['id'], 'analysisId': imported['report']['analysisId']}
            with patch('service.structure_ml.synthetic_sample', side_effect=AssertionError('No synthetic fallback')):
                checked = server.analysis_task(request, diagnostics=True)
            study = checked['report']['structureML']
            self.assertEqual(study['status'], 'insufficient')
            self.assertFalse(study['synthetic'])
            self.assertEqual(study['observations'], 1)
            self.assertNotIn('local', study)
            self.assertEqual(study['curveComparison']['policy'], 'eachOpening')
            self.assertGreater(study['curveComparison']['maxAbsoluteDfGap'], 0)
            self.assertAlmostEqual(study['actualChange'], imported['report']['change'], places=6)
            self.assertGreater(study['termRatio']['end'], 0)
            with self.assertRaises(ValueError):
                server.analysis_task(request, diagnostics=True)
        self.assertEqual(imported['portfolioSource'], 'bank')
        self.assertEqual(imported['report']['dataSource'], 'bank')
        with patch.dict(os.environ, {'SPECTRUM_AI_BANK_FIELDS': ''}):
            self.assertEqual(policy(imported)[0], 'forbidden')

    def test_structure_study_uses_verified_opening_df_and_migrates_only_stale_results(self):
        with TemporaryDirectory() as name, patch.object(server, 'DATA', Path(name)):
            folder = Path(name) / self.workspace['id']
            copytree(self.folder, folder)
            previous = {**self.workspace['report'], 'structureML': {'status': 'exploratory', 'methodVersion': 2}}
            server.publish(folder, {**self.workspace, 'report': previous})
            server.available_backup()
            report = server.current()['report']
            self.assertNotIn('structureML', report)
            self.assertEqual(report['balance'], previous['balance'])
            self.assertEqual(report['decimal'], previous['decimal'])
            saved = folder / 'reports' / (previous['analysisId'] + '.json')
            self.assertEqual(json.loads(saved.read_bytes())['structureML'], previous['structureML'])
            request = {'kind': 'structure', 'workspaceId': folder.name, 'analysisId': report['analysisId']}
            with patch('service.structure_ml.synthetic_sample', return_value=[]) as sampler:
                updated = server.analysis_task(request, diagnostics=True)['report']
                self.assertEqual(sampler.call_args.args[-1], load_snapshot(folder, report['before']).dfs['base'])
                self.assertEqual(updated['structureML']['curveComparison']['policy'], 'selectedOpening')
                self.assertEqual(updated['structureML']['methodVersion'], 4)
                self.assertEqual(updated['structureML']['curveComparison']['runId'], report['sources'][0]['runId'])
                server.available_backup()
                again = server.analysis_task({**request, 'analysisId': updated['analysisId']}, diagnostics=True)
                self.assertEqual(again['report']['analysisId'], updated['analysisId'])
                sampler.assert_called_once()

    def test_legacy_means_only_study_recalculates_once_and_preserves_old_export(self):
        with TemporaryDirectory() as name, patch.object(server, 'DATA', Path(name)):
            folder = Path(name) / self.workspace['id']
            copytree(self.folder, folder)
            old = {'methodVersion': 4, 'local': {'prediction': 10}}
            previous = {**self.workspace['report'], 'structureML': old}
            server.publish(folder, {**self.workspace, 'report': previous})
            request = {'kind': 'structure', 'workspaceId': folder.name, 'analysisId': previous['analysisId']}
            with patch.object(server, 'analyze_structure', return_value={**old, 'controlShap': {'model': 'linear'}}) as analyze:
                updated = server.analysis_task(request, diagnostics=True)['report']
                self.assertNotEqual(updated['analysisId'], previous['analysisId'])
                self.assertEqual(updated['decimal'], previous['decimal'])
                request['analysisId'] = updated['analysisId']
                self.assertEqual(server.analysis_task(request, diagnostics=True)['report']['analysisId'], updated['analysisId'])
                analyze.assert_called_once()
            saved = folder / 'reports' / (previous['analysisId'] + '.json')
            self.assertEqual(json.loads(saved.read_bytes())['structureML'], old)

    def test_mixed_book_reconciles_signed_cpp_values_and_explains_actual_cohorts(self):
        settings = {**SETTINGS, 'termMin': 1, 'termMax': 36, 'count': 120, 'monthly': 16,
                    'liabilityShare': 40, 'periods': 7}
        with patch.object(server, 'DATA', self.data):
            work = server.save_integration(settings, self.update)
        folder = self.data / work['id']
        base = work['report']
        first, last = (load_snapshot(folder, base[key]) for key in ('before', 'after'))
        for code in CODES:
            report = analyze_valuation(folder, work['periods'], scenario=code)
            sides = balance_report(folder, report)
            for key, item in sides.items():
                old = {k for k, v in first.sides.items() if v == key}
                new = {k for k, v in last.sides.items() if v == key}
                self.assertTrue(old - new and new - old and old & new)
                self.assertEqual(item['added']['count'], len(new - old))
                self.assertEqual(item['removed']['count'], len(old - new))
                self.assertGreater(item['added']['balance'], 0)
                self.assertGreater(item['removed']['balance'], 0)
                self.assertEqual(item['metrics'], base['balance'][key]['metrics'])
                totals = {field: Decimal(value) for field, value in item['decimal'].items()}
                parts = ('additions', 'exclusions', 'scheduled', 'calendar', 'revision', 'discount')
                self.assertLessEqual(abs(sum(totals[k] for k in parts) - totals['change']), TOLERANCE)
                if code == 'base':
                    with localcontext(prec=64):
                        self.assertEqual(totals['additions'], sum(last.actual[code][k] for k in new - old))
                        self.assertEqual(totals['exclusions'], -sum(first.actual[code][k] for k in old - new))
            self.assertAlmostEqual(sum(side['valuation']['change'] for side in sides.values()), report['change'], places=6)
        with patch.dict(os.environ, {'SPECTRUM_LLM_ENABLED': '0'}):
            answer = explain(work, 'Как изменились средневзвешенные ставки и сроки?')
            keys = {item['id'] for item in answer['facts'] if item['source'] == '#balance-detail'}
            self.assertTrue({'balance.asset.rate', 'balance.liability.rate', 'balance.asset.days', 'balance.liability.days'} <= keys)
            reader = Reader(analysis_sources(work), lambda _: {})
            page = reader.execute('read_section', {'section': 'factors', 'facet': 'balance'})
            indexed = {item['id']: item for item in page['facts']}
            self.assertEqual(len(indexed), 8)
            self.assertIn('14,5509 %', indexed['balance.asset.rate']['slots'].values())
            self.assertEqual(indexed['balance.liability.removed']['slots']['{{balance.liability.removed:count}}'], '2')
            question = 'Покажи выбывшие сделки по пассивам'
            context = server.assistant_context(work, folder, {'question': question}, 'analysis')
            self.assertTrue(context['private'])
            self.assertTrue(context['dealRows'])
            self.assertTrue(all(row['side'] == 'LIABILITY' and row['group'] == 'removed' for row in context['dealRows']))
        self.assertIn('Структура баланса', export(base, 'analysis.html', None)[0].decode())

        with patch.object(server, 'DATA', self.data):
            studied = server.analysis_task({'kind': 'structure', 'workspaceId': work['id'],
                                            'analysisId': base['analysisId']}, diagnostics=True)
        report = studied['report']
        self.assertEqual((base['decimal'], base['balance']), (report['decimal'], report['balance']))
        result = report['structureML']
        local = result['local']
        sides = base['balance']
        self.assertAlmostEqual(local['principal'], sides['ASSET']['metrics']['balance']['change']
                               - sides['LIABILITY']['metrics']['balance']['change'], places=6)
        self.assertAlmostEqual(local['principal'] + local['correction'] + local['residual'],
                               result['fixedChange'], places=6)
        self.assertAlmostEqual(result['fixedChange'] + result['repricing'], base['change'], places=6)
        self.assertTrue(any('непрерывное дисконтирование' in w and 'синтетические' in w
                            for w in result['warnings']))
        self.assertFalse(any('годовое дисконтирование' in w for w in result['warnings']))
        html = export(report, 'analysis.html', None)[0].decode()
        for text in ['Поправка на проценты', 'Базовая поправка', 'Необъяснённый остаток']:
            self.assertIn(text, html)
        page = Reader(analysis_sources(studied), lambda _: {}).execute(
            'read_section', {'section': 'ml', 'facet': 'balance_model'})
        indexed = {item['id']: item for item in page['facts']}
        for key in ('principal', 'correction', 'prediction', 'residual', 'residualPercent'):
            self.assertIn('{{model.balance.result:' + key + '}}', indexed['model.balance.result']['slots'])
        with patch.dict(os.environ, {'SPECTRUM_LLM_ENABLED': '0'}):
            answer = explain(studied, 'Что означает поправка в модели баланса?')
            self.assertIn('model.balance.result', {item['id'] for item in answer['facts']})
            curves = explain(studied, 'Какие нелинейные зависимости выявила модель структуры баланса?')
            found = [fact for fact in curves['facts'] if fact['id'].startswith('model.balance.ale_')]
            self.assertTrue(found)
            self.assertTrue(all(fact['source'] == '#structure-study' and 'не подтверждена' in fact['text']
                                for fact in found))
            if any(row['treeMae'] >= row['additiveMae'] for row in result['additive']):
                self.assertFalse(any(row['stable'] for row in result['interactions']))

    def test_history_hashes_detect_a_changed_calculator_file_and_support_legacy_manifest(self):
        work = self.workspace
        raw = pack(self.folder, work['periods'], 'synthetic')
        stamp = work['periods'][-1]['date']
        with ZipFile(BytesIO(raw)) as original:
            for unchanged in (True, False):
                output = BytesIO()
                with ZipFile(output, 'w', compression=ZIP_DEFLATED) as archive:
                    for member in original.namelist():
                        content = original.read(member)
                        if unchanged and member == 'manifest.json':
                            manifest = json.loads(content)
                            for item in manifest['dates']:
                                del item['fileSha256']
                            content = json.dumps(manifest)
                        elif not unchanged and member == f'{stamp}/{FILES[2]}':
                            content += b'\n'
                        archive.writestr(member, content)
                with TemporaryDirectory() as name, patch.object(server, 'DATA', Path(name)):
                    if unchanged:
                        legacy = unpack(output.getvalue(), Path(name), self.update)
                        self.assertEqual(legacy['periods'][-1]['runId'], work['periods'][-1]['runId'])
                    else:
                        encoded = base64.b64encode(output.getvalue()).decode()
                        with self.assertRaisesRegex(ValueError, 'контрольная сумма'):
                            server.import_history(encoded, self.update)
                        self.assertEqual(list(Path(name).iterdir()), [])

    def test_published_instrument_pages_are_snapshot_bound(self):
        work = self.workspace
        report = work['report']
        page = server.instrument_page(self.folder, report, {'group': ['added'], 'sort': ['id']})
        self.assertEqual(page['total'], report['added'])
        self.assertTrue(all(row['group'] == 'added' and row['start'] == '0' for row in page['rows']))
        self.assertEqual(server.instrument_page(self.folder, report, {'q': ['нет такого ID']})['rows'], [])
        self.assertEqual(server.instrument_page(self.folder, report, {'page': ['999']})['page'], 2)

    def test_import_digest_survives_profile_edits_and_rejects_replaced_table(self):
        with TemporaryDirectory() as name, patch.object(server, 'DATA', Path(name)):
            text = 'date,id,y\n2026-01-31,A,1\n2026-02-28,A,2\n'
            work = server.import_dataset(text, 'input.csv')
            folder = Path(name) / work['id']
            settings = {'workspaceId': work['id'], 'dateColumn': 'date', 'idColumn': 'id', 'target': 'y'}
            analyzed = server.analysis_task(settings)
            self.assertEqual(work['datasetSha256'], analyzed['report']['datasetSha256'])
            (folder / 'dataset.csv').write_text(text.replace(',2', ',3'))
            with self.assertRaisesRegex(ValueError, 'Таблица изменилась'):
                server.analysis_task(settings)

    def test_selection_reuse_is_bound_to_runtime_and_analysis_settings(self):
        with TemporaryDirectory() as name, patch.object(server, 'DATA', Path(name)):
            text = 'date,id,y,x,exposure,alternative\n' + '\n'.join(
                f'2026-{month:02d}-25,{index},{(index + month) % 17 * 3 + .2 * (index % 5)},'
                f'{(index + month) % 17},{index % 7 + 1},{index % 5 + 2}'
                for month in range(1, 8) for index in range(28))
            work = server.import_dataset(text, 'input.csv')
            folder, panel = Path(name) / work['id'], server.extract_csv(text)
            settings = {'dateColumn': 'date', 'idColumn': 'id', 'target': 'y', 'mode': 'ml', 'features': ['x'],
                        'aggregation': 'weighted_mean', 'weightColumn': 'exposure'}
            initial = server.compute(folder, panel, work, settings)
            report = initial['report']
            revision, canonical = report['analysisId'], report['settings']
            for candidate, requested, ref, reused in [
                (initial, canonical, revision, True),
                (initial, {**canonical, 'weightColumn': 'alternative'}, revision, False),
                (initial, {**canonical, 'before': '2026-05-25'}, revision, False),
                ({**initial, 'report': {**report, 'selectionVersion': 'prior-runtime'}}, canonical, revision, False),
                (initial, canonical, '0' * 32, False),
            ]:
                with self.subTest(settings=requested, revision=ref):
                    result = server.compute(folder, panel, candidate, requested, revision=ref)['report']
                    self.assertIs(result['selectionReused'], reused)

    def test_demo_bundle_validates_digests_and_preserves_a_modified_local_file(self):
        with TemporaryDirectory() as name:
            folder = Path(name)
            restore_market(folder, server.atomic_write)
            self.assertEqual(len(list(folder.glob('*.json'))), 7)
            restore_market(folder, server.atomic_write)
            saved = folder / '2026-10-30.json'
            saved.write_bytes(b'local edits')
            with self.assertRaisesRegex(ValueError, 'изменён'):
                restore_market(folder, server.atomic_write)
            self.assertEqual(saved.read_bytes(), b'local edits')
            altered = folder / 'altered.zip'
            with ZipFile(BUNDLE) as original, ZipFile(altered, 'w') as archive:
                for member in original.namelist():
                    content = original.read(member)
                    archive.writestr(member, content + b'\n' if member == saved.name else content)
            saved.unlink()
            with self.assertRaisesRegex(ValueError, 'Контрольная сумма'):
                restore_market(folder, server.atomic_write, altered)
            self.assertFalse(saved.exists())

    def test_cash_details_replay_changed_contract_and_reconcile_base_and_stress(self):
        work = self.workspace
        periods = work['periods'][-2:]
        before, after = [item['date'] for item in periods]
        with TemporaryDirectory(dir=self.data) as name:
            folder = Path(name)
            for day in (before, after):
                copytree(self.folder / day, folder / day)
            initial = load_snapshot(folder, before)
            source = folder / after / FILES[0]
            rows = read_rows(source, ';')
            deal = next(row for row in rows if row['deal_id'] in initial.sides and
                        row['rate_type_cd'] == 'FIXED' and row['discriminator'] == 'ANN')
            deal['current_principal_amt'] = str((Decimal(deal['current_principal_amt']) * Decimal('.95')).quantize(Decimal('.01')))
            deal['interest_rate'] = str(Decimal(deal['interest_rate']) + Decimal('.01'))
            deal['maturity_dttm'] = (date.fromisoformat(deal['maturity_dttm']) + timedelta(days=90)).isoformat()
            write_rows(source, rows, rows[0].keys(), ';')
            output = folder / after / 'core'
            run([str(core_path()), '--input', str(source), '--output-dir', str(output), '--threads', '2',
                 '--projection', str(folder / after / 'curves/cbkey1m.csv')])
            curves = json.loads((folder / after / FILES[-1]).read_bytes(), parse_float=Decimal)
            discount_flows(output, source, curves, 'all')
            # The replay produced a new snapshot. Register its checksums before attributing it.
            periods = [periods[0], load_snapshot(folder, after).source]

            for scenario in ('base', 'parallel_up'):
                report = analyze_valuation(folder, periods, scenario=scenario)
                detail = calculate_cash_details(folder, report, self.update)
                with self.subTest(scenario=scenario):
                    parts = {part['key']: Decimal(part['decimal']) for part in detail['parts']}
                    self.assertEqual(detail['covered'], report['matched'])
                    self.assertEqual(detail['recalculations'], 9)
                    for key in ('paid_principal', 'calendar_shift', 'balance', 'rate', 'schedule'):
                        self.assertGreater(abs(parts[key]), TOLERANCE)
                    self.assertLess(abs(sum(parts.values()) - Decimal(report['decimal']['cash'])), TOLERANCE)
                    self.assertEqual(parts['undivided'], 0)
            with patch('service.cash_details.core_path', side_effect=ValueError('Нет C++')):
                limited = calculate_cash_details(folder, report, self.update)
            self.assertEqual(limited['covered'], 0)
            self.assertEqual(limited['excluded'][0]['count'], report['matched'])
            self.assertLess(abs(sum(Decimal(part['decimal']) for part in limited['parts']) - Decimal(report['decimal']['cash'])), TOLERANCE)

    def test_diagnostics_persist_with_the_revision_and_exports_escape_report_text(self):
        work = self.workspace
        revision = {'workspaceId': work['id'], 'analysisId': work['report']['analysisId']}
        with patch.object(server, 'DATA', self.data):
            server.publish(self.folder, work)
            detailed = server.analysis_task(revision, diagnostics=True)
        report = detailed['report']
        detail = report['cashDetails']
        self.assertEqual(report['analysisId'], revision['analysisId'])
        self.assertEqual(detail['covered'], report['matched'])
        self.assertEqual(detail['newlyIssued']['count'], report['added'])
        with patch.dict(os.environ, {'SPECTRUM_LLM_ENABLED': '0'}):
            answer = explain(detailed, 'Как повлияли погашения?')
        self.assertEqual(answer['facts'][0]['id'], 'cash.paid_principal')
        self.assertEqual(answer['facts'][0]['source'], '#cash-details')
        exact_gap = '-0.0000000000000123456789'
        report = {**report, 'labels': {report['target']: '<img src=x onerror=alert(1)>'},
                  'decimal': {**report['decimal'], 'reconciliation': exact_gap}}
        content, mime = export(report, 'analysis.html', answer)
        html = content.decode()
        self.assertEqual(mime, 'text/html')
        self.assertNotIn('<img', html)
        self.assertIn('&lt;img', html)
        self.assertIn('Детализация денежных потоков', html)
        self.assertIn('Пояснение по проверенным фактам', html)
        self.assertIn(exact_gap, html)
        attribution, _ = export(report, 'factors.csv')
        self.assertIn(exact_gap, attribution.decode('utf-8-sig'))
        content, mime = export(report, 'cash-details.csv')
        rows = list(csv.DictReader(StringIO(content.decode('utf-8-sig'))))
        self.assertEqual(mime, 'text/csv')
        self.assertEqual(len(rows), len(detail['parts']))
        self.assertEqual(rows[0]['value'], detail['parts'][0]['decimal'])
        with self.assertRaises(FileNotFoundError):
            export(work['report'], 'cash-details.csv')

    def test_snapshot_rejects_missing_buckets_and_duplicate_id(self):
        existing = self.workspace['periods'][-1]['date']
        before = self.folder / existing
        with TemporaryDirectory() as temp:
            root = Path(temp)
            day = root / existing
            for key in FILES:
                path = day / key
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes((before / key).read_bytes())
            path = day / FILES[0]
            original = path.read_text()
            path.write_text(original + original.splitlines()[1] + '\n')
            with self.assertRaisesRegex(ValueError, 'повторный ID'):
                load_snapshot(root, existing)
            path.write_text(original)
            curves = day / FILES[-1]
            payload = json.loads(curves.read_bytes())
            for curve in payload['curves']:
                curve['points'].pop()
            curves.write_text(json.dumps(payload))
            with self.assertRaisesRegex(ValueError, 'бакеты'):
                load_snapshot(root, existing)

    def test_reports_both_upstream_errors_without_publishing(self):
        with TemporaryDirectory() as temp:
            data = Path(temp)
            with patch('service.integration.CurvesClient.result', side_effect=CurvesError('Нет публикации MOEX')):
                with self.assertRaisesRegex(ValueError, 'Нет публикации'):
                    portfolio_history({**SETTINGS, 'demoCurves': False}, data, self.update)
            with patch('service.integration.core_path', side_effect=ValueError('Калькулятор не найден')):
                with self.assertRaisesRegex(ValueError, 'Калькулятор не найден'):
                    portfolio_history(SETTINGS, data, self.update)

    def test_unsupported_default_settings_and_existing_result_are_safe(self):
        work = self.workspace
        with patch.object(server, 'DATA', self.data):
            panel = server.extract_csv(server.text_of(self.folder))
            server.publish(self.folder, work)
            with self.assertRaisesRegex(ValueError, 'NPV или ΔPV'):
                server.compute(self.folder, panel, work, {'mode': 'valuation', 'target': 'interest12'})
            self.assertEqual(server.current()['report']['analysisId'], work['report']['analysisId'])
            with self.assertRaises(server.StaleReport):
                server.active_revision(work, {'analysisId': 'e' * 32})


if __name__ == '__main__':
    unittest.main()
