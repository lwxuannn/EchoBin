"""
EchoBin admin database (SQLite).

The laptop script (echobin_host.py) writes two CSV files while it runs:
    detections.csv   time, predicted, confidence, sent_to_bin
    bin_levels.csv   time, type (LEVEL or FULL), bin, percent, distance_mm

This module copies new rows from those CSVs into one SQLite file (echobin.db).
The import is incremental and safe to repeat: calling sync() twice never
creates duplicates. The database is the long-term store; the CSVs can be
deleted or rotated without losing history.

Tables
    detections   one row per dropped item (plus an optional admin review label)
    bin_levels   fullness readings, stored at most once per bin per minute
                 (FULL alerts are always kept)
    import_state bookkeeping for the incremental import
"""
import csv
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path

import pandas as pd

MATERIALS = ["glass", "metal", "paper", "plastic"]
BIN_ORDER = ["glass", "metal", "plastic", "paper", "reject"]  # left to right, as built
TS_FORMAT = "%Y-%m-%d %H:%M:%S"                               # what echobin_host.py writes

SCHEMA = """
CREATE TABLE IF NOT EXISTS detections(
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    ts          TEXT NOT NULL,
    predicted   TEXT NOT NULL,      -- the model's top guess
    confidence  REAL NOT NULL,      -- 0..1
    sent_to_bin TEXT NOT NULL,      -- bin the item was sent to (reject if unsure)
    true_label  TEXT,               -- filled in by the admin review (NULL = not reviewed)
    reviewed_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_detections_ts ON detections(ts);

CREATE TABLE IF NOT EXISTS bin_levels(
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    ts          TEXT NOT NULL,
    kind        TEXT NOT NULL,      -- LEVEL or FULL
    bin         TEXT NOT NULL,
    percent     INTEGER NOT NULL,
    distance_mm INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_levels_bin_ts ON bin_levels(bin, ts);

CREATE TABLE IF NOT EXISTS import_state(
    source        TEXT PRIMARY KEY,
    rows_imported INTEGER NOT NULL,
    fingerprint   TEXT NOT NULL
);
"""


def connect(path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=10)
    conn.executescript(SCHEMA)
    return conn


# ------------------------------------------------------------------- import
def _valid_detection(row):
    if len(row) != 4:
        return None
    ts, predicted, conf, sent = (c.strip() for c in row)
    try:
        datetime.strptime(ts, TS_FORMAT)
        conf = float(conf)
    except ValueError:
        return None
    if not predicted or not sent:
        return None
    return (ts, predicted.lower(), conf, sent.lower())


def _valid_level(row):
    if len(row) != 5:
        return None
    ts, kind, bin_name, percent, mm = (c.strip() for c in row)
    try:
        datetime.strptime(ts, TS_FORMAT)
        percent, mm = int(percent), int(mm)
    except ValueError:
        return None
    if kind not in ("LEVEL", "FULL") or not bin_name:
        return None
    return (ts, kind, bin_name.lower(), percent, mm)


def _import(conn, source, csv_path, validate, insert_sql, keep=None):
    """Copy rows that were not imported yet. Returns how many rows were added."""
    csv_path = Path(csv_path)
    if not csv_path.exists():
        return 0
    with open(csv_path, newline="", encoding="utf-8", errors="replace") as f:
        data = list(csv.reader(f))[1:]            # first line is the header
    if not data:
        return 0

    # If the file was replaced or truncated, its first row changes: start over.
    fingerprint = ",".join(data[0])
    state = conn.execute(
        "SELECT rows_imported, fingerprint FROM import_state WHERE source = ?", (source,)
    ).fetchone()
    start = 0
    if state and state[1] == fingerprint and state[0] <= len(data):
        start = state[0]

    batch, done = [], start
    for i in range(start, len(data)):
        record = validate(data[i])
        if record is None:
            if i == len(data) - 1:
                break                              # last line may still be mid-write
            done = i + 1                           # bad line in the middle: skip it
            continue
        batch.append(record)
        done = i + 1

    if keep is not None:
        batch = [r for r in batch if keep(r)]
    with conn:                                      # one transaction
        conn.executemany(insert_sql, batch)
        conn.execute(
            "INSERT INTO import_state(source, rows_imported, fingerprint) VALUES(?,?,?) "
            "ON CONFLICT(source) DO UPDATE SET rows_imported = excluded.rows_imported, "
            "fingerprint = excluded.fingerprint",
            (source, done, fingerprint),
        )
    return len(batch)


