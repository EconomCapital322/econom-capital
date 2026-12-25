"""Write a synthetic, offline portfolio and curve-response fixture."""

import argparse
import csv
import json
from pathlib import Path

from normalizer.curves import CODES
from normalizer.discounting import LABELS
from normalizer.scenarios import MIDPOINTS

DAY = "2023-12-31"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    folder = parser.parse_args().directory
    folder.mkdir(parents=True)
    fixed = dict(deal_id=1, currency_id="RUB", report_dttm=DAY, deal_dttm="2023-12-01",
                 maturity_dttm="2024-02-01", current_principal_amt=36500, discriminator="SIMPLE",
                 rate_type_cd="FIXED", interest_rate=".1", day_convention_cd="ACT/365",
                 accrued_interest=0, portfolio_key=10)
    deals = [
        fixed,
        dict(fixed, deal_id=2, side="LIABILITY"),
        dict(fixed, deal_id=3, rate_type_cd="FLOAT", interest_rate=".02", base_indicator="CBKEY1M",
             base_indicator_rate=".04", coeff_index=".5"),
        dict(fixed, deal_id=4, sub_rate_type_cd="FLOAT", sub_interest_rate=".01",
             sub_float_indicator="CBKEY1M", sub_base_indicator_rate=".04",
             sub_repricing_rule_start_dttm="2023-12-01", sub_repricing_rule_period_cd="1M",
             sub_payment_rule_period_cd="ENDDATE"),
        dict(fixed, deal_id=5, portfolio_key=20, current_principal_amt=36000,
             behavior_model_cd="ANNUALIZED_PERCENT", behavior_model_params=".3",
             prepayment_dates="2024-01-01 2024-01-30"),
    ]
    with (folder / "deals.csv").open("w", newline="") as stream:
        writer = csv.DictWriter(stream, list(dict.fromkeys(key for row in deals for key in row)), delimiter=";")
        writer.writeheader()
        writer.writerows(deals)

    settings = {}
    curves = []
    for code, df, index in zip(CODES, (.9, .8, .95, .88, .92, .85, .91),
                               (.08, .12, .04, .09, .07, .11, .06), strict=True):
        forecast = f"{code}.csv"
        (folder / forecast).write_text(f"date,value\n2024-01-01,{index}\n", encoding="utf-8")
        settings[code] = {"projection": forecast, "projection_units": "fraction"}
        curves.append({"curveCode": code, "points": [
            {"bucketLabel": label, "tenorYears": float(tenor), "ratePercent": 0, "discountFactor": df}
            for label, tenor in zip(LABELS, MIDPOINTS, strict=True)
        ]})
    settings["parallel_up"]["prepayment_rules"] = [
        {"portfolio_key": 20, "model": "ANNUALIZED_PERCENT", "rate": .6},
    ]
    (folder / "scenarios.json").write_text(json.dumps({
        "mode": "full_scenario", "report_date": DAY, "scenarios": settings,
    }, indent=2) + "\n", encoding="utf-8")
    # These are test inputs in the shape of the production endpoint. DF and
    # rates were chosen independently, and no market data were used.
    (folder / "mock-curves.json").write_text(json.dumps({
        "reportDate": DAY, "source": "moex", "dataProvenance": "market",
        "runId": "3025ecdd-9feb-4aeb-98d9-186d936a7c29", "completedAt": DAY + "T18:00:00Z",
        "usedParameters": {"mode": "standard", "p": 4, "k": 5, "d": 3},
        "curves": curves,
    }, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
