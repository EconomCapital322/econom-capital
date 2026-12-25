"""Download public files only. The CDR annual archives are handled by ffiec.mjs."""
from datetime import date
import hashlib
import json
import subprocess
from time import sleep

from .banks import ROOT

GNMA = 'https://www.ginniemae.gov'
FILES = {
    'mfplmon4_sample.txt': GNMA + '/s3/sites/default/files/disclosure_files/mfplmon4_sample.txt',
    'mf-layout.pdf': GNMA + '/s3/sites/default/files/disclosure_files/mfplmon4_layout.pdf',
    'layouts.json': GNMA + '/bulk-content/api/layouts-sample-files',
    'disclosure.json': GNMA + '/bulk-content/api/disclosure-data',
    'guide.pdf': GNMA + '/s3/sites/default/files/assets/pdfs/Automating_File_Download_Instructions_June2026.pdf',
    'freddie-layout.xlsx': 'https://www.freddiemac.com/fmac-resources/research/pdf/file_layout_july_2026.xlsx',
    'freddie-terms.pdf': 'https://capitalmarkets.freddiemac.com/crt/docs/pdfs/fre_terms_conditions_sflld.pdf',
    'feds200628.csv': 'https://www.federalreserve.gov/data/yield-curve-tables/feds200628.csv',
    '101-old.pdf': 'https://www.cbr.ru/Content/Document/File/149489/101-20230601.pdf',
    '101.pdf': 'https://www.cbr.ru/Content/Document/File/159279/101-20240201.pdf',
    **{f'{name}.xlsx': f'https://www.cbr.ru/vfs/statistics/pdko/int_rat/{name}.xlsx'
       for name in ('loans_ind_new', 'loans_nonfin', 'deposits')},
}
for index in range(42):
    year, month = divmod(2023 * 12 + 5 + index, 12)
    name = f'101-{date(year, month + 1, 1):%Y%m%d}.rar'
    FILES[name] = 'https://www.cbr.ru/vfs/credit/forms/' + name


def fetch():
    ROOT.mkdir(parents=True, exist_ok=True)
    records = {}
    urls = dict(FILES)
    for year in range(2001, 2027):
        name = f'ffiec-{year}.zip'
        if (ROOT / name).exists():
            urls[name] = 'https://cdr.ffiec.gov/public/PWS/DownloadBulkData.aspx'
    for name, url in urls.items():
        path = ROOT / name
        new = not path.exists()
        source = path.with_suffix('.part') if new else path
        if new:
            subprocess.run(['curl', '-fsSL', '--retry', '3', '--max-time', '180', '--proto', '=https',
                            '--output', str(source), url], check=True)
            sleep(1)
        with source.open('rb') as f:
            start = f.read(150)
            expected = {'.zip': b'PK', '.xlsx': b'PK', '.rar': b'Rar!', '.pdf': b'%PDF'}.get(path.suffix)
            if not start or (expected and not start.startswith(expected)) or b'<html' in start.lower():
                raise ValueError(f'Unexpected file format: {name}')
            f.seek(0)
            records[name] = dict(url=url, bytes=source.stat().st_size,
                                 sha256=hashlib.file_digest(f, 'sha256').hexdigest())
        if new:
            source.replace(path)
    (ROOT / 'manifest.json').write_text(json.dumps(records, indent=2) + '\n', encoding='utf-8')
    print(len(records), 'files,', sum(f['bytes'] for f in records.values()), 'bytes')


if __name__ == '__main__':
    fetch()