def sync(conn, detections_csv, levels_csv):
    """Import new rows from both CSV files. Returns (new_detections, new_levels)."""
    new_det = _import(
        conn, "detections", detections_csv, _valid_detection,
        "INSERT INTO detections(ts, predicted, confidence, sent_to_bin) VALUES(?,?,?,?)",
    )

    # The firmware reports every bin every 5 s. Keep one LEVEL reading per bin per
    # minute (and every FULL alert) so the database stays small.
    last_minute = dict(conn.execute(
        "SELECT bin, MAX(substr(ts, 1, 16)) FROM bin_levels WHERE kind = 'LEVEL' GROUP BY bin"
    ).fetchall())

    def keep_level(record):
        ts, kind, bin_name = record[0], record[1], record[2]
        if kind == "FULL":
            return True
        minute = ts[:16]
        if last_minute.get(bin_name) == minute:
            return False
        last_minute[bin_name] = minute
        return True

    new_lvl = _import(
        conn, "bin_levels", levels_csv, _valid_level,
        "INSERT INTO bin_levels(ts, kind, bin, percent, distance_mm) VALUES(?,?,?,?,?)",
        keep=keep_level,
    )
    return new_det, new_lvl


# ------------------------------------------------------------------ queries
def since(hours):
    """Start timestamp for 'the last N hours' (None = all time)."""
    if hours is None:
        return None
    return (datetime.now() - timedelta(hours=hours)).strftime(TS_FORMAT)


def _where(start, column="ts"):
    return (f"WHERE {column} >= ?", (start,)) if start else ("", ())


def detections(conn, start=None):
    where, params = _where(start)
    df = pd.read_sql_query(
        "SELECT id, ts, predicted, confidence, sent_to_bin, true_label "
        f"FROM detections {where} ORDER BY ts, id", conn, params=params)
    df["ts"] = pd.to_datetime(df["ts"], format=TS_FORMAT)
    return df


def levels(conn, start=None):
    where, params = _where(start)
    df = pd.read_sql_query(
        f"SELECT id, ts, kind, bin, percent, distance_mm FROM bin_levels {where} ORDER BY ts, id",
        conn, params=params)
    df["ts"] = pd.to_datetime(df["ts"], format=TS_FORMAT)
    return df


def summary(conn, start=None):
    """Headline numbers. Rates are None when there is nothing to divide by."""
    where, params = _where(start)
    total, sorted_n, rejected, avg_conf = conn.execute(
        "SELECT COUNT(*), COALESCE(SUM(sent_to_bin != 'reject'), 0), "
        f"COALESCE(SUM(sent_to_bin = 'reject'), 0), AVG(confidence) FROM detections {where}",
        params).fetchone()
    reviewed, bin_correct, guess_correct = conn.execute(
        "SELECT COUNT(true_label), COALESCE(SUM(true_label = sent_to_bin), 0), "
        f"COALESCE(SUM(true_label = predicted), 0) FROM detections {where}",
        params).fetchone()

    def rate(n, d):
        return n / d if d else None

    return {
        "total": total, "sorted": sorted_n, "rejected": rejected, "avg_confidence": avg_conf,
        "success_rate": rate(sorted_n, total),
        "reject_rate": rate(rejected, total),
        "reviewed": reviewed,
        "verified_rate": rate(bin_correct, reviewed),     # item went to the right bin
        "guess_rate": rate(guess_correct, reviewed),      # model's top guess was right
    }


def timeline(conn, start=None, bucket="60min"):
    """Sorted vs rejected drops per time bucket (index = bucket start)."""
    df = detections(conn, start)
    if df.empty:
        return pd.DataFrame(columns=["Sorted", "Rejected"])
    df["bucket"] = df["ts"].dt.floor(bucket)
    df["Rejected"] = (df["sent_to_bin"] == "reject").astype(int)
    df["Sorted"] = 1 - df["Rejected"]
    return df.groupby("bucket")[["Sorted", "Rejected"]].sum()


