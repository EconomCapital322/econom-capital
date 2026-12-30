"""Нормализация банковских сделок по контракту INP-14.

Модуль не рассчитывает денежные потоки и не записывает файлы: это задачи
ядра C++ и writer.py соответственно.
"""

from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
import re

import polars as pl

from normalizer.product_rules import PREPAYMENT_MODELS, apply_product_rule
from normalizer.validator import (
    RowError,
    as_text,
    parse_date,
    parse_dates,
    parse_day,
    parse_int,
    parse_number,
    parse_pairs,
    parse_period,
)


OUTPUT_COLUMNS = (
    "deal_id", "report_dttm", "discriminator", "currency_id", "side", "portfolio_key",
    "current_principal_amt", "deal_dttm", "maturity_dttm", "rate_type_cd", "interest_rate",
    "base_indicator_rate", "cap_limit_interest_rate", "floor_limit_interest_rate",
    "accrued_interest", "day_convention_cd",
    "interest_payment_rule_start_dttm", "interest_payment_rule_period_cd", "interest_payment_rule_day_num",
    "regular_payment_rule_start_dttm", "regular_payment_rule_period_cd", "regular_payment_rule_day_num",
    "repricing_rule_start_dttm", "repricing_rule_period_cd", "repricing_rule_day_num",
    "interest_payment", "principal_payment", "repricing_dttm_schedule",
    "repricing_dttm_rate_schedule_fixed",
)

V2_FIELDS = ("repricing_final_rate_schedule", "indicator_lag_days")
OUTPUT_COLUMNS_V2 = OUTPUT_COLUMNS + V2_FIELDS
OUTPUT_COLUMNS_V3 = OUTPUT_COLUMNS_V2 + (
    "v3_terms",
    "base_indicator",
    "current_period_interest_rate",
    "current_period_base_indicator_rate",
    "coeff_index",
    "capitalization_flg",
    "lag_months",
    "plain_act_act",
    "prepayment_schedule",
    "sub_rate_type_cd",
    "sub_interest_rate",
    "sub_float_indicator",
    "sub_coeff_index",
    "sub_payment_rule_start_dttm",
    "sub_payment_rule_period_cd",
    "sub_payment_rule_day_num",
    "sub_repricing_rule_start_dttm",
    "sub_repricing_rule_period_cd",
    "sub_repricing_rule_day_num",
    "sub_cap_limit_interest_rate",
    "sub_floor_limit_interest_rate",
    "sub_lag_months",
    "sub_lag_days",
    "prepayment_model",
    "prepayment_rate",
    "prepayment_rates",
    "prepayment_dates",
    "sub_accrued_interest",
    "sub_base_indicator_rate",
    "sub_current_period_interest_rate",
    "sub_current_period_base_indicator_rate",
    "sub_day_convention_cd",
)

REQUIRED_SOURCE_COLUMNS = (
    "deal_id", "report_dttm", "discriminator", "currency_id", "current_principal_amt",
    "deal_dttm", "maturity_dttm", "rate_type_cd", "interest_rate", "day_convention_cd",
)

_DAY_COUNTS = {
    "ACT_365": "ACT_365",
    "ACT_ACT": "ACT_ACT_ISDA",
    "ACT_ACT_ISDA": "ACT_ACT_ISDA",
}
_DAY_COUNT_SEPARATOR = re.compile(r"[\s/_]+")


@dataclass(frozen=True)
class NormalizationResult:
    deals: pl.DataFrame
    quarantine: pl.DataFrame
    portfolio_keys: dict[tuple[str, str], int]
    warnings: pl.DataFrame


def _cell(row: dict[str, str | None], name: str) -> str:
    value = row.get(name)
    return "" if value is None else str(value).strip()


def _duplicate_ids(deals: pl.DataFrame) -> set[int]:
    counts: Counter[int] = Counter()
    for raw in deals.get_column("deal_id"):
        try:
            number = parse_int(
                "" if raw is None else str(raw).strip(), "INVALID_ID", -(2**63), 2**63 - 1
            )
        except RowError:
            continue
        counts[number] += 1
    return {number for number, count in counts.items() if count > 1}


