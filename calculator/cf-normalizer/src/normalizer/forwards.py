"""One shared daily CBKEY1M proxy from observed zero yields, independent of PV buckets."""

from bisect import bisect_left
import calendar
import csv
from datetime import date, timedelta
import hashlib
from html.parser import HTMLParser
from http.client import HTTPException
import json
import math
from pathlib import Path
import sys
from urllib.parse import urlencode
from urllib.request import urlopen

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import polars as pl

from normalizer.curves import CurvesClient, CurvesError


class _YieldTable(HTMLParser):
    """Read the dated row and its tenor headers from the CBR ZCYC table."""

    def __init__(self, day):
        super().__init__()
        self.day = day.strftime("%d.%m.%Y")
        self.in_table = False
        self.cell = None
        self.row = []
        self.points = None

    def handle_starttag(self, tag, attrs):
        if tag == "table":
            self.in_table = "data" in (dict(attrs).get("class") or "").split()
            self.tenors = []
        if not self.in_table:
            return
        if tag == "tr":
            self.row = []
        if tag in ("td", "th"):
            self.header = tag == "th"
            self.cell = ""

    def handle_data(self, data):
        if self.cell is not None:
            self.cell += data

    def handle_endtag(self, tag):
        if not self.in_table:
            return
        if tag == "table":
            self.in_table = False
        elif tag in ("td", "th") and self.cell is not None:
            self.row.append(self.cell.strip().replace(",", "."))
            self.cell = None
        elif tag == "tr" and self.row:
            if not self.header and self.row[0] == self.day:
                if self.points is not None or len(self.row) != len(self.tenors) + 1:
                    raise CurvesError("Неоднозначная таблица КБД Банка России.")
                self.points = list(zip(self.tenors, map(float, self.row[1:]), strict=True))
            elif self.header and all(value.replace(".", "", 1).isdigit() for value in self.row):
                self.tenors = list(map(float, self.row))


def cbr_rates(day: date):
    stamp = day.strftime("%d.%m.%Y")
    query = urlencode({"UniDbQuery.Posted": "True", "UniDbQuery.From": stamp, "UniDbQuery.To": stamp})
    table = _YieldTable(day)
    try:
        with urlopen("https://www.cbr.ru/hd_base/zcyc_params/?" + query, timeout=8) as response:
            page = response.read(2_000_001)
            if len(page) > 2_000_000 or not response.url.startswith("https://www.cbr.ru/"):
                raise CurvesError("Неожиданный ответ Банка России.")
            table.feed(page.decode("utf-8"))
            table.close()
    except (OSError, HTTPException, ValueError) as exc:
        raise CurvesError(f"Не удалось загрузить КБД Банка России за {day}: {exc}") from exc
    if not table.points:
        raise CurvesError(f"Нет КБД Банка России за {day}.")
    return table.points


def next_month(day):
    year, month = divmod(day.year * 12 + day.month, 12)
    return date(year, month + 1, min(day.day, calendar.monthrange(year, month + 1)[1]))


def daily_forwards(report, maturity, points):
    previous = 0
    for tenor, rate in points:
        if not (math.isfinite(tenor) and tenor > previous and math.isfinite(rate)):
            raise CurvesError("Нужны возрастающие положительные сроки и конечные ставки КБД.")
        previous = tenor
    if len(points) < 2:
        raise CurvesError("Для прогноза нужны минимум две точки КБД.")
    times = [t for t, _ in points]
    rates = [percent / 100 for _, percent in points]

    def zero(t):
        i = bisect_left(times, t)
        if i == 0:
            return rates[0]
        if i == len(times):
            return rates[-1]
        return rates[i-1] + (rates[i] - rates[i-1]) * (t - times[i-1]) / (times[i] - times[i-1])

    for days in range(1, (maturity - report).days + 1):
        fixing = report + timedelta(days=days)
        a = days / 365
        b = (next_month(fixing) - report).days / 365
        # Simple one-month forward from DF(a)/DF(b), with continuous zero yields.
        forward = math.expm1(zero(b) * b - zero(a) * a) / (b - a)
        if not math.isfinite(forward):
            raise CurvesError("Неконечная форвардная ставка.")
        yield fixing, forward


def prepare_projection(deals: "pl.LazyFrame", directory: Path, client: CurvesClient | None):
    """Only request public data for eligible v3 loans or subsidies, once per portfolio."""
    import polars as pl

    if "v3_terms" not in deals.collect_schema():
        return None, None
    floating = (
        ((pl.col("rate_type_cd") == "FLOAT") & (pl.col("base_indicator") == "CBKEY1M"))
        | ((pl.col("sub_rate_type_cd") == "FLOAT") & (pl.col("sub_float_indicator") == "CBKEY1M"))
    )
    start, end, maturity = deals.filter(floating).select(
        pl.col("report_dttm").min(), pl.col("report_dttm").max().alias("end"),
        pl.col("maturity_dttm").max()).collect().row(0)
    if start is None:
        return None, None
    source = "moex" if client else "cbr-zcyc"
    try:
        if start != end:
            raise CurvesError("Разные отчётные даты требуют отдельных прогнозов.")
        report = date.fromisoformat(str(start))
        last = date.fromisoformat(str(maturity))
        if last <= report:
            raise CurvesError("Нет будущих дат для прогноза.")
        points = client.input_rates(report) if client else cbr_rates(report)
        rows = list(daily_forwards(report, last, points))
    except (ValueError, OverflowError) as exc:
        if client:
            raise CurvesError(f"Ошибка прогноза CBKEY1M: {exc}") from exc
        print(f"Предупреждение: {exc} Для будущих фиксаций применён постоянный индекс.", file=sys.stderr)
        return None, {"source": source, "status": "flat", "reason": str(exc)}

    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "cbkey1m.csv"
    with path.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.writer(stream, lineterminator="\n")
        writer.writerow(("date", "value"))
        writer.writerows((day, f"{rate:.12f}") for day, rate in rows)
    beyond = (next_month(last) - report).days / 365 > points[-1][0]
    if beyond:
        print("Прогноз выходит за последний срок КБД. Далее используется ставка последней точки.",
              file=sys.stderr)
    print(f"Прогноз CBKEY1M по КБД {source} за {report}: {path}")
    return path, {
        "source": source, "status": "projected", "reportDate": str(report), "through": str(last),
        "method": "linear-zero-act365-1m-v1", "beyondLastTenor": beyond,
        "points": [{"tenorYears": t, "ratePercent": r} for t, r in points],
        "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
    }


def record_projection(core_dir, reference):
    path = core_dir / "run_manifest.json"
    manifest = json.loads(path.read_text(encoding="utf-8"))
    manifest["cbkey1m"] = reference
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)
