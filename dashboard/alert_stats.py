"""Reads telegram_alerts.csv (written by echobin_telegram.py) for the Alerts page."""
from pathlib import Path

import pandas as pd

COLUMNS = ["time", "kind", "bin", "percent", "delivered", "by"]


def load(path):
    """The alert log as a DataFrame, oldest first. Empty if the file does not exist yet.
    Also reads the first version of the log, which had no 'by' column."""
    path = Path(path)
    if not path.exists():
        return pd.DataFrame(columns=COLUMNS)
    try:
        df = pd.read_csv(path, dtype=str, keep_default_na=False)
    except (pd.errors.EmptyDataError, pd.errors.ParserError):
        return pd.DataFrame(columns=COLUMNS)
    for col in COLUMNS:
        if col not in df.columns:
            df[col] = ""
    df = df[COLUMNS].copy()
    df["time"] = pd.to_datetime(df["time"], errors="coerce")
    df = df.dropna(subset=["time"])
    df["percent"] = pd.to_numeric(df["percent"], errors="coerce")
    df["delivered"] = df["delivered"].astype(str).eq("1")
    return df.sort_values("time", kind="stable").reset_index(drop=True)


def summary(df):
    kinds = df["kind"].value_counts() if len(df) else {}
    return {
        "full": int(kinds.get("FULL", 0)),
        "reminders": int(kinds.get("REMINDER", 0)),
        "responses": int(kinds.get("ACK", 0)),
        "emptied": int(kinds.get("EMPTIED", 0)),
        "failed": int((~df["delivered"]).sum()) if len(df) else 0,
    }


def episodes(df):
    """One row per time a bin became full: when, who responded, when it was emptied.
    minutes_to_respond / minutes_to_empty are NaN while still waiting."""
    rows = []
    for name, g in df.groupby("bin", sort=False):
        current = None
        for _, r in g.iterrows():
            if r["kind"] == "FULL":
                if current:
                    rows.append(current)
                current = {"bin": name, "full_at": r["time"], "responded_at": pd.NaT,
                           "emptied_at": pd.NaT, "worker": "", "reminders": 0}
            elif current is None:
                continue
            elif r["kind"] == "REMINDER":
                current["reminders"] += 1
            elif r["kind"] == "ACK" and pd.isna(current["responded_at"]):
                current["responded_at"], current["worker"] = r["time"], r["by"]
            elif r["kind"] == "EMPTIED":
                current["emptied_at"] = r["time"]
                if not current["worker"] and r["by"]:
                    current["worker"] = r["by"]
                rows.append(current)
                current = None
        if current:
            rows.append(current)
    cols = ["bin", "full_at", "responded_at", "emptied_at", "worker", "reminders"]
    out = pd.DataFrame(rows, columns=cols)
    for col in ("full_at", "responded_at", "emptied_at"):
        out[col] = pd.to_datetime(out[col])
    out["minutes_to_respond"] = (out["responded_at"] - out["full_at"]).dt.total_seconds() / 60
    out["minutes_to_empty"] = (out["emptied_at"] - out["full_at"]).dt.total_seconds() / 60
    return out.sort_values("full_at", ascending=False).reset_index(drop=True)