def _explicit_portfolio_keys(deals: pl.DataFrame) -> set[int]:
    if "portfolio_key" not in deals.columns:
        return set()
    keys = set()
    for raw in deals["portfolio_key"]:
        value = "" if raw is None else str(raw).strip()
        if value:
            try:
                keys.add(parse_int(value, "INVALID_PORTFOLIO_KEY", -(2**31), 2**31 - 1))
            except RowError:
                continue  # Ошибка будет записана в карантин при проверке строки.
    return keys


def _lag(value: str) -> tuple[str | None, str | None]:
    if not value:
        return None, None
    match = re.fullmatch(r"-(\d{1,5})([MD])", value.upper())
    if not match:
        raise RowError("UNSUPPORTED_INDICATOR_LAG")
    size, unit = match.groups()
    if unit == "M" and int(size) > 3600:
        raise RowError("INVALID_INDICATOR_LAG")
    return (size, None) if unit == "M" else (None, size)


def _accrued(row, field, warnings):
    try:
        value = parse_number(_cell(row, field), optional=True)
        if value is None or value >= 0:
            return value
    except RowError:
        pass
    warnings.append((field, "INVALID_ACCRUED_RECOMPUTED"))
    return None


def _prepayments(row, result, warnings):
    model = _cell(row, "behavior_model_cd").upper()
    params = _cell(row, "behavior_model_params")
    dates = parse_dates(_cell(row, "prepayment_dates"))
    schedule = parse_pairs(_cell(row, "prepayment_schedule"), nonnegative=True)
    if schedule:
        if model or dates or params:
            raise RowError("CONFLICTING_PREPAYMENT_INPUT")
        result["prepayment_schedule"] = schedule
        return
    if not model and params and _cell(row, "account_cd").upper() == "B_A_MR8_CRED":
        model = "MR8_CRED"
        warnings.append(("account_cd", "MR8_MODEL_FROM_ACCOUNT"))
    if not model:
        if dates:
            raise RowError("MISSING_PREPAYMENT_MODEL")
        if params:
            warnings.append(("behavior_model_params", "MISSING_PREPAYMENT_MODEL"))
        return
    if model not in PREPAYMENT_MODELS:
        # Старые коды портфелей без параметров используются только для группировки.
        if params or dates:
            raise RowError("UNSUPPORTED_PREPAYMENT_MODEL")
        warnings.append(("behavior_model_cd", "GROUPING_ONLY"))
        return
    result["prepayment_model"] = model

    def rate(value):
        number = parse_number(value, allow_percent=True)
        if not 0 <= number <= 1:
            raise RowError("INVALID_PREPAYMENT_RATE")
        return as_text(number)

    if not params:
        raise RowError("MISSING_PREPAYMENT_RATE")
    if model == "MR8_CRED":
        if (_cell(row, "discriminator").upper() != "ANN" or _cell(row, "rate_type_cd").upper() != "FIXED"
                or result["capitalization_flg"] == "1" or any(result.get(key) for key in (
                    "repricing_rule_period_cd", "repricing_dttm_schedule",
                    "repricing_dttm_rate_schedule_fixed", "repricing_final_rate_schedule"))):
            raise RowError("UNSUPPORTED_MR8_TERMS")
        if not dates:
            warnings.append(("prepayment_dates", "ASSUMED_MR8_FIRST_YEAR_GRID"))
        if result["current_period_interest_rate"] is not None or result["current_period_base_indicator_rate"] is not None:
            warnings.append(("interest_rate", "MR8_CONTRACT_RATE_USED"))
    if model in ("ANNUALIZED_PERCENT", "MR8_CRED"):
        result["prepayment_rate"] = rate(params)
        result["prepayment_dates"] = dates
    elif dates:
        raise RowError("CONFLICTING_PREPAYMENT_INPUT")
    elif re.match(r"^\d{4}-\d{2}=", params):
        pairs = []
        for item in params.split():
            month, _, value = item.partition("=")
            if not re.fullmatch(r"\d{4}-\d{2}", month):
                raise RowError("INVALID_PREPAYMENT_MONTH")
            pairs.append((parse_date(month + "-01"), rate(value)))
        pairs.sort(key=lambda pair: pair[0])
        result["prepayment_rates"] = " ".join(f"{d},{v}" for d, v in pairs)
    else:
        result["prepayment_rate"] = rate(params)


