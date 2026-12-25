import json
from pathlib import Path
import subprocess
import sys


def test_signed_reference_and_regression(tmp_path):
    script = Path(__file__).resolve().parents[2] / "tools/compare_cashflow_reference.py"
    deals, bank, old, new = [tmp_path / name for name in ("deals", "bank", "old", "new")]
    deals.write_text("deal_id;current_principal_amt\n1;-100\n")
    bank.write_text("deal_id;payment_dttm;princpl_payment_amt;intrst_payment_amt;sub_payment_amt\n"
                    "1;01.01.2025;-10;;\n")
    header = "instrument_id,payment_date,cash_flow_type,amount\n"
    old.write_text(header + "1,2025-01-01,CLOSE,5.005\n1,2025-01-01,PREPAYMENT,4.995\n")
    new.write_text(header + "1,2025-01-01,PRINCIPAL,11\n")
    cmd = [sys.executable, script, bank, new, "--previous", old, "--bank-deals", deals, "--fail-on-regression"]
    result = subprocess.run(cmd, capture_output=True, text=True)
    assert result.returncode == 1
    assert json.loads(result.stdout)["net_difference"] == "-1.00"
    new.write_bytes(old.read_bytes())
    assert json.loads(subprocess.check_output(cmd))["matched_deals"] == 1
