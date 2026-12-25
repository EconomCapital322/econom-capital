"""Compare calculated and reference payment CSVs after grouping by deal, date and component."""

import argparse
from collections import defaultdict
import csv
from datetime import date, datetime
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import json
from pathlib import Path


COMPONENTS = {
    "PRINCIPAL": "principal",
    "PREPAYMENT": "principal",
    "CLOSE": "principal",
    "CAPITALIZATION": "principal",
    "INTEREST": "interest",
    "SUBSIDY": "subsidy",
}
FIELDS = {"instrument_id", "payment_date", "cash_flow_type", "amount"}
CENT = Decimal("0.01")
ZERO = Decimal(0)


def bank_rows(rows):
    required = {"deal_id", "payment_dttm", "princpl_payment_amt", "intrst_payment_amt", "sub_payment_amt"}
    if not required.issubset(rows.fieldnames or ()):
        raise ValueError("Invalid bank reference header")
    for row in rows:
        for field, component in (("princpl", "PRINCIPAL"), ("intrst", "INTEREST"), ("sub", "SUBSIDY")):
            value = row[field + "_payment_amt"]
            if value:
                yield {"instrument_id": row["deal_id"], "cash_flow_type": component, "amount": value,
                       "payment_date": datetime.strptime(row["payment_dttm"], "%d.%m.%Y").date().isoformat()}


def load_signs(path):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        signs = {}
        for row in csv.DictReader(stream, delimiter=";"):
            key = row["deal_id"].strip()
            if key in signs:
                raise ValueError(f"Duplicate deal {key}")
            signs[key] = -1 if (row.get("side") == "LIABILITY" or
                                Decimal(row["current_principal_amt"]) < 0) else 1
        return signs


def read_flows(path, *, bank=False, signs=None):
    deals = {}
    with path.open(encoding="utf-8-sig", newline="") as stream:
        rows = csv.DictReader(stream, delimiter=";" if bank else ",")
        if not bank and not FIELDS.issubset(rows.fieldnames or ()):
            raise ValueError(f"{path}: required columns are {', '.join(sorted(FIELDS))}")
        for row in (bank_rows(rows) if bank else rows):
            try:
                deal = row["instrument_id"].strip()
                payment = date.fromisoformat(row["payment_date"])
                component = COMPONENTS[row["cash_flow_type"].strip().upper()]
                amount = Decimal(row["amount"]) * (signs[deal] if signs is not None else 1)
                if not deal or not amount.is_finite():
                    raise ValueError
            except (AttributeError, InvalidOperation, KeyError, TypeError, ValueError):
                raise ValueError(f"{path}:{rows.line_num}: invalid deal, date, type or amount") from None
            flows = deals.setdefault(deal, defaultdict(Decimal))
            flows[payment, component] += amount
    for flows in deals.values():
        for key, amount in flows.items():
            flows[key] = amount.quantize(CENT, rounding=ROUND_HALF_UP)
    if not deals:
        raise ValueError(f"{path}: no payments")
    return deals


def compare(reference, candidate):
    differences = {}
    totals = dict.fromkeys(COMPONENTS.values(), ZERO)
    absolute = totals.copy()
    for deal in reference.keys() | candidate.keys():
        expected = reference.get(deal, {})
        calculated = candidate.get(deal, {})
        error = ZERO
        for key in expected.keys() | calculated.keys():
            delta = calculated.get(key, ZERO) - expected.get(key, ZERO)
            component = key[1]
            totals[component] += delta
            absolute[component] += abs(delta)
            error += abs(delta)
        differences[deal] = error
    return differences, totals, absolute


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("reference", type=Path)
    parser.add_argument("candidate", type=Path)
    parser.add_argument("--previous", type=Path, help="previous candidate to detect regressions")
    parser.add_argument("--bank-deals", type=Path, help="Signed bank reference and original deals CSV")
    parser.add_argument("--fail-on-regression", action="store_true")
    args = parser.parse_args()
    if args.fail_on_regression and not args.previous:
        parser.error("--fail-on-regression requires --previous")
    try:
        signs = load_signs(args.bank_deals) if args.bank_deals else None
        reference = read_flows(args.reference, bank=signs is not None)
        candidate = read_flows(args.candidate, signs=signs)
        errors, net, absolute = compare(reference, candidate)
        worst = min(errors, key=lambda deal: (-errors[deal], deal))
        report = {
            "sign_convention": "bank" if signs is not None else "as_provided",
            "net_difference": sum(net.values(), ZERO),
            "reference_deals": len(reference),
            "candidate_deals": len(candidate),
            "matched_deals": sum(errors[deal] == 0 for deal in reference.keys() & candidate.keys()),
            "missing_deals": sorted(reference.keys() - candidate.keys()),
            "unexpected_deals": sorted(candidate.keys() - reference.keys()),
            "net_difference_by_component": net,
            "absolute_error_by_component": absolute,
            "total_absolute_error": sum(absolute.values(), ZERO),
            "worst_deal": {"instrument_id": worst, "absolute_error": errors[worst]},
        }
        if args.previous:
            previous = read_flows(args.previous, signs=signs)
            old_errors, _, _ = compare(reference, previous)
            report["worsened_deals"] = [
                {"instrument_id": deal, "previous_error": old_errors.get(deal, ZERO),
                 "absolute_error": errors.get(deal, ZERO)}
                for deal in sorted(errors.keys() | old_errors.keys())
                if (errors.get(deal, ZERO) > old_errors.get(deal, ZERO)
                    or (deal in reference and deal in previous and deal not in candidate))
            ]
    except (OSError, ValueError, InvalidOperation, KeyError, TypeError) as error:
        parser.exit(2, f"{error}\n")
    print(json.dumps(report, indent=2, default=str))
    if args.fail_on_regression and (report["worsened_deals"] or report["missing_deals"] or report["unexpected_deals"]):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