def _terms(row, result, day_count_code, rate_type, warnings):
    """Preserve zero values. Only one time series (CBKEY1M) is supported."""
    def cell(name):
        return _cell(row, name)

    result["v3_terms"] = "1"
    result["plain_act_act"] = "1" if day_count_code == "ACT_ACT" else "0"
    index = cell("base_indicator").upper()
    if rate_type == "FLOAT" and index not in ("", "CBKEY1M"):
        if not cell("base_indicator_rate") or cell("indicator_lag_cd") or result["indicator_lag_days"]:
            raise RowError("UNSUPPORTED_BASE_INDICATOR")
        warnings.append(("base_indicator", "CONTRACT_INDEX_ONLY"))
        index = ""
    result["base_indicator"] = index if rate_type == "FLOAT" else None
    for name in ("current_period_interest_rate", "current_period_base_indicator_rate", "coeff_index"):
        result[name] = as_text(parse_number(cell(name), optional=True, allow_percent=True))
    result["capitalization_flg"] = str(parse_int(cell("capitalization_flg") or "0", "INVALID_ENUM", 0, 1))
    _prepayments(row, result, warnings)
    if (rate_type == "FLOAT" and result["current_period_interest_rate"] is not None and
            result["current_period_base_indicator_rate"] is None):
        warnings.append(("current_period_base_indicator_rate", "INDEX_FROM_CONTRACT_OR_HISTORY"))
    if rate_type == "FLOAT" and index and not any(result.get(key) for key in (
            "repricing_rule_period_cd", "repricing_dttm_schedule", "repricing_final_rate_schedule",
            "repricing_dttm_rate_schedule_fixed")):
        warnings.append(("repricing_rule_period_cd", "ASSUMED_MONTHLY_RESET"))
        if (result["current_period_base_indicator_rate"] is None and not cell("base_indicator_rate")
                and cell("sub_rate_type_cd").upper() == "FLOAT"
                and cell("sub_repricing_rule_period_cd")):
            warnings.append(("rate_type_cd", "AMBIGUOUS_RATE_TYPE"))
    if cell("indicator_lag_cd"):
        if result["indicator_lag_days"] is not None:
            raise RowError("INVALID_INDICATOR_LAG")
        result["lag_months"], result["indicator_lag_days"] = _lag(cell("indicator_lag_cd"))
    if not any(k.startswith("sub_") and cell(k) and not (k.endswith("_flg") and cell(k) == "0")
               for k in row):
        return
    kind = cell("sub_rate_type_cd").upper()
    if kind not in {"FIXED", "FLOAT"}:
        raise RowError("INVALID_ENUM")
    result["sub_rate_type_cd"] = kind
    if kind == "FLOAT":
        indicators = {cell(key).upper() for key in ("sub_float_indicator", "sub_base_indicator") if cell(key)}
        if indicators != {"CBKEY1M"}:
            raise RowError("UNSUPPORTED_BASE_INDICATOR")
        result["sub_float_indicator"] = "CBKEY1M"
    result["sub_accrued_interest"] = as_text(_accrued(row, "sub_accrued_interest", warnings))
    basis = _DAY_COUNT_SEPARATOR.sub("_", cell("sub_day_convention_cd").upper())
    if basis and basis not in _DAY_COUNTS:
        raise RowError("INVALID_ENUM")
    result["sub_day_convention_cd"] = basis or None
    for name in ("sub_current_period_interest_rate", "sub_current_period_base_indicator_rate",
                 "sub_base_indicator_rate", "sub_interest_rate", "sub_coeff_index", "sub_cap_limit_interest_rate",
                 "sub_floor_limit_interest_rate"):
        result[name] = as_text(parse_number(cell(name), optional=name != "sub_interest_rate", allow_percent=True))
    cap, floor = (parse_number(result[f"sub_{key}_limit_interest_rate"] or "", optional=True)
                  for key in ("cap", "floor"))
    if cap is not None and floor is not None and floor > cap:
        result["sub_cap_limit_interest_rate"] = None
        result["sub_floor_limit_interest_rate"] = None
        warnings.append(("sub_floor_limit_interest_rate", "CONFLICTING_SUB_LIMITS_CLEARED"))
    if (kind == "FLOAT" and result["sub_current_period_interest_rate"] is not None and
            result["sub_current_period_base_indicator_rate"] is None):
        warnings.append(("sub_current_period_base_indicator_rate", "INDEX_FROM_CONTRACT_OR_HISTORY"))
    for prefix in ("sub_payment_rule", "sub_repricing_rule"):
        for suffix, parser in (("_start_dttm", parse_date), ("_period_cd", parse_period), ("_day_num", parse_day)):
            key = prefix + suffix
            raw = cell(key)
            if prefix == "sub_payment_rule":
                alias = cell("sub_interest_payment_rule" + suffix)
                if raw and alias and parser(raw) != parser(alias):
                    raise RowError("CONFLICTING_SUB_RULE")
                raw = raw or alias
            result[key] = parser(raw) if raw else None
    if not result["sub_payment_rule_period_cd"]:
        raise RowError("INVALID_RULE")
    result["sub_lag_months"], result["sub_lag_days"] = _lag(cell("sub_indicator_lag_cd"))


