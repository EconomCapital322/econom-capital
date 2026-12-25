"""Financial invariants on synthetic contracts, independent of the bank sample."""
import csv
import json
import os
import subprocess
from pathlib import Path

import pytest

from normalizer.__main__ import main


def read(path):
    with path.open(encoding="utf-8", newline="") as stream:
        return list(csv.DictReader(stream))


@pytest.fixture
def calculate(tmp_path):
    binary = os.environ.get("CFCORE_BIN")
    if not binary:
        pytest.skip("set CFCORE_BIN to run the end-to-end checks")

    def result(*, projection=None, transfer="csv", **terms):
        row = dict(deal_id=718, currency_id="RUB", report_dttm="2023-12-31",
                   deal_dttm="2023-12-01", maturity_dttm="2024-02-01",
                   current_principal_amt=36500, discriminator="SIMPLE", rate_type_cd="FIXED",
                   interest_rate="0.1", day_convention_cd="ACT/365", capitalization_flg=0)
        row.update(terms)
        source = tmp_path / "source.csv"
        with source.open("w", newline="") as stream:
            writer = csv.DictWriter(stream, row, delimiter=";")
            writer.writeheader()
            writer.writerow(row)
        history = tmp_path / "rates.csv"
        history.write_text("date,value\n2023-11-01,0.06\n2023-12-01,0.07\n2024-01-01,0.99\n")
        out = tmp_path / transfer
        args = [str(source), "--output-dir", str(out), "--cfcore", str(Path(binary).resolve()),
                "--threads", "1", "--events", "--fallback-fixings", str(history),
                "--format", transfer, "--flows-format", "csv"]
        if projection:
            curve = tmp_path / "forecast.csv"
            curve.write_text("date,value\n" + projection)
            args.extend(["--projection", str(curve)])
        assert main(args) == 0
        data = out / "core"
        assert not read(data / "errors.csv")
        assert not read(out / "quarantine.csv")
        assert json.loads((data / "run_manifest.json").read_text())["terms_version"] == 3
        return data

    return result


@pytest.mark.parametrize("opening,expected", [(None, 620), (0, 320), (55, 375)])
def test_opening_interest(calculate, opening, expected):
    out = calculate(accrued_interest=opening)
    assert float(read(out / "deal_summary.csv")[0]["total_interest"]) == expected


def test_end_inclusive_isda(calculate):
    out = calculate(day_convention_cd="ACT/ACT ISDA")
    assert float(read(out / "cashflows.csv")[0]["amount"]) == pytest.approx(3650 * (30/365 + 32/366))


def test_history_never_reads_future_and_coefficient_applies_on_reset(calculate):
    terms = dict(rate_type_cd="FLOAT", base_indicator="CBKEY1M", interest_rate=".02",
                 coeff_index=".5", current_period_interest_rate=".03",
                 current_period_base_indicator_rate=".04", accrued_interest=0)
    out = calculate(**terms)
    assert float(read(out / "events.csv")[0]["rate_after"]) == pytest.approx(.055)
    out = calculate(**terms, projection="2024-01-01,0.08\n")
    reset, = read(out / "events.csv")
    assert reset["rate_source"] == "PROJECTION"
    assert float(reset["rate_before"]) == pytest.approx(.07)
    assert float(reset["rate_after"]) == pytest.approx(.06)


def test_lag_and_independent_subsidy(calculate):
    out = calculate(sub_rate_type_cd="FLOAT", sub_interest_rate=".01", sub_coeff_index=".5",
                    sub_float_indicator="CBKEY1M", sub_indicator_lag_cd="-1M",
                    sub_payment_rule_period_cd="ENDDATE", sub_repricing_rule_start_dttm="2023-12-01",
                    sub_repricing_rule_period_cd="1M")
    reset, = read(out / "events.csv")
    assert reset["event_type"] == "SUB_REPRICING"
    assert float(reset["rate_before"]) == pytest.approx(.04)
    assert float(reset["rate_after"]) == pytest.approx(.045)
    expected = 100 * (31*.04 + 31*.045)
    assert float(read(out / "deal_summary.csv")[0]["total_subsidy"]) == pytest.approx(expected)
    assert sum(float(r["subsidy_cf"]) for r in read(out / "buckets.csv")) == pytest.approx(expected)