def counts_by_bin(conn, start=None):
    where, params = _where(start)
    rows = conn.execute(
        f"SELECT sent_to_bin, COUNT(*) FROM detections {where} GROUP BY sent_to_bin", params
    ).fetchall()
    counts = pd.Series(dict(rows), dtype="int64")
    order = BIN_ORDER + [b for b in counts.index if b not in BIN_ORDER]
    return counts.reindex(order, fill_value=0)


def confidence_histogram(conn, start=None):
    df = detections(conn, start)
    labels = [f"{i * 10:02d}-{i * 10 + 10}%" for i in range(10)]   # zero-padded so they sort
    if df.empty:
        return pd.Series(0, index=labels)
    cut = pd.cut(df["confidence"].clip(0, 1), bins=[i / 10 for i in range(11)],
                 include_lowest=True, labels=labels)
    return cut.value_counts(sort=False).reindex(labels, fill_value=0)


def latest_levels(conn):
    """Most recent reading per bin: {bin: {"percent", "distance_mm", "ts"}}."""
    rows = conn.execute(
        "SELECT l.bin, l.percent, l.distance_mm, l.ts FROM bin_levels l "
        "JOIN (SELECT bin, MAX(id) AS mid FROM bin_levels GROUP BY bin) m ON l.id = m.mid"
    ).fetchall()
    return {b: {"percent": p, "distance_mm": mm, "ts": ts} for b, p, mm, ts in rows}


def level_history(conn, start=None, bucket="60min"):
    """Average fullness per bin per time bucket (columns = bins)."""
    df = levels(conn, start)
    if df.empty:
        return pd.DataFrame()
    df["bucket"] = df["ts"].dt.floor(bucket)
    wide = df.pivot_table(index="bucket", columns="bin", values="percent", aggfunc="mean")
    cols = [b for b in BIN_ORDER if b in wide.columns] + \
           [b for b in wide.columns if b not in BIN_ORDER]
    return wide[cols]


def full_alerts(conn, limit=20):
    return pd.read_sql_query(
        "SELECT ts, bin, percent FROM bin_levels WHERE kind = 'FULL' ORDER BY id DESC LIMIT ?",
        conn, params=(limit,))


# ------------------------------------------------------------------- review
def recent_ids(conn, limit=50):
    return [r[0] for r in conn.execute(
        "SELECT id FROM detections ORDER BY id DESC LIMIT ?", (limit,))]


def detections_by_ids(conn, ids):
    """Rows for the given ids, in the order given."""
    if not ids:
        return pd.DataFrame(columns=["id", "ts", "predicted", "confidence",
                                     "sent_to_bin", "true_label"])
    marks = ",".join("?" * len(ids))
    df = pd.read_sql_query(
        "SELECT id, ts, predicted, confidence, sent_to_bin, true_label "
        f"FROM detections WHERE id IN ({marks})", conn, params=list(ids))
    return df.set_index("id").loc[list(ids)].reset_index()


def save_reviews(conn, changes):
    """changes: list of (detection_id, true_label or None). Returns rows saved."""
    now = datetime.now().strftime(TS_FORMAT)
    rows = []
    for det_id, label in changes:
        if label is not None and label not in MATERIALS:
            raise ValueError(f"unknown material: {label!r}")
        rows.append((label, now if label else None, int(det_id)))
    with conn:
        conn.executemany(
            "UPDATE detections SET true_label = ?, reviewed_at = ? WHERE id = ?", rows)
    return len(rows)


def confusion(conn, start=None):
    """Reviewed items: true material (rows) vs the bin it was sent to (columns)."""
    where, params = _where(start)
    extra = "AND" if where else "WHERE"
    rows = conn.execute(
        f"SELECT true_label, sent_to_bin, COUNT(*) FROM detections {where} "
        f"{extra} true_label IS NOT NULL GROUP BY true_label, sent_to_bin", params).fetchall()
    table = pd.DataFrame(0, index=MATERIALS, columns=BIN_ORDER)
    for true_label, sent, n in rows:
        if sent not in table.columns:
            table[sent] = 0
        table.loc[true_label, sent] = n
    table.index.name = "True material"
    table.columns.name = "Sent to bin"
    return table
