"""Independent cash flow and PV checks through the normalizer and real cfcore."""

import csv
from decimal import Decimal as D
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
from threading import Thread

import pytest

from normalizer.__main__ import main
from normalizer.curves import CODES
from normalizer.discounting import LABELS
from normalizer.scenario_config import load_config, iso_date
from normalizer.scenarios import rows

DAY = "2023-12-31"
BASE = dict(deal_id=1, currency_id="RUB", report_dttm=DAY, deal_dttm="2023-12-01",
            maturity_dttm="2024-02-01", current_principal_amt=36500, discriminator="SIMPLE",
            rate_type_cd="FIXED", interest_rate=".1", day_convention_cd="ACT/365", accrued_interest=0,
            portfolio_key=10)
CUSTOM = {
    "base": {"projection": "base.csv", "projection_units": "fraction"},
    "parallel_up": {"projection": "up.csv", "projection_units": "fraction",
                    "prepayment_rules": [{"portfolio_key": 20, "model": "ANNUALIZED_PERCENT",
                                           "rate": .6}]},
    "parallel_down": {"projection": "base.csv", "projection_units": "fraction"},
}


def curve_payload():
    tenors = [.0028, .0417, .1667, .375, .625, .875, 1.25, 1.75, 2.5, 3.5, 4.5, 5.5,
              6.5, 7.5, 8.5, 9.5, 12.5, 17.5, 25, 32.5, 37.5, 42.5, 47.5]
    return {
        "reportDate": DAY, "source": "moex", "dataProvenance": "market",
        "runId": "3025ecdd-9feb-4aeb-98d9-186d936a7c29", "completedAt": DAY + "T18:00:00Z",
        "usedParameters": {"mode": "standard", "p": 4, "k": 5, "d": 3},
        "curves": [
            {"curveCode": code, "points": [
                {"bucketLabel": label, "tenorYears": tenor, "ratePercent": 1,
                 "discountFactor": .8 if code == "parallel_up" else .9}
                for label, tenor in zip(LABELS, tenors, strict=True)]}
            for code in CODES],
    }


def save_deals(path, deals):
    with path.open("w", newline="") as stream:
        writer = csv.DictWriter(stream, list(dict.fromkeys(key for row in deals for key in row)), delimiter=";")
        writer.writeheader()
        writer.writerows(deals)


@pytest.fixture
def portfolio(tmp_path, monkeypatch):
    core = os.getenv("CFCORE_BIN")
    if not core:
        pytest.skip("set CFCORE_BIN to run the scenario CLI")
    deals = [
        BASE,
        dict(BASE, deal_id=2, side="LIABILITY"),
        dict(BASE, deal_id=3, rate_type_cd="FLOAT", interest_rate=".02", base_indicator="CBKEY1M",
             coeff_index=".5", current_period_interest_rate=".03", current_period_base_indicator_rate=".04",
             base_indicator_rate=".04"),
        dict(BASE, deal_id=4, sub_rate_type_cd="FLOAT", sub_interest_rate=".01",
             sub_float_indicator="CBKEY1M", sub_base_indicator_rate=".04",
             sub_repricing_rule_start_dttm="2023-12-01", sub_repricing_rule_period_cd="1M",
             sub_payment_rule_period_cd="ENDDATE"),
        dict(BASE, deal_id=5, portfolio_key=20, current_principal_amt=36000,
             behavior_model_cd="ANNUALIZED_PERCENT", behavior_model_params=".3",
             prepayment_dates="2024-01-01 2024-01-30"),
        dict(BASE, deal_id=6, rate_type_cd="FLOAT", interest_rate=".02", base_indicator="CBKEY1M",
             base_indicator_rate=".04", repricing_final_rate_schedule="2024-01-01,.20"),
    ]
    deals_path = tmp_path / "deals.csv"
    save_deals(deals_path, deals)
    curves_path = tmp_path / "curves.json"
    curves_path.write_text(json.dumps(curve_payload()))
    (tmp_path / "base.csv").write_text("date,value\n2024-01-01,0.08\n")
    (tmp_path / "up.csv").write_text("date,value\n2024-01-01,0.12\n")

    def unexpected(*args, **kwargs):
        pytest.fail("Replay must not contact the curve API")

    def cli(*, output="out", scenario="parallel_up", scenarios=None, configure=True,
            mode="full_scenario", extra=(), offline=True):
        target = tmp_path / output
        args = [str(deals_path), "--output-dir", str(target), "--cfcore", str(Path(core).resolve()),
                "--threads", "2", "--events", "--curve-scenario", scenario]
        if mode:
            args.extend(["--scenario-mode", mode])
        if offline:
            args.extend(["--curves-result", str(curves_path)])
        if configure:
            config = tmp_path / "config.json"
            config.write_text(json.dumps({"mode": mode, "report_date": DAY,
                                          "scenarios": CUSTOM if scenarios is None else scenarios}))
            args.extend(["--scenario-config", str(config)])
        with monkeypatch.context() as patch:
            if offline:
                patch.setattr("normalizer.curves.CurvesClient.request", unexpected)
            assert main(args + list(extra)) == 0
        return target

    return cli, deals_path, curves_path