def test_prepayment_and_partial_schedule(calculate):
    out = calculate(principal_payment="2024-01-20,1000", prepayment_schedule="2024-01-11,500",
                    accrued_interest=0)
    flows = read(out / "cashflows.csv")
    assert [r["cash_flow_type"] for r in flows] == ["PREPAYMENT", "PRINCIPAL", "INTEREST", "CLOSE"]
    assert float(flows[-1]["amount"]) == 35000
    assert float(flows[-2]["amount"]) == pytest.approx(.1*(36500*11+36000*9+35000*12)/365)


def test_capitalization_and_transport(calculate):
    terms = dict(interest_payment="2024-01-10", capitalization_flg=1, accrued_interest=0)
    out = calculate(**terms)
    flows = read(out / "cashflows.csv")
    assert float(flows[1]["amount"]) == -100
    assert flows[1]["cash_flow_type"] == "CAPITALIZATION"
    assert float(flows[2]["amount"]) == pytest.approx(36600 * .1 * 22/365)
    assert float(read(out / "deal_summary.csv")[0]["total_principal"]) == 36500
    if json.loads(subprocess.check_output([os.environ["CFCORE_BIN"], "--features"]))["arrow"]:
        for fmt in ("arrow", "parquet"):
            assert read(calculate(transfer=fmt, **terms) / "cashflows.csv") == flows


def test_monthly_stub_is_not_an_extra_installment(calculate):
    out = calculate(discriminator="RGM", regular_payment_rule_start_dttm="2023-12-01",
                    regular_payment_rule_period_cd="1M", regular_payment_rule_day_num=15,
                    maturity_dttm="2024-02-20")
    flows = read(out / "cashflows.csv")
    assert [(r["payment_date"], float(r["amount"])) for r in flows
            if r["cash_flow_type"] in ("CLOSE", "PRINCIPAL")] == [
        ("2024-01-15", 18250), ("2024-02-20", 18250)
    ]


def test_last_annuity_clears_full_principal(calculate):
    out = calculate(discriminator="ANN", deal_dttm="2022-10-15")
    assert float(read(out / "deal_summary.csv")[0]["closing_balance"]) == 0
    assert float(read(out / "cashflows.csv")[-1]["amount"]) == 36500


@pytest.mark.parametrize("bad", ["-3", "NaN", "broken"])
def test_bad_accrued_is_recoverable(calculate, bad):
    out = calculate(accrued_interest=bad, sub_rate_type_cd="FIXED", sub_interest_rate=".01",
                    sub_payment_rule_period_cd="ENDDATE", sub_accrued_interest=bad)
    assert float(read(out / "deal_summary.csv")[0]["total_interest"]) == 620
    assert float(read(out / "deal_summary.csv")[0]["total_subsidy"]) == 62
    assert {r["field"] for r in read(out.parent / "warnings.csv")} == {"accrued_interest", "sub_accrued_interest"}
    assert not read(out.parent / "errors.csv")


def test_no_payment_before_rule_or_duplicate_final_month(calculate):
    out = calculate(discriminator="ANN", maturity_dttm="2024-04-25",
                    regular_payment_rule_start_dttm="2024-01-28", regular_payment_rule_period_cd="1M",
                    regular_payment_rule_day_num=10, accrued_interest=0, interest_rate=0)
    flows = read(out / "cashflows.csv")
    assert [r["payment_date"] for r in flows] == ["2024-02-10", "2024-03-10", "2024-04-25"]
    assert [float(r["amount"]) for r in flows] == pytest.approx([36500 / 3] * 3)


def test_partial_margin_uses_index_and_subsidy_uses_own_terms(calculate):
    out = calculate(rate_type_cd="FLOAT", interest_rate=".03", base_indicator_rate=".08",
                    current_period_interest_rate=".02", accrued_interest=0, sub_rate_type_cd="FLOAT",
                    sub_interest_rate=".01", sub_float_indicator="CBKEY1M", sub_base_indicator_rate=".03",
                    sub_accrued_interest=7, sub_day_convention_cd="ACT/ACT ISDA",
                    sub_payment_rule_period_cd="ENDDATE")
    summary, = read(out / "deal_summary.csv")
    assert float(summary["total_interest"]) == 320
    assert float(summary["total_subsidy"]) == pytest.approx(7 + 36500 * .04 * 32/366)
    assert read(out.parent / "warnings.csv")[0]["warning_code"] == "INDEX_FROM_CONTRACT_OR_HISTORY"


