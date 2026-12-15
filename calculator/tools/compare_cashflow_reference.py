"""Compare calculated and reference payment CSVs after grouping by deal, date and component."""

import argparse
from collections import defaultdict
import csv
from datetime import date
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


def read_flows(path):
    deals = {}
    with path.open(encoding="utf-8-sig", newline="") as stream:
        rows = csv.DictReader(stream)
        if not FIELDS.issubset(rows.fieldnames or ()):
            raise ValueError(f"{path}: required columns are {', '.join(sorted(FIELDS))}")
        for row in rows:
            try:
                deal = row["instrument_id"].strip()
                payment = date.fromisoformat(row["payment_date"])
                component = COMPONENTS[row["cash_flow_type"].strip().upper()]
                amount = Decimal(row["amount"])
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
    args = parser.parse_args()
    try:
        reference, candidate = read_flows(args.reference), read_flows(args.candidate)
        errors, net, absolute = compare(reference, candidate)
        worst = min(errors, key=lambda deal: (-errors[deal], deal))
        report = {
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
            previous = read_flows(args.previous)
            old_errors, _, _ = compare(reference, previous)
            report["worsened_deals"] = [
                {"instrument_id": deal, "previous_error": old_errors.get(deal, ZERO),
                 "absolute_error": errors.get(deal, ZERO)}
                for deal in sorted(errors.keys() | old_errors.keys())
                if (errors.get(deal, ZERO) > old_errors.get(deal, ZERO)
                    or (deal in reference and deal in previous and deal not in candidate))
            ]
    except (OSError, ValueError, InvalidOperation) as error:
        parser.exit(2, f"{error}\n")
    print(json.dumps(report, indent=2, default=str))


if __name__ == "__main__":
    main()