def get_pvs(path, scenario):
    return {r["instrument_id"]: D(r["present_value"])
            for r in rows(path / "scenarios" / scenario / "core" / "discounted_deal_summary.csv")}


def test_full_scenarios_cashflows_and_replay(portfolio):
    cli, _, _ = portfolio
    target = cli()
    base_path = target / "scenarios/base/core"
    stress_path = target / "scenarios/parallel_up/core"
    base = get_pvs(target, "base")
    stress = get_pvs(target, "parallel_up")
    assert base["1"] == -base["2"] == D("36820") * D(".9")
    assert stress["1"] == -stress["2"] == D("36820") * D(".8")
    assert base["3"] == D("36693") * D(".9")  # 100 per rate-day: .07 + 31 * .06
    assert stress["3"] == D("36755") * D(".8")  # .07 + 31 * .08
    assert base["6"] / D(".9") == stress["6"] / D(".8")

    def totals(folder):
        return {r["instrument_id"]: r for r in rows(folder / "deal_summary.csv")}

    b, s = totals(base_path), totals(stress_path)
    assert D(b["4"]["total_interest"]) == D(s["4"]["total_interest"]) == 320
    assert D(s["4"]["total_subsidy"]) - D(b["4"]["total_subsidy"]) == 124
    assert D(s["5"]["total_interest"]) < D(b["5"]["total_interest"])
    for row in (b["5"], s["5"]):
        assert D(row["total_principal"]) == 36000
        assert D(row["closing_balance"]) == 0
    prepayments = [r for r in rows(stress_path / "cashflows.csv")
                   if r["instrument_id"] == "5" and r["cash_flow_type"] == "PREPAYMENT"]
    assert [r["payment_date"] for r in prepayments] == ["2024-01-01", "2024-01-30"]
    assert [D(r["amount"]) for r in prepayments] == [D("60"), D("1737.10")]

    valuation = list(rows(target / "scenario_portfolio_summary.csv"))
    assert [r["scenario"] for r in valuation] == ["base", "parallel_up"]
    assert D(valuation[1]["portfolio_pv"]) == sum(stress.values())
    assert D(valuation[1]["dnpv"]) == sum(stress.values()) - sum(base.values())
    for name in ("scenario_deal_summary.csv", "scenario_product_summary.csv", "scenario_flow_bucket_summary.csv"):
        stressed = [r for r in rows(target / name) if r["scenario"] == "parallel_up"]
        assert sum(D(r["dnpv"]) for r in stressed) == D(valuation[1]["dnpv"])

    replay = cli(output="replay", configure=False, extra=(
        "--scenario-config", str(target / "scenario_replay.json"), "--scenario-aggregate-only",
    ))
    for name in ("scenario_deal_summary.csv", "scenario_product_summary.csv",
                 "scenario_flow_bucket_summary.csv", "scenario_portfolio_summary.csv"):
        assert (target / name).read_bytes() == (replay / name).read_bytes()
    assert not list(replay.rglob("cashflows.csv"))
    assert not list(replay.rglob("discounted_cashflows.csv"))


def test_identical_and_discount_only_match_legacy(portfolio, monkeypatch):
    cli, _, curves = portfolio
    same = cli(scenario="parallel_down")
    assert get_pvs(same, "parallel_down") == get_pvs(same, "base")
    assert [D(r["dnpv"]) for r in rows(same / "scenario_portfolio_summary.csv")] == [0, 0]
    assert (same / "scenarios/base/core/cashflows.csv").read_bytes() == (
        same / "scenarios/parallel_down/core/cashflows.csv").read_bytes()
    calls = []

    def result(self, day):
        from normalizer.scenario_config import read_json
        calls.append(day.isoformat())
        raw = curves.read_bytes()
        return read_json(raw), raw

    monkeypatch.setattr("normalizer.curves.CurvesClient.result", result)
    managed = cli(output="discount", scenario="all", mode="discount_only",
                  scenarios={"base": CUSTOM["base"]}, offline=False,
                  extra=("--curves-url", "http://localhost:8000"))
    legacy = cli(output="legacy", scenario="all", mode=None, configure=False, offline=False,
                 extra=("--curves-url", "http://localhost:8000", "--projection", str(curves.with_name("base.csv"))))
    assert calls == [DAY, DAY]
    for code in CODES:
        expected = {r["instrument_id"]: D(r["present_value"])
                    for r in rows(legacy / "core/discounted_deal_summary.csv") if r["curveCode"] == code}
        assert get_pvs(managed, code) == expected