def _normalize_row(
    row: dict[str, str | None],
    duplicate_ids: set[int],
    portfolio_keys: dict[tuple[str, str], int],
    explicit_portfolio_keys: set[int],
    use_external_fixings: bool,
    contractual_v2: bool,
    use_default_key_rate: bool,
    contractual_v3: bool,
    warnings: list,
) -> dict[str, str | None]:
    # Порядок проверок соответствует приоритету причин карантина в INP-14.
    currency = _cell(row, "currency_id").upper()
    if currency and currency != "RUB":
        raise RowError("UNSUPPORTED_CURRENCY")
    if not contractual_v3 and any(name.startswith("sub_") and _cell(row, name) for name in row):
        raise RowError("SUB_BLOCK_UNSUPPORTED")
    if not contractual_v3 and (
            _cell(row, "prepayment_schedule") or _cell(row, "prepayment_dates") or
            _cell(row, "behavior_model_cd").upper() in PREPAYMENT_MODELS):
        raise RowError("UNSUPPORTED")
    if any(not _cell(row, name) for name in REQUIRED_SOURCE_COLUMNS):
        raise RowError("MISSING_REQUIRED")

    deal_id = parse_int(_cell(row, "deal_id"), "INVALID_ID", -(2**63), 2**63 - 1)
    if deal_id in duplicate_ids:
        raise RowError("INVALID_ID")

    amortization = _cell(row, "discriminator").upper()
    rate_type = _cell(row, "rate_type_cd").upper()
    day_count_code = _DAY_COUNT_SEPARATOR.sub("_", _cell(row, "day_convention_cd").upper())
    day_convention = _DAY_COUNTS.get(day_count_code)
    if amortization not in {"ANN", "RGM", "SIMPLE"} or rate_type not in {"FIXED", "FLOAT"}:
        raise RowError("INVALID_ENUM")
    if day_convention is None:
        raise RowError("INVALID_ENUM")

    # Даты и числовые поля проверяем до правил и явных списков.
    report = parse_date(_cell(row, "report_dttm"))
    start = parse_date(_cell(row, "deal_dttm"))
    maturity = parse_date(_cell(row, "maturity_dttm"))
    if maturity <= report or start > maturity:
        raise RowError("INVALID_DATE")

    if contractual_v3 and start > report:
        raise RowError("NOT_YET_OPEN")

    result: dict[str, str | None] = {name: None for name in OUTPUT_COLUMNS}
    rule_prefixes = (
        "interest_payment_rule", "regular_payment_rule", "repricing_rule",
    )
    for prefix in rule_prefixes:
        name = f"{prefix}_start_dttm"
        result[name] = parse_date(_cell(row, name), optional=True)

    principal = parse_number(_cell(row, "current_principal_amt"))
    if principal == 0:
        raise RowError("INVALID_NUMBER")
    side = _cell(row, "side").upper()
    if side not in {"", "ASSET", "LIABILITY"} or (side == "ASSET" and principal < 0):
        raise RowError("INVALID_SIDE")
    side = side or ("LIABILITY" if principal < 0 else "ASSET")
    interest_rate = parse_number(_cell(row, "interest_rate"), allow_percent=True)
    indicator_rate = parse_number(_cell(row, "base_indicator_rate"), optional=True, allow_percent=True)
    cap = parse_number(_cell(row, "cap_limit_interest_rate"), optional=True, allow_percent=True)
    floor = parse_number(_cell(row, "floor_limit_interest_rate"), optional=True, allow_percent=True)
    accrued_interest = (_accrued(row, "accrued_interest", warnings) if contractual_v3
                        else parse_number(_cell(row, "accrued_interest"), optional=True))
    if contractual_v3 and abs(interest_rate) > 1:
        warnings.append(("interest_rate", "RATE_ABOVE_100_PERCENT"))
    if rate_type == "FIXED" and interest_rate < 0:
        raise RowError("INVALID_NUMBER")
    if cap is not None and floor is not None and floor > cap:
        raise RowError("INVALID_NUMBER")
    if (use_default_key_rate and rate_type == "FLOAT" and indicator_rate is None
            and not (contractual_v3 and _cell(row, "current_period_base_indicator_rate"))):
        index = _cell(row, "base_indicator").upper()
        if not index:
            raise RowError("MISSING_BASE_INDICATOR")
        if index != "CBKEY1M":
            raise RowError("UNSUPPORTED_BASE_INDICATOR")

    for prefix in rule_prefixes:
        result[f"{prefix}_period_cd"] = parse_period(_cell(row, f"{prefix}_period_cd"))
        result[f"{prefix}_day_num"] = parse_day(
            _cell(row, f"{prefix}_day_num")
        )

    interest_payment = parse_dates(_cell(row, "interest_payment"))
    if interest_payment and interest_payment.split()[-1] > maturity:
        raise RowError("INVALID_SCHEDULE")
    result["interest_payment"] = interest_payment
    result["principal_payment"] = parse_pairs(
        _cell(row, "principal_payment"), nonnegative=True
    )
    result["repricing_dttm_schedule"] = parse_dates(_cell(row, "repricing_dttm_schedule"))
    result["repricing_dttm_rate_schedule_fixed"] = parse_pairs(
        _cell(row, "repricing_dttm_rate_schedule_fixed"), nonnegative=False, allow_percent=True
    )

    if not contractual_v3 and _cell(row, "indicator_lag_cd"):
        raise RowError("UNSUPPORTED_INDICATOR_LAG")
    if _cell(row, "repricing_dttm_rate_schedule"):
        raise RowError("AMBIGUOUS_RATE_SCHEDULE")
    if contractual_v2:
        if (rate_type == "FLOAT" and result["repricing_dttm_rate_schedule_fixed"] and
                (not contractual_v3 or _cell(row, "repricing_final_rate_schedule"))):
            raise RowError("AMBIGUOUS_RATE_SCHEDULE")
        result["repricing_final_rate_schedule"] = parse_pairs(
            _cell(row, "repricing_final_rate_schedule"), nonnegative=False, allow_percent=True
        )
        lag = _cell(row, "indicator_lag_days")
        result["indicator_lag_days"] = (
            str(parse_int(lag, "INVALID_INDICATOR_LAG", 0, 2**31 - 1)) if lag else None
        )
    elif any(_cell(row, name) for name in V2_FIELDS):
        raise RowError("UNSUPPORTED")

    if contractual_v3:
        _terms(row, result, day_count_code, rate_type, warnings)
        if use_external_fixings and rate_type == "FLOAT" and _cell(row, "base_indicator").upper() not in ("", "CBKEY1M"):
            raise RowError("UNSUPPORTED_BASE_INDICATOR")

    # Ключ создаём только после успешной валидации строки.
    raw_portfolio_key = _cell(row, "portfolio_key")
    if raw_portfolio_key:
        portfolio_key = parse_int(raw_portfolio_key, "INVALID_PORTFOLIO_KEY", -(2**31), 2**31 - 1)
    else:
        product = _cell(row, "product")
        key = ("" if product == "product" else product, _cell(row, "behavior_model_cd"))
        if key not in portfolio_keys:
            next_key = next(reversed(portfolio_keys.values())) + 1 if portfolio_keys else 0
            while next_key in explicit_portfolio_keys:
                next_key += 1
            portfolio_keys[key] = next_key
        portfolio_key = portfolio_keys[key]

    result.update({
        "deal_id": str(deal_id),
        "report_dttm": report,
        "discriminator": amortization,
        "currency_id": "RUB",
        "side": side,
        "portfolio_key": str(portfolio_key),
        "current_principal_amt": as_text(principal.copy_abs()),
        "deal_dttm": start,
        "maturity_dttm": maturity,
        "rate_type_cd": rate_type,
        "interest_rate": as_text(interest_rate),
        "base_indicator_rate": (
            None if rate_type == "FLOAT" and use_external_fixings else as_text(indicator_rate)
        ),
        "cap_limit_interest_rate": as_text(cap),
        "floor_limit_interest_rate": as_text(floor),
        "accrued_interest": as_text(accrued_interest),
        "day_convention_cd": day_convention,
    })
    return result


