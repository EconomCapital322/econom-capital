"""Accounting bridge for sum and quotient metrics, independent of the predictive model."""

from dataclasses import dataclass
from decimal import Decimal, localcontext
from math import fsum, isfinite, ulp

from .panel import number, number_text

LABELS = {'sum': 'Сумма', 'mean': 'Среднее', 'weighted_mean': 'Взвешенное среднее',
          'ratio': 'Отношение сумм', 'share': 'Доля, %'}
ZERO, ONE = Decimal(0), Decimal(1)
CANCELLATION_LIMIT = Decimal('1e-12')
# Keep cents and subnormal CSV values when up to 20,000 large rows cancel.
SUM_PRECISION = 350


def represent(value):
    converted = float(value)
    if not isfinite(converted) or abs(converted) > 1e100:
        raise ValueError('Масштаб числителя или знаменателя выходит за числовой диапазон анализа.')
    return converted


def exact_value(raw):
    if number(raw) is None:
        return None
    value = Decimal(number_text(raw))
    if value and abs(value) < Decimal('1e-100'):
        raise ValueError('Значение вне рабочего диапазона агрегации. Укажите числа по модулю от 10⁻¹⁰⁰.')
    return value


@dataclass(frozen=True)
class Totals:
    numerator: Decimal
    denominator: Decimal
    absolute_denominator: Decimal

    @property
    def usable(self):
        return abs(self.denominator) > CANCELLATION_LIMIT * self.absolute_denominator


