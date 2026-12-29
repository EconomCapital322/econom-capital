"""Generate synthetic RUB contracts. No network or third-party packages required."""
import argparse
import csv
from pathlib import Path

FIELDS = """deal_id currency_id report_dttm deal_dttm maturity_dttm current_principal_amt
discriminator rate_type_cd interest_rate day_convention_cd accrued_interest side principal_payment
regular_payment_rule_period_cd regular_payment_rule_start_dttm base_indicator interest_payment
sub_rate_type_cd sub_interest_rate sub_float_indicator sub_base_indicator_rate sub_payment_rule_period_cd
sub_repricing_rule_start_dttm sub_repricing_rule_period_cd prepayment_schedule repricing_dttm_schedule""".split()


def contract(key, **params):
    row = dict(deal_id=key, currency_id="RUB", report_dttm="2026-09-30", deal_dttm="2026-09-01",
               maturity_dttm="2027-01-30", current_principal_amt="36500", discriminator="SIMPLE",
               rate_type_cd="FIXED", interest_rate="0.1", day_convention_cd="ACT/365",
               accrued_interest="0", side="ASSET")
    return {**row, **params}


def examples():
    good = [contract("001"), contract(2, side="LIABILITY", interest_rate="0"),
            contract(3, discriminator="ANN", regular_payment_rule_period_cd="1M",
                     regular_payment_rule_start_dttm="2026-10-30"),
            contract(4, discriminator="RGM", regular_payment_rule_period_cd="1M",
                     regular_payment_rule_start_dttm="2026-10-30")]
    extended = [contract(5, rate_type_cd="FLOAT", base_indicator="CBKEY1M",
                         repricing_dttm_schedule="2026-10-15 2026-11-15"),
                contract(6, prepayment_schedule="2026-10-15,500"),
                contract(7, rate_type_cd="FLOAT", base_indicator="CBKEY1M", interest_payment="2026-10-11",
                         sub_rate_type_cd="FLOAT", sub_interest_rate=".03", sub_float_indicator="CBKEY1M",
                         sub_base_indicator_rate=".04", sub_payment_rule_period_cd="ENDDATE",
                         sub_repricing_rule_start_dttm="2026-09-01", sub_repricing_rule_period_cd="1M")]
    bad = [contract(8, currency_id="USD"), contract(9, maturity_dttm="2027-02-30"),
           contract(10, principal_payment="2027-01-30,40000"), contract(11), contract("011"), contract("")]
    return {"basic": good, "extended": good + extended, "mixed": good + bad, "rejected": bad}


def write(path, rows):
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, FIELDS, delimiter=";", lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--count", type=int)
    parser.add_argument("--output", type=Path, default=Path("load.csv"))
    args = parser.parse_args()
    if args.count is None:
        for name, rows in examples().items():
            write(Path(__file__).with_name(name + ".csv"), rows)
    elif args.count > 0:
        write(args.output, (contract(i) for i in range(1, args.count+1)))
    else:
        parser.error("--count must be positive")