def test_monthly_percent_after_principal_two_in_same_month(calculate):
    terms = dict(discriminator="ANN", current_principal_amt=30000, accrued_interest=0,
                 regular_payment_rule_start_dttm="2023-12-01", regular_payment_rule_period_cd="1M",
                 maturity_dttm="2024-03-15", interest_rate=0, behavior_model_cd="MONTHLY_PERCENT",
                 behavior_model_params="2024-01=10% 2024-01=20% 2024-02=25%")
    out = calculate(**terms)
    flows = read(out / "cashflows.csv")
    assert [(r["cash_flow_type"], float(r["amount"])) for r in flows] == [
        ("PRINCIPAL", 10000), ("PREPAYMENT", 2000), ("PREPAYMENT", 3600),
        ("PRINCIPAL", 7200), ("PREPAYMENT", 1800), ("CLOSE", 5400)]
    if json.loads(subprocess.check_output([os.environ["CFCORE_BIN"], "--features"]))["arrow"]:
        for fmt in ("arrow", "parquet"):
            assert read(calculate(transfer=fmt, **terms) / "cashflows.csv") == flows


def test_scalar_percent_annuity_order_and_closure(calculate):
    out = calculate(discriminator="ANN", accrued_interest=0, maturity_dttm="2024-04-05",
                    regular_payment_rule_period_cd="1M", behavior_model_cd="MONTHLY_PERCENT",
                    behavior_model_params="10%")
    rows = read(out / "cashflows.csv")
    assert [r["cash_flow_type"] for r in rows] == ["INTEREST", "PRINCIPAL", "PREPAYMENT"] * 3 + ["INTEREST", "CLOSE"]
    balance = 36500
    for row in rows:
        amount = float(row["amount"])
        if row["cash_flow_type"] == "PREPAYMENT":
            assert amount == pytest.approx(balance * .1, abs=.005)
        if row["cash_flow_type"] != "INTEREST":
            balance -= amount
    assert balance == pytest.approx(0, abs=1e-8)


def test_annualized_prepayments_on_independent_dates(calculate):
    out = calculate(current_principal_amt=36000, accrued_interest=0, interest_rate=0,
                    behavior_model_cd="ANNUALIZED_PERCENT", behavior_model_params="1",
                    prepayment_dates="2024-01-01 2024-01-30")
    rows = read(out / "cashflows.csv")
    assert [float(r["amount"]) for r in rows] == pytest.approx([100, 2891.94, 33008.06])


def test_rejections_from_both_stages_and_no_partial_flows(tmp_path):
    binary = os.environ.get("CFCORE_BIN")
    if not binary:
        pytest.skip("set CFCORE_BIN to run the end-to-end checks")
    source = tmp_path / "source.csv"
    source.write_text(
        "deal_id;currency_id;discriminator;report_dttm;deal_dttm;maturity_dttm;current_principal_amt;"
        "interest_rate;rate_type_cd;day_convention_cd;prepayment_schedule;behavior_model_cd;behavior_model_params\n"
        "1;RUB;ANN;2024-01-01;2024-01-03;2025-01-01;100;0.1;FIXED;ACT/365;;;\n"
        "2;RUB;SIMPLE;2024-01-01;2023-01-01;2025-01-01;100;0.1;FIXED;ACT/365;"
        "2024-01-05,1 2024-01-07,2 2024-01-25,5;;\n"
        "3;RUB;ANN;2024-01-01;2023-01-01;2025-01-01;100;0.1;FIXED;ACT/365;;MONTHLY_PERCENT;110%\n"
    )
    out = tmp_path / "fail"
    main([str(source), "--output-dir", str(out), "--cfcore", binary, "--format", "csv"])
    assert not read(out / "core/cashflows.csv")
    assert {(r["deal_id"], r["error_code"]) for r in read(out / "errors.csv")} == {
        ("1", "NOT_YET_OPEN"), ("2", "INVALID_SCHEDULE"), ("3", "INVALID_PREPAYMENT_RATE")}