def normalize_deals(
    deals: pl.DataFrame, *, use_external_fixings: bool = True, contractual_v2: bool = False,
    use_default_key_rate: bool = False, contractual_v3: bool = False,
    product_rules: dict[tuple[str, str], tuple[str, str, str]] | None = None,
    rejected_positions: list[int] | None = None,
    progress: Callable[[int, int], None] | None = None,
) -> NormalizationResult:
    """Нормализовать таблицу reader.read_csv в память, не вычисляя CF.

    При use_external_fixings=True для FLOAT очищается base_indicator_rate,
    как в демонстрационном ядре с параметром --fixings. При False исходное
    значение индикатора сохраняется. contractual_v2 явно выбирает схему v2.
    use_default_key_rate сохраняет исходную ставку и ограничивает резервную историю
    сделками с подтверждённым CBKEY1M.

    Returns:
        deals: строковые колонки в порядке контракта, null — отсутствие.
        quarantine: исходный deal_id и код причины отклонения.
        warnings: некритичные проблемы с указанием договора и поля.
        portfolio_keys: соответствие сгенерированных ключей исходным группам.

    Raises:
        ValueError: нет обязательных колонок исходного файла.
    """
    if product_rules and not contractual_v3:
        raise ValueError("Правила продукта требуют расширенного расчёта v3.")
    contractual_v2 = contractual_v2 or contractual_v3
    missing = [name for name in REQUIRED_SOURCE_COLUMNS if name not in deals.columns]
    if missing:
        raise ValueError(f"Отсутствуют обязательные колонки CSV: {', '.join(missing)}")
    if len(set(deals.columns)) != len(deals.columns):
        raise ValueError("В CSV повторяются имена колонок")

    duplicate_ids = _duplicate_ids(deals)
    explicit_portfolio_keys = _explicit_portfolio_keys(deals)
    use_external_fixings = use_external_fixings and not use_default_key_rate
    columns = OUTPUT_COLUMNS_V3 if contractual_v3 else OUTPUT_COLUMNS_V2 if contractual_v2 else OUTPUT_COLUMNS
    text_schema = {name: pl.String for name in columns}
    batches = []
    accepted: list[dict[str, str | None]] = []
    rejected: list[dict[str, str | None]] = []
    portfolio_keys: dict[tuple[str, str], int] = {}

    notices = []
    for position, row in enumerate(deals.iter_rows(named=True)):
        warnings = []
        try:
            if product_rules:
                apply_product_rule(row, product_rules, warnings)
            accepted.append(_normalize_row(
                row, duplicate_ids, portfolio_keys, explicit_portfolio_keys,
                use_external_fixings, contractual_v2, use_default_key_rate, contractual_v3, warnings
            ))
            notices.extend((accepted[-1]["deal_id"], field, code) for field, code in warnings)
            # Do not retain millions of wide Python dictionaries alongside the input frame.
            if len(accepted) == 8192:
                batches.append(pl.DataFrame(accepted, schema=text_schema))
                accepted.clear()
        except RowError as exc:
            if rejected_positions is not None:
                rejected_positions.append(position)
            rejected.append({"deal_id": _cell(row, "deal_id") or None, "reason_code": exc.code})

        if progress and ((position + 1) % 8192 == 0 or position + 1 == deals.height):
            progress(position + 1, deals.height)

    if accepted or not batches:
        batches.append(pl.DataFrame(accepted, schema=text_schema))
    normalized = pl.concat(batches, rechunk=False)
    quarantine = pl.DataFrame(rejected, schema={"deal_id": pl.String, "reason_code": pl.String})
    warnings = pl.DataFrame(notices, schema={"deal_id": pl.String, "field": pl.String,
                                            "warning_code": pl.String}, orient="row")
    return NormalizationResult(normalized, quarantine, portfolio_keys, warnings)
