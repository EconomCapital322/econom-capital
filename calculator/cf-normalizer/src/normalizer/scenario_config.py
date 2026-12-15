"""Validated, explicit inputs for a managed scenario valuation."""

import csv
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
import io
import json
import math
from pathlib import Path

from normalizer.curves import CODES
from normalizer.product_rules import PREPAYMENT_MODELS


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"Повторный ключ JSON: {key}")
        result[key] = value
    return result


def read_json(raw):
    def invalid(value):
        raise ValueError(f"Недопустимое число JSON: {value}")
    return json.loads(raw, parse_float=Decimal, parse_constant=invalid, object_pairs_hook=unique_object)


def fields(value, allowed, location):
    if not isinstance(value, dict):
        raise ValueError(f"{location}: ожидается объект JSON.")
    extra = value.keys() - set(allowed.split())
    if extra:
        raise ValueError(f"{location}: неизвестные поля {', '.join(sorted(extra))}.")


def iso_date(value):
    if not isinstance(value, str):
        raise ValueError("Ожидается дата в формате YYYY-MM-DD.")
    parsed = date.fromisoformat(value)
    if parsed.isoformat() != value:
        raise ValueError("Ожидается дата в формате YYYY-MM-DD.")
    return parsed


def coefficient(value, maximum=None):
    if type(value) not in (int, Decimal) or value < 0:
        raise ValueError("Параметр досрочки должен быть неотрицательным числом.")
    if maximum is not None and value > maximum:
        raise ValueError(f"Доля досрочки должна быть не выше {maximum}.")
    return Decimal(value)


@dataclass(frozen=True)
class PrepaymentRule:
    selector: str
    key: str
    model: str
    multiplier: Decimal | None
    rate: Decimal | None


@dataclass(frozen=True)
class Scenario:
    policy: str
    projection: Path | None
    multiplier: Decimal
    rules: tuple[PrepaymentRule, ...]


def load_config(path, mode, day, *, online):
    raw = path.read_bytes() if path else None
    config = read_json(raw) if raw is not None else {}
    fields(config, "mode report_date scenarios", "Конфигурация")
    if config.get("mode", mode) != mode:
        raise ValueError("Режим в CLI и конфигурации должен совпадать.")
    if iso_date(config.get("report_date", day.isoformat())) != day:
        raise ValueError("Отчётная дата конфигурации не совпадает с датой портфеля.")
    settings = config.get("scenarios", {})
    fields(settings, " ".join(CODES), "Сценарии")
    parsed = {}
    for code in CODES:
        item = settings.get(code, {})
        fields(item, "projection projection_policy projection_units prepayment_multiplier prepayment_rules", code)
        if mode == "discount_only" and code != "base" and item:
            raise ValueError("В discount_only входы денежных потоков задаются только для base.")
        filename = item.get("projection")
        policy = item.get("projection_policy", "file" if "projection" in item else
                          "existing_base" if code == "base" and online else "required")
        if policy not in ("required", "file", "existing_base", "flat"):
            raise ValueError(f"{code}: неизвестная политика прогноза.")
        if policy == "existing_base" and (code != "base" or not online):
            raise ValueError(f"{code}: existing_base требует base и API кривых.")
        projection = None
        if policy == "file":
            if not isinstance(filename, str) or not filename or item.get("projection_units") != "fraction":
                raise ValueError(f"{code}: укажите projection и projection_units=fraction.")
            projection = (path.parent / filename).resolve()
            validate_projection(projection.read_bytes(), day)
        elif "projection" in item or "projection_units" in item:
            raise ValueError(f"{code}: файл и единица ставки допустимы только для политики file.")

        multiplier = coefficient(item.get("prepayment_multiplier", 1))
        rules = item.get("prepayment_rules", [])
        if not isinstance(rules, list):
            raise ValueError(f"{code}: prepayment_rules должен быть списком.")
        selectors = set()
        parsed_rules = []
        for rule in rules:
            fields(rule, "deal_id portfolio_key model multiplier rate", code)
            selector = rule.keys() & {"deal_id", "portfolio_key"}
            parameters = rule.keys() & {"multiplier", "rate"}
            if len(selector) != 1 or len(parameters) != 1:
                raise ValueError(f"{code}: правило требует один селектор и один параметр.")
            selector = next(iter(selector))
            key = rule[selector]
            model = rule.get("model")
            if type(key) is not int or not isinstance(model, str) or model not in PREPAYMENT_MODELS:
                raise ValueError(f"{code}: укажите целочисленный ID и поддерживаемую модель досрочки.")
            if (selector, key, model if selector == "portfolio_key" else None) in selectors:
                raise ValueError(f"{code}: повторное правило досрочки для {selector}={key}.")
            selectors.add((selector, key, model if selector == "portfolio_key" else None))
            parsed_rules.append(PrepaymentRule(
                selector, str(key), model,
                coefficient(rule["multiplier"]) if "multiplier" in rule else None,
                coefficient(rule["rate"], 1) if "rate" in rule else None,
            ))
        parsed[code] = Scenario(policy, projection, multiplier, tuple(parsed_rules))
    return raw, parsed


def validate_projection(raw, report):
    with io.StringIO(raw.decode("utf-8-sig"), newline="") as stream:
        rows = csv.reader(stream, strict=True)
        if next(rows, []) != ["date", "value"]:
            raise ValueError("Ожидается CSV прогноза с колонками date,value.")
        previous = report
        for line, row in enumerate(rows, start=2):
            try:
                day, text = row
                when = iso_date(day)
                if when <= previous or not math.isfinite(float(text)):
                    raise ValueError()
            except ValueError as exc:
                raise ValueError(f"Некорректная строка прогноза {line}. Нужны возрастающие будущие даты и ставки в долях.") from exc
            previous = when
        if previous == report:
            raise ValueError("Прогноз пуст.")