def test_forecast_diagnostics_and_subsidy_after_prepayment(calculate):
    terms = dict(accrued_interest=0, sub_accrued_interest=0, sub_rate_type_cd="FLOAT",
                 sub_interest_rate=".01", sub_base_indicator="CBKEY1M",
                 sub_interest_payment_rule_period_cd="ENDDATE", sub_repricing_rule_period_cd="1M",
                 sub_repricing_rule_start_dttm="2024-01-10", prepayment_schedule="2024-01-10,18250")
    out = calculate(**terms)
    assert read(out.parent / "warnings.csv") == [
        {"deal_id": "718", "field": "sub_float_indicator", "warning_code": "FLAT_INDEX"}]
    out = calculate(**terms, projection="2024-01-01,0.09\n")
    assert float(read(out / "deal_summary.csv")[0]["total_subsidy"]) == pytest.approx(
        100 * .08 * 10 + 50 * .10 * 22)
    assert read(out.parent / "warnings.csv")[0]["warning_code"] == "PROJECTION_LAST_POINT"


def test_empty_headers_do_not_change_economics(tmp_path):
    binary = os.environ.get("CFCORE_BIN")
    if not binary:
        pytest.skip("set CFCORE_BIN to run the end-to-end checks")
    header = ("deal_id;currency_id;discriminator;report_dttm;deal_dttm;maturity_dttm;current_principal_amt;"
              "interest_rate;rate_type_cd;day_convention_cd;accrued_interest;sub_rate_type_cd;"
              "sub_interest_rate;sub_payment_rule_period_cd;sub_repricing_rule_first_event_flg")
    rows = ["1;RUB;SIMPLE;2024-01-01;2023-12-01;2024-03-01;100;0.1;FIXED;ACT/365;0;;;;0",
            "2;RUB;SIMPLE;2024-01-01;2023-12-01;2024-03-01;100;0.1;FIXED;ACT/365;0;FIXED;.01;ENDDATE;0"]
    outputs = []
    for name, suffix in (("short", ""), ("wide", ";capitalization_flg;coeff_index;current_period_interest_rate;"
                                          "current_period_base_indicator_rate")):
        path = tmp_path / (name + ".csv")
        path.write_text(header + suffix + "\n" + "\n".join(row + ";"*suffix.count(";") for row in rows))
        output = tmp_path / name
        assert main([str(path), "--output-dir", str(output), "--format", "csv", "--cfcore", binary]) == 0
        assert not read(output / "errors.csv")
        assert len(read(output / "core/deal_summary.csv")) == 2
        outputs.append(read(output / "core/cashflows.csv"))
    assert outputs[0] == outputs[1]


@pytest.mark.parametrize("transfer", ["csv", "arrow", "parquet"])
def test_projected_loan_and_subsidy_share_one_curve(calculate, monkeypatch, transfer):
    import hashlib
    import math

    calls = []

    def points(day):
        calls.append(day.isoformat())
        return [(1 / 365, 8), (32 / 365, 8), (38 / 365, 10)]

    monkeypatch.setattr("normalizer.forwards.cbr_rates", points)
    terms = dict(rate_type_cd="FLOAT", interest_rate=".02", base_indicator="CBKEY1M",
                 current_period_base_indicator_rate=".04", coeff_index=".5",
                 repricing_rule_period_cd="1M", repricing_rule_start_dttm="2024-01-01",
                 sub_rate_type_cd="FLOAT", sub_interest_rate=".01", sub_float_indicator="CBKEY1M",
                 sub_payment_rule_period_cd="ENDDATE", sub_repricing_rule_start_dttm="2024-01-10",
                 sub_repricing_rule_period_cd="1M", sub_indicator_lag_cd="-3D", transfer=transfer)
    out = calculate(**terms)
    assert calls == ["2023-12-31"]
    loan, sub = read(out / "events.csv")
    assert loan["rate_source"] == sub["rate_source"] == "PROJECTION"
    assert float(loan["rate_before"]) == pytest.approx(.06)
    index = math.expm1(.08 * 31 / 365) * 365 / 31
    assert float(loan["rate_after"]) == pytest.approx(.02 + .5 * index)
    # Jan 10 reset with three days of lag fixes on Jan 7, extending to Feb 7.
    sub_index = math.expm1((.10 * 38 - .08 * 7) / 365) * 365 / 31
    assert float(sub["rate_after"]) == pytest.approx(.01 + sub_index)
    forecast = out.parent / "curves/cbkey1m.csv"
    manifest = json.loads((out / "run_manifest.json").read_text())
    assert manifest["cbkey1m"]["sha256"] == hashlib.sha256(forecast.read_bytes()).hexdigest()
    assert manifest["cbkey1m"]["source"] == "cbr-zcyc"
    assert len(read(forecast)) == 32
    assert not read(out.parent / "warnings.csv")

    out = calculate(**terms, projection="2024-01-01,0.12\n")
    assert calls == ["2023-12-31"]
    assert float(read(out / "events.csv")[0]["rate_after"]) == pytest.approx(.08)


