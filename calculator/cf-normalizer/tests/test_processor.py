"""INP-2: контракт и проверки нормализатора."""

import json
from pathlib import Path

import polars as pl
import pytest

from normalizer.processor import OUTPUT_COLUMNS, normalize_deals
from normalizer.product_rules import parse_product_rules
from normalizer.reader import read_csv


ROOT = Path(__file__).resolve().parents[1]
SAMPLE = ROOT / "tests" / "data" / "тестовые_сделки_МАИ.csv"

BASE = {
    "deal_id": "1",
    "report_dttm": "31.08.2022",
    "discriminator": "SIMPLE",
    "currency_id": "RUB",
    "current_principal_amt": "1000.00",
    "deal_dttm": "22.06.2020",
    "maturity_dttm": "15.06.2050",
    "rate_type_cd": "FIXED",
    "interest_rate": "0.075",
    "day_convention_cd": "ACT/ACT",
}


def deals(*changes: dict[str, str | None]) -> pl.DataFrame:
    rows = [{**BASE, **row} for row in changes] or [BASE.copy()]
    return pl.DataFrame(rows, schema={name: pl.String for name in rows[0]})


def result_of(**changes: str | None):
    return normalize_deals(deals(changes))


def test_contract_fields_match_json_schema():
    path = ROOT / "contracts" / "normalized-deals-v1.json"
    schema = json.loads(path.read_text(encoding="utf-8"))
    assert schema["version"] == "1.0.0"
    assert tuple(field["name"] for field in schema["fields"]) == OUTPUT_COLUMNS
    assert len(OUTPUT_COLUMNS) == len(set(OUTPUT_COLUMNS)) == 29


def test_all_55_sample_deals():
    result = normalize_deals(read_csv(SAMPLE))
    assert result.deals.shape == (45, 29)
    assert result.quarantine.shape == (10, 2)
    assert result.deals.columns == list(OUTPUT_COLUMNS)
    assert all(t == pl.String for t in result.deals.schema.values())
    actual = set(result.quarantine.iter_rows())
    assert actual == {("32", "UNSUPPORTED_CURRENCY")} | {
        (str(i), "SUB_BLOCK_UNSUPPORTED") for i in range(47, 56)
    }
    ids = set(result.deals.get_column("deal_id").to_list())
    assert {"13", "20", "15"} <= ids
    assert "32" not in ids
    assert result.deals.filter(pl.col("deal_id") == "15")["side"][0] == "LIABILITY"


def test_independent_subsidy_reset_does_not_confirm_customer_rate():
    source = dict(
        rate_type_cd="FLOAT", base_indicator="CBKEY1M", sub_rate_type_cd="FLOAT",
        sub_float_indicator="CBKEY1M", sub_interest_rate="0.035",
        sub_payment_rule_period_cd="1M", sub_repricing_rule_period_cd="1M",
    )
    flagged = normalize_deals(deals(source), contractual_v3=True)
    assert flagged.deals["rate_type_cd"][0] == "FLOAT"
    assert flagged.deals["sub_rate_type_cd"][0] == "FLOAT"
    assert ("1", "rate_type_cd", "AMBIGUOUS_RATE_TYPE") in flagged.warnings.rows()

    for fields in ({"repricing_rule_period_cd": "ENDDATE"}, {"base_indicator_rate": "0"}):
        confirmed = normalize_deals(deals({**source, **fields}), contractual_v3=True)
        assert "AMBIGUOUS_RATE_TYPE" not in confirmed.warnings["warning_code"].to_list()


def test_product_rules_apply_only_to_client_and_fill_missing_prepayment_fields():
    rules = parse_product_rules(pl.DataFrame({
        "account_cd": ["DEMO"], "rate_type_cd": ["FIXED"],
        "behavior_model_cd": ["ANNUALIZED_PERCENT"], "behavior_model_params": ["0.12"],
    }))
    source = dict(
        account_cd="DEMO", rate_type_cd="FLOAT", base_indicator="CBKEY1M",
        sub_rate_type_cd="FLOAT", sub_interest_rate="0.035", sub_float_indicator="CBKEY1M",
        sub_payment_rule_period_cd="1M",
    )
    result = normalize_deals(deals(source), contractual_v3=True, product_rules=rules)
    row = result.deals.row(0, named=True)
    assert (row["rate_type_cd"], row["sub_rate_type_cd"], row["sub_float_indicator"]) == (
        "FIXED", "FLOAT", "CBKEY1M",
    )
    assert (row["prepayment_model"], row["prepayment_rate"]) == ("ANNUALIZED_PERCENT", "0.12")

    scheduled = normalize_deals(deals({**source, "prepayment_schedule": "2023-01-05,25"}),
                                contractual_v3=True, product_rules=rules)
    assert scheduled.deals["prepayment_model"][0] is None
    assert scheduled.deals["prepayment_schedule"][0] == "2023-01-05,25"

    conflicting = normalize_deals(deals({**source, "repricing_rule_period_cd": "1M"}),
                                  contractual_v3=True, product_rules=rules)
    assert conflicting.quarantine["reason_code"][0] == "CONFLICTING_PRODUCT_RATE_OVERRIDE"


