"""Linux Docker benchmark. Run with PYTHONPATH=.:../calculator/cf-normalizer/src from factor-analysis."""
import argparse
import json
import os
from pathlib import Path
import tempfile
import threading
import time

from generate import examples, write
from service import single_date


def rows(kind, count):
    demo = examples()["extended"]
    samples = {"simple": demo[:1], "ann": demo[2:3], "float": demo[4:5],
               "sub": demo[6:7], "mixed": demo, "bad": demo[:1]}[kind]
    for i in range(count):
        row = dict(samples[i % len(samples)], deal_id=i+1)
        if kind == "bad" and i % 2:
            row["currency_id"] = "USD"
        yield row


def measure(source, mode, threads, batch, only_native):
    os.environ.update(SPECTRUM_NORMALIZER=mode, SPECTRUM_NORMALIZER_THREADS=str(threads),
                      SPECTRUM_NORMALIZER_BATCH=str(batch), SPECTRUM_PROFILE_NORMALIZER="1")
    group = Path("/sys/fs/cgroup")
    def counter(file, name):
        return int(dict(line.split() for line in (group / file).read_text().splitlines())[name])

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        stop = threading.Event()
        metrics = {}
        peak = disk = 0

        def sample():
            nonlocal peak, disk
            while not stop.wait(.1):
                peak = max(peak, counter("memory.stat", "anon"))
                try:
                    disk = max(disk, sum(p.stat().st_size for p in root.rglob("*") if p.is_file()))
                except FileNotFoundError:
                    pass

        def progress(done, total, message, phase):
            if phase == "index" and not metrics:
                for path in root.glob("*/output/timings.json"):
                    metrics.update(json.loads(path.read_text()))
                    metrics.setdefault("before_index", time.monotonic()-start)
                    metrics.setdefault("input_parquet", (path.parent / "normalized_deals.parquet").stat().st_size)
        sampler = threading.Thread(target=sample)
        cpu = counter("cpu.stat", "usage_usec")
        start = time.monotonic()
        sampler.start()
        try:
            if only_native:
                from normalizer.native import run
                bank = run(source, root, single_date.core_path(), True, threads, batch)
                metrics.update(bank.metrics)
                accepted, flows = bank.count, None
            else:
                result = single_date.calculate_file(source, root, flows_only=True, progress=progress)
                accepted = result["count"]
        finally:
            stop.set()
            sampler.join()
        seconds = time.monotonic()-start
        cpu = (counter("cpu.stat", "usage_usec")-cpu)/1e6
        size = sum(p.stat().st_size for p in root.rglob("*") if p.is_file())
        if not only_native:
            flows = json.loads((root / ("portfolio-" + result["id"]) / "portfolio.json").read_text())["flows"]
        print(json.dumps(dict(metrics, mode=mode, threads=threads, batch=batch, file=source.name,
                              csv_bytes=source.stat().st_size, accepted=accepted, flows=flows,
                              total=seconds, anon=peak, disk=disk, saved=size, cpu=cpu)), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("cases", nargs="+", help="simple:10000 mixed:10000 bad:10000 ...")
    parser.add_argument("--modes", default="python,cpp")
    parser.add_argument("--threads", default="4")
    parser.add_argument("--batches", default="8192")
    parser.add_argument("--repeat", type=int, default=1)
    parser.add_argument("--only-native", action="store_true", help="time CSV through normalized Parquet without CF")
    args = parser.parse_args()
    if args.only_native:
        args.modes = "cpp"
    with tempfile.TemporaryDirectory() as folder:
        for case in args.cases:
            kind, n = case.split(":")
            file = Path(folder) / f"{kind}-{int(n)}.csv"
            write(file, rows(kind, int(n)))
            for _ in range(args.repeat):
                for mode in args.modes.split(","):
                    for threads in args.threads.split(","):
                        for batch in args.batches.split(","):
                            measure(file, mode, int(threads), int(batch), args.only_native)
            file.unlink()