def test_subsidy_conflicting_limits_warn_and_clear_both(calculate):
    terms = dict(sub_rate_type_cd="FIXED", sub_interest_rate=".04", sub_accrued_interest=0,
                 sub_payment_rule_period_cd="ENDDATE")
    out = calculate(**terms, sub_floor_limit_interest_rate=".08", sub_cap_limit_interest_rate=".02")
    assert float(read(out / "deal_summary.csv")[0]["total_subsidy"]) == pytest.approx(128)
    assert read(out.parent / "warnings.csv")[0]["warning_code"] == "CONFLICTING_SUB_LIMITS_CLEARED"
    out = calculate(**terms, sub_floor_limit_interest_rate="0", sub_cap_limit_interest_rate=".02")
    assert float(read(out / "deal_summary.csv")[0]["total_subsidy"]) == pytest.approx(64)
    assert not read(out.parent / "warnings.csv")


@pytest.mark.parametrize("maturity,dates", [
    ("2024-02-11", ["2024-01-10", "2024-02-11"]),
    ("2024-02-09", ["2024-01-10", "2024-02-09"]),
    ("2024-02-10", ["2024-01-10", "2024-02-10"]),
])
def test_simple_subsidy_maturity_month(calculate, maturity, dates):
    from datetime import date
    out = calculate(maturity_dttm=maturity, sub_rate_type_cd="FIXED", sub_interest_rate=".05",
                    sub_payment_rule_period_cd="1M", sub_payment_rule_start_dttm="2023-12-10",
                    sub_accrued_interest=0)
    flows = [r for r in read(out / "cashflows.csv") if r["cash_flow_type"] == "SUBSIDY"]
    assert [r["payment_date"] for r in flows] == dates
    days = (date.fromisoformat(maturity) - date(2023, 12, 31)).days
    assert sum(float(r["amount"]) for r in flows) == pytest.approx(5 * days)


@pytest.mark.parametrize("transfer", ["csv", "parquet", "arrow"])
def test_mr8_reduces_balance_but_preserves_earned_interest(calculate, transfer):
    terms = dict(discriminator="ANN", regular_payment_rule_start_dttm="2023-12-15",
                 regular_payment_rule_period_cd="1M", maturity_dttm="2024-03-15",
                 current_principal_amt=36000, interest_rate=".12", current_period_interest_rate=".16",
                 behavior_model_params="50%", account_cd="B_A_MR8_CRED", transfer=transfer)
    out = calculate(**terms)
    flows = read(out / "cashflows.csv")
    early = [r for r in flows if r["cash_flow_type"] == "PREPAYMENT"]
    assert [r["payment_date"] for r in early] == ["2024-01-01", "2024-01-30"]
    assert float(early[0]["amount"]) == 50
    coupon = next(r for r in flows if r["cash_flow_type"] == "INTEREST")
    assert float(coupon["amount"]) == pytest.approx((36000*17 + 35950*14)*.12/365)
    principal = next(r for r in flows if r["cash_flow_type"] == "PRINCIPAL")
    expected = 35950 * (.01 / (1 - 1.01**-3) - .12 * 31 / 365)
    assert float(principal["amount"]) == pytest.approx(expected)
    assert float(early[1]["amount"]) == round((35950 - expected)*.5*29/360, 2)
    assert float(read(out / "deal_summary.csv")[0]["total_principal"]) == pytest.approx(36000)
    assert {r["warning_code"] for r in read(out.parent / "warnings.csv")} == {
        "MR8_MODEL_FROM_ACCOUNT", "ASSUMED_MR8_FIRST_YEAR_GRID", "MR8_CONTRACT_RATE_USED"}
    out = calculate(**terms, behavior_model_cd="MR8_CRED", prepayment_dates="2024-02-02")
    assert [r["payment_date"] for r in read(out / "cashflows.csv")
            if r["cash_flow_type"] == "PREPAYMENT"] == ["2024-02-02"]