def test_csv_not_converted_to_cashflows():
    result = result_of(discriminator="ANN", regular_payment_rule_period_cd="1M")
    assert result.deals["principal_payment"][0] is None
    assert result.deals["regular_payment_rule_period_cd"][0] == "1M"


def test_ann_non_monthly_rule_is_left_for_core_validation():
    result = result_of(discriminator="ANN", regular_payment_rule_period_cd="45D")
    assert result.quarantine.is_empty()
    assert result.deals["regular_payment_rule_period_cd"][0] == "45D"


def test_mappings_dates_and_zero():
    result = result_of(
        report_dttm="2022-08-31", day_convention_cd="ACT/365",
        accrued_interest="0.00", current_principal_amt="-1000.50",
    )
    row = result.deals.row(0, named=True)
    assert row["side"] == "LIABILITY"
    assert row["current_principal_amt"] == "1000.50"
    assert row["report_dttm"] == "2022-08-31"
    assert row["day_convention_cd"] == "ACT_365"
    assert row["accrued_interest"] == "0.00"
    assert result_of().deals["accrued_interest"][0] is None


@pytest.mark.parametrize("day_count", ["ACT_365", "ACT_ACT_ISDA"])
def test_accepts_canonical_day_count_codes(day_count):
    result = result_of(day_convention_cd=day_count)
    assert result.quarantine.is_empty()
    assert result.deals["day_convention_cd"][0] == day_count


def test_portfolio_key_first_accepted_occurrence():
    frame = deals(
        {"deal_id": "1", "product": "mortgage", "behavior_model_cd": "A"},
        {"deal_id": "2", "product": "deposits", "behavior_model_cd": "B"},
        {"deal_id": "3", "product": "mortgage", "behavior_model_cd": "A"},
        {"deal_id": "4", "product": "ignored", "currency_id": "USD"},
        {"deal_id": "5", "product": "product", "behavior_model_cd": ""},
    )
    result = normalize_deals(frame)
    assert result.deals["portfolio_key"].to_list() == ["0", "1", "0", "2"]
    assert result.portfolio_keys == {("mortgage", "A"): 0, ("deposits", "B"): 1, ("", ""): 2}


def test_import_keeps_explicit_side_and_key_and_reserves_that_key():
    result = normalize_deals(deals(
        {"deal_id": "1", "side": None, "portfolio_key": None},
        {"deal_id": "2", "side": "LIABILITY", "portfolio_key": "0"},
        {"deal_id": "3", "side": "ASSET", "portfolio_key": "7", "current_principal_amt": "-100"},
        {"deal_id": "4", "side": "ASSET", "portfolio_key": str(2**31)},
    ))
    assert result.deals.select("deal_id", "side", "portfolio_key").rows() == [
        ("1", "ASSET", "1"), ("2", "LIABILITY", "0"),
    ]
    assert result.quarantine.rows() == [("3", "INVALID_SIDE"), ("4", "INVALID_PORTFOLIO_KEY")]


def test_float_external_fixings_optional():
    frame = deals({"rate_type_cd": "FLOAT", "base_indicator_rate": "0.08", "interest_rate": "0.03"})
    assert normalize_deals(frame).deals["base_indicator_rate"][0] is None
    assert normalize_deals(frame, use_external_fixings=False).deals["base_indicator_rate"][0] == "0.08"
    assert normalize_deals(frame).deals["interest_rate"][0] == "0.03"