@pytest.mark.parametrize("failure", ["missing_forecast", "missing_curve", "wrong_midpoints", "invalid_rule"])
def test_failed_portfolio_never_publishes_values(portfolio, failure):
    cli, _, curves = portfolio
    config = {"base": CUSTOM["base"]}
    if failure == "missing_curve":
        payload = curve_payload()
        payload["curves"].pop()
        curves.write_text(json.dumps(payload))
    if failure == "wrong_midpoints":
        payload = curve_payload()
        for curve in payload["curves"]:
            curve["points"][0]["tenorYears"] = .001
        curves.write_text(json.dumps(payload))
    if failure == "invalid_rule":
        config["parallel_up"] = dict(CUSTOM["parallel_up"], prepayment_rules=[
            {"deal_id": 5, "model": "ANNUALIZED_PERCENT", "rate": 1.2},
        ])
    with pytest.raises(SystemExit) as exc:
        cli(scenarios=config)
    assert exc.value.code == 2
    output = curves.parent / "out"
    manifest = json.loads((output / "scenario_manifest.json").read_bytes())
    assert manifest["status"] == "failed"
    assert manifest["errors"] > 0
    assert not (output / "scenarios").exists()
    assert not (output / "scenario_portfolio_summary.csv").exists()
    if failure == "missing_forecast":
        assert manifest["scenarios"]["base"]["status"] == "ready"
        assert manifest["scenarios"]["parallel_up"]["status"] == "failed"
        rejected = [r for r in rows(output / "errors.csv") if r["error_code"] == "MISSING_SCENARIO_PROJECTION"]
        assert {r["deal_id"] for r in rejected} == {"3", "4"}


@pytest.mark.parametrize("value", [
    '{"scenarios":{"base":{},"base":{}}}',
    '{"scenarios":{"oops":{}}}',
    '{"report_date":"20231231"}',
    '{"scenarios":{"base":{"projection":"unknown.csv","projection_units":"fraction"}}}',
    '{"scenarios":{"base":{"projection":"unknown.csv","projection_units":"percent"}}}',
    '{"scenarios":{"base":{"projection_policy":"flat","projection":"base.csv"}}}',
    '{"scenarios":{"base":{"prepayment_multiplier":true}}}',
    '{"scenarios":{"base":{"prepayment_multiplier":NaN}}}',
])
def test_config_rejects_ambiguous_values(tmp_path, value):
    path = tmp_path / "config.json"
    path.write_text(value)
    with pytest.raises((ValueError, FileNotFoundError)):
        load_config(path, "full_scenario", iso_date(DAY), online=False)


def test_all_seven_and_columnar_output(portfolio):
    cli, _, _ = portfolio
    features = json.loads(subprocess.check_output([os.environ["CFCORE_BIN"], "--features"]))
    transport = ("--format", "parquet", "--flows-format", "parquet") if features["parquet"] else ()
    custom = {code: CUSTOM.get(code, CUSTOM["base"]) for code in CODES}
    target = cli(scenario="all", scenarios=custom, extra=transport)
    report = list(rows(target / "scenario_portfolio_summary.csv"))
    assert [r["scenario"] for r in report] == list(CODES)
    manifest = json.loads((target / "scenario_manifest.json").read_bytes())
    assert manifest["worst_scenario"] == "parallel_up"
    assert all(v["status"] == "ready" for v in manifest["scenarios"].values())


def test_pinned_api_and_explicit_flat_index(portfolio):
    cli, _, curves = portfolio
    raw = curves.read_bytes()
    run_id = json.loads(raw)["runId"]
    history = curves.with_name("history.csv")
    history.write_text("date,value\n2023-12-31,0.04\n")
    calls = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            calls.append(self.path)
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(raw)

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        worker = Thread(target=server.serve_forever)
        worker.start()
        try:
            out = cli(scenarios={"base": CUSTOM["base"], "parallel_up": {"projection_policy": "flat"}},
                      offline=False, extra=("--curves-url", f"http://127.0.0.1:{server.server_port}",
                                            "--curves-run-id", run_id, "--fallback-fixings", str(history)))
        finally:
            server.shutdown()
            worker.join()
    assert calls == [f"/api/v1/curve-runs/{run_id}/result"]
    assert (out / "curves/standard-result.json").read_bytes() == raw
    assert "FLAT_INDEX" in (out / "warnings.csv").read_text()
    assert (out / "index_history.csv").read_bytes() == history.read_bytes()
