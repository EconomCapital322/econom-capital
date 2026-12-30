"""Loopback smoke. Write only to an explicitly selected empty test installation."""

import argparse
import json
import time
from urllib.request import ProxyHandler, Request, build_opener


def require(ok, message):
    if not ok:
        raise SystemExit(message)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8780)
    parser.add_argument("--create-synthetic", action="store_true")
    args = parser.parse_args()
    base = f"http://127.0.0.1:{args.port}"
    http = build_opener(ProxyHandler({}))

    def get(path, payload=None):
        data = json.dumps(payload).encode() if payload is not None else None
        req = Request(base + path, data=data, headers={"Content-Type": "application/json"})
        with http.open(req, timeout=15) as result:
            return json.load(result)

    for path in ("/", "/curve-ui/curves.js", "/curve-ui/curves.css"):
        with http.open(base + path, timeout=10) as response:
            require(response.read(1), f"Empty resource {path}")
    services = get("/api/services")
    require(services["calculator"] and services["curves"], "Core or curves API unavailable")
    require(not services["llm"], "Unexpected LLM provider")
    print("Web, embedded curves, calculator and API available")
    if not args.create_synthetic:
        return
    require(get("/api/workspace") is None, "Use an empty test project")
    job = get("/api/run", dict(valuationDate="2026-10-30", periods=4, count=24, monthly=4,
                               seed="4317", liabilityShare=30, demoCurves=True))["job"]
    for _ in range(240):
        status = get("/api/job/" + job)
        require(status["state"] != "failed", "Synthetic job failed")
        if status["state"] == "ready":
            break
        time.sleep(0.5)
    else:
        raise SystemExit("Synthetic job timed out")
    work = get("/api/workspace")
    require(work["report"]["status"] == "verified" and work["report"]["analysisId"] == status["analysisId"],
            "Unexpected revision or valuation")
    require([p["deals"] for p in work["periods"]] == [24, 28, 32, 36], "Deal counts differ")
    for period in work["periods"]:
        snapshot = get(f"/api/export/{work['id']}/{period['date']}/standard-result.json")
        require(period["curveSource"] == "fixture" and len(snapshot["curves"]) == 7
                and snapshot["runId"] == period["runId"], "Curve mismatch")
    print("Verified synthetic valuation, four dates and seven scenarios")


if __name__ == "__main__":
    main()
