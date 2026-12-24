"""Explicit portfolio defaults for supported loan terms."""

from normalizer.validator import RowError


PREPAYMENT_MODELS = {"MONTHLY_PERCENT", "ANNUALIZED_PERCENT", "MR8_CRED"}
KEYS = ("product", "account_cd", "profile")
SUBSIDY_PROFILE = "INDEPENDENT_SUBSIDY"
RULE_FIELDS = ("rate_type_cd", "behavior_model_cd", "behavior_model_params")
RATE_CHANGING_FIELDS = (
    "current_period_interest_rate", "current_period_base_indicator_rate", "coeff_index", "indicator_lag_cd",
    "indicator_lag_days", "repricing_rule_start_dttm", "repricing_rule_period_cd", "repricing_rule_day_num",
    "repricing_dttm_schedule", "repricing_dttm_rate_schedule", "repricing_dttm_rate_schedule_fixed",
    "repricing_final_rate_schedule",
)


def _text(row, key):
    return (row.get(key) or "").strip()


def parse_product_rules(frame):
    unknown = set(frame.columns) - {*KEYS, *RULE_FIELDS}
    if unknown:
        raise ValueError(f"Неизвестные колонки правил продукта: {', '.join(sorted(unknown))}")
    rules = {}
    for number, row in enumerate(frame.iter_rows(named=True), 2):
        selectors = [(key, _text(row, key).upper()) for key in KEYS if _text(row, key)]
        rate_type, model, params = (_text(row, field) for field in RULE_FIELDS)
        rate_type, model = rate_type.upper(), model.upper()
        if len(selectors) != 1 or selectors[0] in rules:
            raise ValueError(f"Строка {number} правил продукта: нужен один уникальный product, account_cd или profile.")
        if selectors[0][0] == "profile" and (
                selectors[0][1] != SUBSIDY_PROFILE or rate_type != "FIXED" or model or params):
            raise ValueError(f"Строка {number}: профиль {SUBSIDY_PROFILE} допускает только FIXED.")
        if rate_type not in ("", "FIXED", "FLOAT"):
            raise ValueError(f"Строка {number} правил продукта: недопустимый rate_type_cd.")
        if bool(model) != bool(params) or model not in {"", *PREPAYMENT_MODELS} or not (rate_type or model):
            raise ValueError(f"Строка {number} правил продукта: нужны тип ставки или модель с параметрами.")
        rules[selectors[0]] = (rate_type, model, params)
    return rules


def apply_product_rule(row, rules, warnings):
    product = rules.get(("product", _text(row, "product").upper()))
    account = rules.get(("account_cd", _text(row, "account_cd").upper()))
    if product and account and product != account:
        warnings.append(("product", "PRODUCT_RULE_PRIORITY"))
        # Select the model and its parameters as an indivisible pair.
        product = (product[0] or account[0], *(product[1:] if product[1] else account[1:]))
    rule = product or account
    if rule is None:
        # Explicit opt-in for unclassified loans only. Never infer this from an ID or rate.
        rule = rules.get(("profile", SUBSIDY_PROFILE))
        if (not rule or _text(row, "product") or _text(row, "evr_product") or _text(row, "account_cd")
                or _text(row, "rate_type_cd").upper() != "FLOAT"
                or _text(row, "base_indicator").upper() != "CBKEY1M"
                or not _text(row, "interest_payment")
                or _text(row, "sub_rate_type_cd").upper() != "FLOAT"
                or not _text(row, "sub_repricing_rule_period_cd")
                or _text(row, "base_indicator_rate")
                or any(_text(row, field) for field in RATE_CHANGING_FIELDS)):
            return
        warnings.append(("rate_type_cd", "INDEPENDENT_SUBSIDY_PROFILE"))
    rate_type, model, params = rule
    if rate_type and rate_type != _text(row, "rate_type_cd").upper():
        if ((rate_type == "FIXED" and _text(row, "base_indicator_rate"))
                or any(_text(row, field) for field in RATE_CHANGING_FIELDS)):
            raise RowError("CONFLICTING_PRODUCT_RATE_OVERRIDE")
        if rate_type == "FLOAT" and not any(_text(row, field) for field in ("base_indicator", "base_indicator_rate")):
            raise RowError("MISSING_BASE_INDICATOR")
        row["rate_type_cd"] = rate_type
        warnings.append(("rate_type_cd", "PRODUCT_RATE_TYPE_OVERRIDE"))
    if model and _text(row, "prepayment_schedule"):
        warnings.append(("prepayment_schedule", "PRODUCT_MODEL_SKIPPED_SCHEDULE"))
        return
    if model:
        current = _text(row, "behavior_model_cd").upper()
        if current and current != model:
            warnings.append(("behavior_model_cd", "PRODUCT_MODEL_SKIPPED_EXISTING"
                             if current in PREPAYMENT_MODELS else "PRODUCT_MODEL_SKIPPED_GROUPING"))
            return
        if not current:
            row["behavior_model_cd"] = model
            warnings.append(("behavior_model_cd", "PRODUCT_PREPAYMENT_MODEL"))
        if current in ("", model) and not _text(row, "behavior_model_params"):
            row["behavior_model_params"] = params
            warnings.append(("behavior_model_params", "PRODUCT_PREPAYMENT_PARAMS"))