@dataclass(frozen=True)
class Aggregation:
    kind: str
    column: str | None = None

    @classmethod
    def read(cls, panel, settings):
        kind = settings.get('aggregation', 'sum')
        if not isinstance(kind, str) or kind not in LABELS:
            raise ValueError('Выберите доступный способ агрегации показателя.')
        if kind in ('sum', 'mean'):
            return cls(kind)
        field = 'weightColumn' if kind == 'weighted_mean' else 'denominatorColumn'
        column = settings.get(field)
        if not isinstance(column, str) or not column or column in (
                settings.get('dateColumn'), settings.get('idColumn'), settings.get('target')):
            raise ValueError('Выберите отдельную числовую колонку весов или знаменателя.')
        if panel.column(column).kind != 'numeric':
            raise ValueError('Вес или знаменатель должен быть числовой колонкой.')
        return cls(kind, column)

    @property
    def scale(self):
        return Decimal(100) if self.kind == 'share' else ONE

    @property
    def weighted(self):
        return self.kind == 'weighted_mean'

    def prepare(self, rows, target):
        if self.kind == 'sum':
            for row in rows:
                row['metricValue'] = Decimal(number_text(row['values'][target])) if row['observed'] else ZERO
            return
        with localcontext() as context:
            context.prec = 50
            for row in rows:
                values = row['values']
                observed = exact_value(values[target])
                denominator = ONE if self.column is None else exact_value(values[self.column])
                if denominator is None:
                    raise ValueError(f'{row["date"]}. Заполните все значения колонки веса или знаменателя.')
                if self.weighted and denominator < ZERO:
                    raise ValueError(f'{row["date"]}. Веса для взвешенного среднего должны быть неотрицательными.')
                if self.kind == 'share' and not ZERO <= observed <= denominator:
                    raise ValueError(f'{row["date"]}. Для доли нужны неотрицательные величины и числитель не больше знаменателя.')
                row['metricValue'] = observed
                row['denominatorValue'] = denominator
                row['numeratorValue'] = observed * denominator if self.weighted else observed

    def totals(self, rows):
        with localcontext() as context:
            context.prec = SUM_PRECISION if self.kind == 'sum' else 50
            if self.kind == 'sum':
                return Totals(sum((row['metricValue'] for row in rows), ZERO), ONE, ONE)
            return Totals(sum((row['numeratorValue'] for row in rows), ZERO),
                          sum((row['denominatorValue'] for row in rows), ZERO),
                          sum((abs(row['denominatorValue']) for row in rows), ZERO))

    def value(self, total):
        with localcontext() as context:
            context.prec = SUM_PRECISION if self.kind == 'sum' else 50
            return self.scale * total.numerator / total.denominator

    def prediction_error(self, total, rows, errors):
        if not total.usable:
            return None
        if self.weighted:
            return represent(fsum(float(row['denominatorValue'] / total.denominator) * error
                                  for row, error in zip(rows, errors, strict=True)))
        return represent(float(self.scale / total.denominator) * fsum(errors))

    def bridge(self, first_total, last_total, first, last, added, removed):
        if self.kind == 'sum':
            with localcontext() as context:
                context.prec = SUM_PRECISION
                start, end = first_total.numerator, last_total.numerator
                entry, exit_ = self.totals(added).numerator, -self.totals(removed).numerator
                common = self.totals(last).numerator - self.totals(first).numerator
                amounts = (start, end, end - start, entry, exit_, common)
                exact = {key: str(value) for key, value in zip(
                    ('start', 'end', 'change', 'additions', 'exclusions', 'observedMatchedChange'),
                    amounts, strict=True)}
                return Bridge(*map(represent, amounts), None, (), None, exact)
        with localcontext() as context:
            context.prec = 50
            first_d, last_d = first_total.denominator, last_total.denominator
            if not (first_total.usable and last_total.usable):
                raise ValueError('Для выбранной даты суммарный знаменатель равен нулю или теряет точность из-за компенсации.')
            start, end = self.value(first_total), self.value(last_total)
            rate_n = self.scale * (ONE / first_d + ONE / last_d) / 2
            rate_d = -self.scale * (first_total.numerator + last_total.numerator) / (2 * first_d * last_d)
            matched0, matched1 = self.totals(first), self.totals(last)
            entry, exit_ = self.totals(added), self.totals(removed)
            additions = rate_n * entry.numerator + rate_d * entry.denominator
            exclusions = -rate_n * exit_.numerator - rate_d * exit_.denominator
            model_groups, weighted_change = [], ZERO
            if self.weighted:
                for a, b in zip(first, last, strict=True):
                    model_groups.append(rate_n * (a['denominatorValue'] + b['denominatorValue']) / 2)
                    weighted_change += ((a['metricValue'] + b['metricValue']) / 2
                                        * (b['denominatorValue'] - a['denominatorValue']))
            else:
                model_groups = [rate_n] * len(first)
            observed = sum((scale * (b['metricValue'] - a['metricValue'])
                            for scale, a, b in zip(model_groups, first, last, strict=True)), ZERO)
            denominator = rate_d * (matched1.denominator - matched0.denominator)
            structural = []
            if self.weighted:
                structural.append(effect('weights_numerator', 'Веса в числителе', rate_n * weighted_change))
                structural.append(effect('weights_denominator', 'Веса в знаменателе', denominator))
            elif self.kind in ('ratio', 'share'):
                structural.append(effect('denominator_change', 'Знаменатель по общим наблюдениям', denominator))
            change = end - start
            known = [additions, exclusions, observed, *(Decimal(item['decimal']) for item in structural)]
            calculated = sum(known, ZERO)
            if abs(change - calculated) > Decimal('1e-39') * max(ONE, abs(change), *map(abs, known)):
                raise ValueError('Компоненты агрегации не сходятся с изменением показателя.')
            detail = {'kind': self.kind, 'label': LABELS[self.kind], 'column': self.column,
                      'before': {'numerator': str(first_total.numerator), 'denominator': str(first_d)},
                      'after': {'numerator': str(last_total.numerator), 'denominator': str(last_d)},
                      'numeratorMultiplier': str(rate_n), 'denominatorMultiplier': str(rate_d),
                      'denominatorSignChanged': first_d * last_d < ZERO,
                      'decimal': {key: str(value) for key, value in zip(
                          ('start', 'end', 'change', 'additions', 'exclusions', 'observedMatchedChange'),
                          (start, end, change, additions, exclusions, observed), strict=True)}}
            values = [represent(value) for value in (start, end, change, additions, exclusions, observed)]
            float_gap = fsum((*values[3:], *(item['value'] for item in structural), -values[2]))
            detail['representationGap'] = float_gap
            if abs(float_gap) > 8 * ulp(max(abs(values[0]), abs(values[1]), abs(values[2]))):
                # The exact bridge above is intact. Reconcile only the public floating-point values.
                structural.append(effect('representation_gap', 'Поправка округления представления',
                                         Decimal(str(-float_gap))))
            return Bridge(*values, [float(value) for value in model_groups], tuple(structural), detail)


def effect(key, label, value):
    return {'key': key, 'label': label, 'value': represent(value), 'decimal': str(value)}


@dataclass(frozen=True)
class Bridge:
    start: float
    end: float
    change: float
    additions: float
    exclusions: float
    observed: float
    multipliers: list[float] | None
    structural: tuple[dict, ...]
    detail: dict | None
    decimal: dict | None = None
