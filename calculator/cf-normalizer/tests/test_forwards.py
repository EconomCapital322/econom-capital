from datetime import date
from decimal import Decimal, localcontext
import io
import math

import polars as pl
import pytest

from normalizer.curves import CurvesClient, CurvesError
from normalizer.forwards import cbr_rates, daily_forwards, next_month, prepare_projection

DAY = date(2024, 1, 1)


def test_one_month_forward_uses_two_discount_dates():
    assert next_month(date(2024, 1, 31)) == date(2024, 2, 29)
    assert next_month(date(2023, 12, 31)) == date(2024, 1, 31)
    day = date(2024, 1, 31)
    curve = [(30 / 365, 6), (88 / 365, 10)]
    rates = dict(daily_forwards(DAY, day, curve))
    assert DAY not in rates
    assert rates[day] == pytest.approx((math.exp((.08 * 59 - .06 * 30) / 365) - 1) * 365 / 29)


def test_moex_first_fixing_before_first_tenor():
    report, fixing = date(2022, 8, 31), date(2022, 9, 1)
    points = [(0.25, 7.7065), (0.5, 7.6819)]
    with localcontext() as context:
        context.prec = 40
        period = Decimal(30) / Decimal(365)
        expected = ((Decimal("0.077065") * period).exp() - 1) / period
    assert next(daily_forwards(report, fixing, points)) == (
        fixing, pytest.approx(float(expected), abs=1e-14, rel=0),
    )


@pytest.mark.parametrize("points", [[], [(1, 10)], [(1, 5), (1, 6)], [(0, 5), (1, 6)],
                                    [(1, 7), (.5, 6)], [(1, 8), (2, math.nan)]])
def test_bad_points(points):
    with pytest.raises(CurvesError):
        list(daily_forwards(DAY, date(2024, 1, 2), points))


def test_cbr_requires_exact_date_and_units(monkeypatch):
    def response(url, timeout):
        data = io.BytesIO(b'''<table class="data spaced"><tr><th>0,25</th><th>5</th></tr>
          <tr><td><a>01.01.2024</a></td><td>7,42</td><td>8,5</td></tr></table>''')
        data.url = url
        return data

    monkeypatch.setattr("normalizer.forwards.urlopen", response)
    assert cbr_rates(DAY) == [(.25, 7.42), (5, 8.5)]
    with pytest.raises(CurvesError):
        cbr_rates(date(2024, 1, 2))


def portfolio():
    return pl.LazyFrame({"v3_terms": ["1"], "report_dttm": [DAY], "maturity_dttm": [date(2024, 5, 1)],
                         "base_indicator": ["CBKEY1M"], "rate_type_cd": ["FLOAT"],
                         "sub_rate_type_cd": [None], "sub_float_indicator": [None]})


def test_api_before_bucketing_and_fixed_skips_download(tmp_path, monkeypatch):
    client = CurvesClient("https://example.org")
    calls = []
    data = {"source": "moex", "dataProvenance": "market", "reportDate": str(DAY), "available": True,
            "points": [{"tenorYears": Decimal(".25"), "ratePercent": 7}, {"tenorYears": 10, "ratePercent": 9}]}

    def request(path):
        calls.append(path)
        return data, b""

    monkeypatch.setattr(client, "request", request)
    fixed = portfolio().with_columns(rate_type_cd=pl.lit("FIXED"))
    assert prepare_projection(fixed, tmp_path, client) == (None, None)
    path, ref = prepare_projection(portfolio(), tmp_path, client)
    assert path.is_file() and ref["source"] == "moex"
    assert calls == ["/input-rates?reportDate=2024-01-01"]
    for field, value in [("reportDate", "2024-01-02"), ("available", False),
                         ("dataProvenance", "synthetic"), ("source", "other"), ("points", [])]:
        previous = data[field]
        data[field] = value
        with pytest.raises(CurvesError):
            prepare_projection(portfolio(), tmp_path, client)
        data[field] = previous