def test_schedules_sorted_stably_without_losing_duplicates():
    result = result_of(
        interest_payment="2022-10-31 31.08.2022 2022-10-31",
        principal_payment="2022-10-31,20 2022-09-01,10.00 2022-10-31,30",
        repricing_dttm_schedule="2023-01-09 31.08.2022",
        repricing_dttm_rate_schedule_fixed="2022-10-01,0.1 2022-08-31,0.05",
    )
    row = result.deals.row(0, named=True)
    assert row["interest_payment"] == "2022-08-31 2022-10-31 2022-10-31"
    assert row["principal_payment"] == "2022-09-01,10.00 2022-10-31,20 2022-10-31,30"
    assert row["repricing_dttm_schedule"] == "2022-08-31 2023-01-09"
    assert row["repricing_dttm_rate_schedule_fixed"] == "2022-08-31,0.05 2022-10-01,0.1"


def test_start_without_period_is_allowed():
    result = result_of(repricing_rule_start_dttm="20.01.2022")
    assert result.quarantine.is_empty()
    assert result.deals["repricing_rule_start_dttm"][0] == "2022-01-20"
    assert result.deals["repricing_rule_period_cd"][0] is None


@pytest.mark.parametrize("prefix", ["interest_payment_rule", "regular_payment_rule", "repricing_rule"])
@pytest.mark.parametrize("day", ["-1", "0", "31"])
def test_payment_rule_day_boundaries(prefix, day):
    column = f"{prefix}_day_num"
    result = result_of(**{column: day})
    assert result.quarantine.is_empty()
    assert result.deals[column][0] == day


@pytest.mark.parametrize("prefix", ["interest_payment_rule", "regular_payment_rule", "repricing_rule"])
@pytest.mark.parametrize("day", ["-2", "32", "1.5"])
def test_invalid_payment_rule_days(prefix, day):
    result = result_of(**{f"{prefix}_day_num": day})
    assert result.quarantine["reason_code"][0] == "INVALID_RULE"


def test_extra_columns_are_ignored_and_optional_columns_may_be_absent():
    result = result_of(unknown_field="ignored")
    assert result.deals.shape == (1, 29)
    assert "unknown_field" not in result.deals.columns


def test_missing_required_header_is_fatal():
    with pytest.raises(ValueError, match="interest_rate"):
        normalize_deals(pl.DataFrame({"deal_id": ["1"]}))


def test_empty_input_preserves_output_schema():
    frame = pl.DataFrame(schema={name: pl.String for name in BASE})
    result = normalize_deals(frame)
    assert result.deals.shape == (0, 29)
    assert result.quarantine.shape == (0, 2)


@pytest.mark.parametrize(
    ("changes", "error"),
    [
        ({"currency_id": "USD", "sub_rate_type_cd": "FLOAT"}, "UNSUPPORTED_CURRENCY"),
        ({"sub_rate_type_cd": "FLOAT"}, "SUB_BLOCK_UNSUPPORTED"),
        ({"sub_interest_rate": "0.1"}, "SUB_BLOCK_UNSUPPORTED"),
        ({"deal_id": ""}, "MISSING_REQUIRED"),
        ({"deal_id": "abc"}, "INVALID_ID"),
        ({"deal_id": str(2**63)}, "INVALID_ID"),
        ({"deal_id": "9" * 5000}, "INVALID_ID"),
        ({"discriminator": "FLOAT"}, "INVALID_ENUM"),
        ({"rate_type_cd": "UNKNOWN"}, "INVALID_ENUM"),
        ({"day_convention_cd": "30/360"}, "INVALID_ENUM"),
        ({"report_dttm": "29.02.2023"}, "INVALID_DATE"),
        ({"report_dttm": "31.08.2201"}, "INVALID_DATE"),
        ({"maturity_dttm": "2022-08-31"}, "INVALID_DATE"),
        ({"deal_dttm": "2050-06-16"}, "INVALID_DATE"),
        ({"current_principal_amt": "0"}, "INVALID_NUMBER"),
        ({"current_principal_amt": "NaN"}, "INVALID_NUMBER"),
        ({"current_principal_amt": "1e309"}, "INVALID_NUMBER"),
        ({"interest_rate": "0,07,5"}, "INVALID_NUMBER"),
        ({"current_principal_amt": "1 00,00"}, "INVALID_NUMBER"),
        ({"current_principal_amt": "100%"}, "INVALID_NUMBER"),
        ({"interest_rate": "-0.01"}, "INVALID_NUMBER"),
        ({"floor_limit_interest_rate": "0.10", "cap_limit_interest_rate": "0.05"}, "INVALID_NUMBER"),
        ({"interest_payment_rule_period_cd": "0M"}, "INVALID_RULE"),
        ({"interest_payment_rule_period_cd": "99999999999D"}, "INVALID_RULE"),
        ({"interest_payment_rule_period_cd": "9" * 5000 + "M"}, "INVALID_RULE"),
        ({"repricing_rule_day_num": "32"}, "INVALID_RULE"),
        ({"interest_payment": "2022-13-01"}, "INVALID_SCHEDULE"),
        ({"interest_payment": "2050-06-16"}, "INVALID_SCHEDULE"),
        ({"principal_payment": "2022-09-01,-1"}, "INVALID_SCHEDULE"),
        ({"principal_payment": "2022-09-01,foo"}, "INVALID_SCHEDULE"),
        ({"principal_payment": "2022-09-01"}, "INVALID_SCHEDULE"),
    ],
)
def test_bad_row_goes_to_quarantine(changes, error):
    result = result_of(**changes)
    assert result.deals.is_empty()
    assert result.quarantine["reason_code"].to_list() == [error]


