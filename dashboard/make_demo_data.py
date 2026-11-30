"""
Make FAKE EchoBin data so the dashboard can be tried before the hardware works.

    python dashboard/make_demo_data.py --out demo_data --days 3
    ECHOBIN_DATA_DIR=demo_data ECHOBIN_ADMIN_PASSWORD=demo streamlit run dashboard/app.py

It writes detections.csv and bin_levels.csv in exactly the format that
echobin_host.py writes. Never mix this folder with your real data.
"""
import argparse
import csv
import random
from datetime import datetime, timedelta
from pathlib import Path

TS = "%Y-%m-%d %H:%M:%S"
BINS = ["glass", "metal", "plastic", "paper", "reject"]
EMPTY_MM, FULL_MM = 300, 40          # pretend sensor distances for an empty / full bin


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--out", default="demo_data")
    p.add_argument("--days", type=float, default=3)
    p.add_argument("--drops-per-day", type=int, default=70)
    p.add_argument("--seed", type=int, default=1)
    args = p.parse_args()

    rng = random.Random(args.seed)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    end = datetime.now().replace(microsecond=0)
    start = end - timedelta(days=args.days)

    # --- detections: more traffic in the evening, ~20% unsure -> reject
    materials = rng.choices(["plastic", "paper", "metal", "glass"],
                            weights=[35, 25, 22, 18], k=int(args.days * args.drops_per_day))
    times = []
    while len(times) < len(materials):
        t = start + timedelta(seconds=rng.uniform(0, args.days * 86400))
        if 7 <= t.hour <= 23 and rng.random() < (0.9 if t.hour >= 18 else 0.45):
            times.append(t)
    times.sort()
    detections = []
    for t, m in zip(times, materials):
        conf = min(0.99, 0.1 + 0.85 * rng.betavariate(3, 2.2))
        sent = m if conf >= 0.40 else "reject"
        detections.append((t.replace(microsecond=0), m, conf, sent))

    with open(out / "detections.csv", "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["time", "predicted", "confidence", "sent_to_bin"])
        for t, m, c, s in detections:
            w.writerow([t.strftime(TS), m, f"{c:.3f}", s])

    # --- bin levels: each item raises its bin; admin empties a bin sometimes
    level = {b: rng.uniform(5, 40) for b in BINS}
    alerted = {b: False for b in BINS}
    rows, i, t = [], 0, start
    while t <= end:
        nxt = t + timedelta(minutes=1)
        while i < len(detections) and detections[i][0] < nxt:
            level[detections[i][3]] = min(100.0, level[detections[i][3]] + rng.uniform(1.2, 2.4))
            i += 1
        for b in BINS:
            if level[b] >= 88 and rng.random() < 0.04:       # somebody emptied it
                level[b], alerted[b] = rng.uniform(1, 5), False
            pct = int(round(level[b]))
            mm = int(EMPTY_MM - pct / 100 * (EMPTY_MM - FULL_MM))
            stamp = t.strftime(TS)
            rows.append([stamp, "LEVEL", b, pct, mm])
            if pct >= 80 and not alerted[b]:
                alerted[b] = True
                rows.append([stamp, "FULL", b, pct, mm])
        t = nxt

    with open(out / "bin_levels.csv", "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["time", "type", "bin", "percent", "distance_mm"])
        w.writerows(rows)

    rej = sum(1 for d in detections if d[3] == "reject")
    print(f"Wrote {len(detections)} detections ({rej} rejected) and {len(rows)} level rows to {out}/")


if __name__ == "__main__":
    main()
