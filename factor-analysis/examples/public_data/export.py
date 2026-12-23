"""Only aggregate errors and input fingerprints are suitable for the repository."""
import csv
import json

from .banks import ROOT


def load(name):
    return json.loads((ROOT / name).read_text(encoding='utf-8'))


if __name__ == '__main__':
    with (ROOT / 'metrics.csv').open('w', encoding='utf-8', newline='') as file:
        out = csv.writer(file, lineterminator='\n')
        out.writerow(['source', 'unit', 'model', 'test', 'n', 'mae', 'rmse', 'r2', 'sum_change', 'residual'])
        for source in ('cbr', 'ffiec'):
            result = load(f'{source}-results.json')
            for name, scores in result['scores'].items():
                groups = dict(scores['periods'], pooled=scores, change=scores['matchedChange'])
                for label, row in groups.items():
                    out.writerow([source, result['unit'], name, label, row['rows'],
                                  *(round(row[k], 8) if row.get(k) is not None else ''
                                    for k in ('mae', 'rmse', 'r2', 'prediction', 'residual'))])
    manifest = load('manifest.json')
    lines = [entry['sha256'] + '  ' + name + '\n' for name, entry in sorted(manifest.items())
             if name.startswith(('101-', 'ffiec-')) and name.endswith(('.zip', '.rar'))
             or name in ('deposits.xlsx', 'loans_nonfin.xlsx', 'loans_ind_new.xlsx',
                         'mfplmon4_sample.txt', 'feds200628.csv')]
    (ROOT / 'inputs.sha256').write_text(''.join(lines), encoding='ascii', newline='')