def test_bad_row_does_not_stop_next_rows():
    frame = deals(
        {"deal_id": "1", "interest_rate": "bad"},
        {"deal_id": "2", "interest_rate": "0.05"},
    )
    result = normalize_deals(frame)
    assert result.deals["deal_id"].to_list() == ["2"]
    assert result.quarantine["reason_code"].to_list() == ["INVALID_NUMBER"]


def test_repeated_identifier_is_not_passed_twice():
    result = normalize_deals(deals({"deal_id": "001"}, {"deal_id": "1"}))
    assert result.deals.is_empty()
    assert result.quarantine["reason_code"].to_list() == ["INVALID_ID", "INVALID_ID"]


def test_negative_float_spread_is_allowed():
    result = result_of(rate_type_cd="FLOAT", interest_rate="-0.01")
    assert result.quarantine.is_empty()
    assert result.deals["interest_rate"][0] == "-0.01"


@pytest.mark.parametrize(("field", "value", "code"), [
    ("indicator_lag_cd", "-1M", "UNSUPPORTED_INDICATOR_LAG"),
    ("repricing_dttm_rate_schedule", "2023-01-01,0.12", "AMBIGUOUS_RATE_SCHEDULE"),
])
def test_base_does_not_discard_unsupported_rate_conditions(field, value, code):
    result = result_of(rate_type_cd="FLOAT", **{field: value})
    assert result.quarantine.rows() == [("1", code)]


@pytest.mark.parametrize("index", ["0", "0.08"])
def test_product_cannot_drop_contract_index(index):
    source = deals(dict(product="A", rate_type_cd="FLOAT", base_indicator_rate=index))
    result = normalize_deals(source, contractual_v3=True, product_rules={("product", "A"): ("FIXED", "", "")})
    assert result.quarantine["reason_code"][0] == "CONFLICTING_PRODUCT_RATE_OVERRIDE"


def test_product_precedence_and_skipped_model():
    rules = {("product", "A"): ("FIXED", "", ""), ("account_cd", "B"): ("FLOAT", "MONTHLY_PERCENT", ".02")}
    source = deals(dict(product="A", account_cd="B", behavior_model_cd="LEGACY"))
    result = normalize_deals(source, contractual_v3=True, product_rules=rules)
    assert result.deals["rate_type_cd"][0] == "FIXED"
    assert {"PRODUCT_MODEL_SKIPPED_GROUPING", "PRODUCT_RULE_PRIORITY"} <= set(result.warnings["warning_code"])


def test_subsidy_profile_is_opt_in_and_respects_contract():
    rules = parse_product_rules(pl.DataFrame({"profile": ["INDEPENDENT_SUBSIDY"], "rate_type_cd": ["FIXED"]}))
    source = dict(rate_type_cd="FLOAT", base_indicator="CBKEY1M", interest_payment="2025-01-05",
                  sub_rate_type_cd="FLOAT", sub_interest_rate="0.03", sub_float_indicator="CBKEY1M",
                  sub_payment_rule_period_cd="1M", sub_repricing_rule_period_cd="1M")
    for changes, expected in [({}, "FIXED"), ({"base_indicator_rate": "0"}, "FLOAT"),
                              ({"repricing_rule_period_cd": "1M"}, "FLOAT"), ({"product": "X"}, "FLOAT"),
                              ({"evr_product": "CREDIT"}, "FLOAT"), ({"account_cd": "123"}, "FLOAT")]:
        result = normalize_deals(deals({**source, **changes}), contractual_v3=True, product_rules=rules)
        assert result.deals["rate_type_cd"][0] == expected
        assert result.deals["sub_rate_type_cd"][0] == "FLOAT"
