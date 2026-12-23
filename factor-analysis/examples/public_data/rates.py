"""Independent check of RUB rates using non-overlapping term shares, not bank stocks."""
import json
from statistics import mean

import openpyxl

from .banks import ROOT


def check(name):
    wb = openpyxl.load_workbook(ROOT / (name + '.xlsx'), data_only=True, read_only=True)
    rates = wb['ставки_руб']
    shares, = [sheet for sheet in wb if sheet.title.endswith('труктура_руб')]
    # Up to 30 days including demand, 31–90, 91–180, 181–365; 1–3 and >3 years.
    columns = [0, 2, 4, 5, 6, 7, 9, 10, 11] if name == 'deposits' else list(range(10))
    groups = {'short': ([1, 2, 3, 4], 5), 'long': ([6, 7], 8)}
    if name == 'loans_ind_new':
        groups['total'] = ([1, 2, 3, 4, 6, 7], 9)
    errors = {key: [] for key in groups}
    months, gaps = [], []
    for r, s in zip(rates.iter_rows(min_row=6, values_only=True), shares.iter_rows(min_row=6, values_only=True)):
        if not isinstance(r[0], str) or not r[0][-4:].isdigit():
            continue
        if r[0] != s[0]:
            raise ValueError('Different months for rates and shares')
        months.append(r[0])
        if all(isinstance(s[columns[i]], (int, float)) for i in [1, 2, 3, 4, 6, 7]):
            gaps.append(abs(sum(s[columns[i]] for i in [1, 2, 3, 4, 6, 7]) - 100))
        for key, (fields, total) in groups.items():
            idx = [columns[i] for i in fields]
            published = r[columns[total]]
            if not all(isinstance(v, (int, float)) for v in [published, *(r[i] for i in idx), *(s[i] for i in idx)]):
                continue
            weight = sum(s[i] for i in idx)
            if weight > 0:
                estimate = sum(r[i] * s[i] for i in idx) / weight
                errors[key].append(abs(estimate - published))
    wb.close()
    return dict(first=months[0], last=months[-1], months=len(months), shareChecks=len(gaps),
                maxShareGapPP=max(gaps), errorsPP={k: dict(n=len(v), mean=mean(v), max=max(v)) for k, v in errors.items()})


if __name__ == '__main__':
    data = {name: check(name) for name in ('loans_ind_new', 'loans_nonfin', 'deposits')}
    print(data)
    (ROOT / 'rates-results.json').write_text(json.dumps(data, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
