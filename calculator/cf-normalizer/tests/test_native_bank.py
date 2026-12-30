"""Differential checks against INP-14 v3, including ordering across row groups."""
import csv
import json
import os
from pathlib import Path
import subprocess

import pyarrow.parquet as pq
import pytest

from normalizer.native import run
from normalizer.reader import read_csv
from normalizer.processor import normalize_deals
from normalizer.writer import write_parquet


@pytest.fixture(scope="module")
def core():
    path = os.getenv("CFCORE_BIN")
    if not path or not json.loads(subprocess.check_output([path, "--features"])).get("bank_v3"):
        pytest.skip("requires cfcore with bank_v3")
    return Path(path)


def check(source, root, core, threads, batch):
    frame = read_csv(source)
    rejected = []
    ref = normalize_deals(frame, contractual_v3=True, use_default_key_rate=True,
                          product_rules={("profile", "INDEPENDENT_SUBSIDY"): ("FIXED", "", "")},
                          rejected_positions=rejected)
    write_parquet(ref.deals, root / "expected.parquet")
    out = root / "cpp"
    result = run(source, out, core, True, threads, batch)
    assert result.count == ref.deals.height
    assert result.rejected == len(rejected)
    assert pq.read_table(out / "source.parquet").to_pydict() == frame.to_dict(as_series=False)
    actual = pq.read_table(out / "normalized_deals.parquet")
    expected = pq.read_table(root / "expected.parquet")
    assert actual.schema == expected.schema
    for name in actual.column_names:
        assert actual[name].to_pylist() == expected[name].to_pylist(), name
    for file, data in [("quarantine.csv", ref.quarantine), ("warnings.csv", ref.warnings)]:
        with (out / file).open(encoding="utf-8", newline="") as stream:
            assert list(csv.reader(stream)) == [data.columns] + [
                [v or "" for v in row] for row in data.iter_rows()]
    if rejected:
        assert pq.read_table(out / "positions.parquet")["position"].to_pylist() == rejected


@pytest.mark.parametrize("name", ["basic", "extended", "mixed", "rejected"])
def test_demo(tmp_path, core, name):
    path = Path(__file__).resolve().parents[3] / "factor-analysis/examples/cf_demo"
    check(path / f"{name}.csv", tmp_path, core, 2, 3)


BASE = dict(currency_id="RUB", report_dttm="2024-02-29", deal_dttm="2023-12-01",
            maturity_dttm="2050-12-31", current_principal_amt="1\u202f000,001",
            discriminator="SIMPLE", rate_type_cd="FIXED", interest_rate="10.00001%",
            day_convention_cd="ACT/ACT", accrued_interest="0")


def write(path, rows, sep=";"):
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        f.write("sep=" + sep + "\r\n")
        w = csv.DictWriter(f, fieldnames=sorted(set().union(*rows)), delimiter=sep)
        w.writeheader()
        w.writerows(rows)


@pytest.mark.parametrize("threads,batch", [(1,1), (2,7), (4,256), (8,1024), (4,8192)])
def test_rules_order_and_precision(core, tmp_path, threads, batch):
    values = [
        dict(deal_id="000001"), dict(product='рубль "1"\n2;'),
        dict(currency_id="USD", portfolio_key="0"), dict(portfolio_key="-123"),
        dict(rate_type_cd="FLOAT", interest_rate="−0,1%", base_indicator="CBKEY1M",
             repricing_dttm_schedule="2026-03-01 2026-02-01", indicator_lag_cd="-03D"),
        dict(rate_type_cd="float", base_indicator_rate="0", base_indicator="custom"),
        dict(current_principal_amt="-1E-270", interest_rate="0"),
        dict(current_principal_amt="1.7976931348623157E308", interest_rate="1e-1%"),
        dict(current_principal_amt="0"), dict(current_principal_amt="1e-500"),
        dict(interest_rate="NaN"), dict(interest_rate="Infinity"), dict(interest_rate="1e500"),
        dict(interest_rate="0.123456789012345678901234567890123456789%"),
        dict(report_dttm="29.02.2023"), dict(report_dttm="02/03/2024"), dict(report_dttm="02/29/2024"),
        dict(interest_payment="2027-01-30 2026-01-30", principal_payment="2028-02-29,100"),
        dict(interest_payment="2030-02-29"), dict(principal_payment="2026-03-01,-1"),
        dict(accrued_interest="-1", interest_rate="110%", capitalization_flg="1"),
        dict(behavior_model_cd="MONTHLY_PERCENT", behavior_model_params="2026-07=0.1 2026-03=25%"),
        dict(behavior_model_cd="ANNUALIZED_PERCENT", behavior_model_params="50%"),
        dict(account_cd="B_A_MR8_CRED", behavior_model_params=".1", discriminator="ANN"),
        dict(sub_rate_type_cd="FIXED", sub_interest_rate="0.01", sub_interest_payment_rule_period_cd="end date",
             sub_cap_limit_interest_rate="1%", sub_floor_limit_interest_rate="2%"),
        dict(sub_rate_type_cd="FLOAT", sub_interest_rate="1%", sub_base_indicator="CBKEY1M",
             sub_payment_rule_period_cd="1M", sub_indicator_lag_cd="-1M"),
        dict(deal_id='bad,"\nline'), dict(deal_id="9223372036854775808"), dict(deal_id="-9223372036854775808"),
        dict(interest_rate="1.001", cap_limit_interest_rate=".1000000000000000000001",
             floor_limit_interest_rate=".1000000000000000000002"),
        dict(deal_id=""), dict(product="x"*100000),
    ]
    rows = [{**BASE, "deal_id": i+1, **values[i % len(values)]} for i in range(1100)]
    rows[-1]["deal_id"] = "+1"
    path = tmp_path / "input.csv"
    write(path, rows, "\t" if threads==2 else "," if threads==4 else ";")
    check(path, tmp_path, core, threads, batch)


def test_archive_row_group_boundary(tmp_path, core):
    rows = [dict(BASE, deal_id=i) for i in range(16385)]
    rows[-1]["deal_id"] = "016383"
    rows[-1]["portfolio_key"] = 0
    source = tmp_path / "boundary.csv"
    write(source, rows)
    check(source, tmp_path, core, 4, 4096)


def test_global_errors(tmp_path, core):
    source = tmp_path / "bad.csv"
    for text in ("", "deal_id;report_dttm\n1;x", "deal_id;DEAL_ID\n1;2",
                 ";".join([*BASE, "deal_id"]) + "\n"):
        source.write_text(text, encoding="utf-8")
        with pytest.raises(ValueError):
            run(source, tmp_path / "out", core, False)


def test_invalid_csv_does_not_publish_incomplete_source(tmp_path, core):
    import polars as pl
    source = tmp_path / "bad.csv"
    write(source, [dict(BASE, deal_id="1")])
    with source.open("ab") as stream:
        stream.write(b'"unterminated;\xff\n')
    out = tmp_path / "out"
    with pytest.raises((ValueError, pl.exceptions.PolarsError)):
        run(source, out, core, False)
    assert not list(out.glob("source.*"))
