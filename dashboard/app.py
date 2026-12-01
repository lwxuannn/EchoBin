"""
EchoBin admin dashboard.

Run from the repo root (the folder that holds detections.csv and bin_levels.csv):

    set ECHOBIN_ADMIN_PASSWORD=choose-a-password          (Windows)
    export ECHOBIN_ADMIN_PASSWORD=choose-a-password       (Mac / Linux)
    streamlit run dashboard/app.py

Optional: ECHOBIN_DATA_DIR=<folder> to read the CSVs and keep echobin.db elsewhere.

Look: light, spacious and minimal. The colours and light mode come from
.streamlit/config.toml, which this script creates on first run if it is missing.
"""
import hmac
import html
import os
import time
from datetime import datetime
from pathlib import Path

import pandas as pd
import streamlit as st

import echobin_db as db

DATA_DIR = Path(os.environ.get("ECHOBIN_DATA_DIR", "."))
DETECTIONS_CSV = DATA_DIR / "detections.csv"
LEVELS_CSV = DATA_DIR / "bin_levels.csv"
DB_PATH = DATA_DIR / "echobin.db"

FULL_PERCENT = 80      # same as FULL_ALERT_PERCENT in the firmware
WARN_PERCENT = 60
STALE_SECONDS = 180    # readings are stored once a minute, so allow a few missed ones

# label -> (hours back or None for all time, chart bucket size)
PERIODS = {
    "Last hour": (1, "5min"),
    "Last 24 hours": (24, "60min"),
    "Last 7 days": (168, "360min"),
    "Last 30 days": (720, "1D"),
    "All time": (None, "1D"),
}

# ------------------------------------------------------------------- look
# Design tokens follow DESIGN.md (Apple style): one blue accent, parchment and white
# surfaces, a near-black hero tile, 18px hairline cards without shadows, pill buttons.
ACCENT = "#0066cc"          # Action Blue: the only interactive colour
INK = "#1d1d1f"
MUTED = "#7a7a7a"
HAIRLINE = "#e0e0e0"
SORTED_COLOR, REJECTED_COLOR = ACCENT, MUTED
# Chart series need to be told apart, so these are data colours, not brand colours.
BIN_COLORS = {"glass": ACCENT, "metal": MUTED, "plastic": "#e8a317",
              "paper": "#a0785a", "reject": INK}
# Bin status keeps red / amber / green on purpose: a full bin must stand out.
STATE_BAR = {"ok": "#30a46c", "warn": "#e8a317", "full": "#d64545",
             "stale": "#aeaeb2", "none": "#d1d1d6"}
STATE_TEXT = {"ok": "#1d7a50", "warn": "#a86a00", "full": "#c0392b",
              "stale": "#6e6e73", "none": "#6e6e73"}

THEME_VERSION = 2
THEME_TOML = """# echobin-theme v2 (created by dashboard/app.py; delete this line to keep your own edits)
[theme]
base = "light"
primaryColor = "#0066cc"
backgroundColor = "#f5f5f7"
secondaryBackgroundColor = "#ffffff"
textColor = "#1d1d1f"
font = "sans serif"

[client]
toolbarMode = "minimal"

[browser]
gatherUsageStats = false
"""
# The first version of the theme file, written without a version line.
THEME_TOML_V1 = """[theme]
base = "light"
primaryColor = "#1f9d6b"
backgroundColor = "#f4f5f7"
secondaryBackgroundColor = "#ffffff"
textColor = "#1d1d1f"
font = "sans serif"

[client]
toolbarMode = "minimal"

[browser]
gatherUsageStats = false
"""

CSS = """
<style>
@import url('https://fonts.googleapis.com/css2?family=Inter:wght@300;400;600&display=swap');

html, body, .stApp, .stApp button, .stApp input, .stApp textarea, .stMarkdown,
[data-testid="stMetric"] {
  font-family: -apple-system, BlinkMacSystemFont, "SF Pro Text", "SF Pro Display", Inter,
               system-ui, "Segoe UI", sans-serif;
}
.block-container { max-width: 1320px; padding-top: 2rem; padding-bottom: 5rem; }
footer, #MainMenu { visibility: hidden; }

/* type scale */
[data-testid="stMarkdownContainer"] p { font-size: 17px; line-height: 1.47; letter-spacing: -0.374px; }
[data-testid="stCaptionContainer"], [data-testid="stCaptionContainer"] p {
  font-size: 14px !important; line-height: 1.43; letter-spacing: -0.224px; color: #7a7a7a; }
h2, h3 { font-size: 21px !important; font-weight: 600 !important; line-height: 1.19 !important;
         letter-spacing: 0.231px !important; }
button[data-baseweb="tab"] { font-size: 17px; font-weight: 400; letter-spacing: -0.374px; }

/* dark hero tile */
.hero { background: #272729; color: #ffffff; border-radius: 18px; padding: 44px 40px; margin-bottom: 24px; }
.hero-title { font-size: 56px; font-weight: 600; line-height: 1.07; letter-spacing: -0.28px; }
.hero-sub { font-size: 24px; font-weight: 300; line-height: 1.5; color: #cccccc; margin-top: 6px; }
@media (max-width: 640px) {
  .hero { padding: 28px 24px; }
  .hero-title { font-size: 34px; }
  .hero-sub { font-size: 17px; }
}

/* utility cards: white, 18px radius, hairline, no shadow */
[data-testid="stMetric"], .bin-card {
  background: #ffffff; border: 1px solid #e0e0e0; border-radius: 18px; padding: 24px;
}
[data-testid="stVerticalBlockBorderWrapper"] {
  background: #ffffff; border-color: #e0e0e0 !important; border-radius: 18px;
}
[data-testid="stMetricLabel"], [data-testid="stMetricLabel"] p {
  font-size: 14px; color: #7a7a7a; letter-spacing: -0.224px; }
[data-testid="stMetricValue"] { font-size: 40px; font-weight: 600; line-height: 1.1; letter-spacing: -0.28px; }

/* buttons: blue pill for the main action, ghost pill for the rest */
.stButton > button, .stDownloadButton > button, [data-testid="stFormSubmitButton"] > button {
  border-radius: 9999px; padding: 11px 22px; font-size: 17px; font-weight: 400;
  letter-spacing: -0.374px; background: transparent; color: #0066cc; border: 1px solid #0066cc;
}
[data-testid="stFormSubmitButton"] > button { background: #0066cc; color: #ffffff; }
.stButton > button:active, .stDownloadButton > button:active,
[data-testid="stFormSubmitButton"] > button:active { transform: scale(0.95); }

/* bin cards */
.bin-name { display: flex; align-items: center; gap: 8px; font-size: 17px; font-weight: 600;
            letter-spacing: -0.374px; color: #1d1d1f; }
.bin-name .dot { width: 10px; height: 10px; border-radius: 50%; display: inline-block; }
.bin-pct { font-size: 40px; font-weight: 600; line-height: 1.1; letter-spacing: -0.28px;
           margin: 14px 0 16px 0; color: #1d1d1f; }
.bin-pct .unit { font-size: 21px; font-weight: 400; color: #7a7a7a; margin-left: 2px; }
.bar { height: 6px; border-radius: 9999px; background: #f0f0f0; overflow: hidden; }
.bar .fill { height: 100%; border-radius: 9999px; }
.bin-status { margin-top: 14px; font-size: 14px; font-weight: 600; letter-spacing: -0.224px; }
.bin-meta { margin-top: 4px; color: #7a7a7a; font-size: 12px; letter-spacing: -0.12px; }
</style>
"""


def install_theme():
    """Make sure .streamlit/config.toml (next to where Streamlit was started) holds the
    EchoBin theme. Creates it if missing and upgrades the file an older version of this
    script wrote. A config file you edited yourself is never touched.
    Returns "created", "updated" or None."""
    cfg = Path.cwd() / ".streamlit" / "config.toml"
    try:
        if cfg.exists():
            text = cfg.read_text(encoding="utf-8")
            first = text.splitlines()[0] if text.strip() else ""
            ours_old = text.strip() == THEME_TOML_V1.strip()
            if first.startswith("# echobin-theme v"):
                try:
                    ours_old = int(first.split(" v")[1].split()[0]) < THEME_VERSION
                except ValueError:
                    ours_old = False
            if not ours_old:
                return None
            cfg.write_text(THEME_TOML, encoding="utf-8")
            return "updated"
        cfg.parent.mkdir(exist_ok=True)
        cfg.write_text(THEME_TOML, encoding="utf-8")
        return "created"
    except OSError:
        return None


THEME_CHANGE = install_theme()              # before the first Streamlit call below

st.set_page_config(page_title="EchoBin Admin", page_icon="♻️", layout="wide")
st.markdown(CSS, unsafe_allow_html=True)


def hero(subtitle):
    st.markdown(f'<div class="hero"><div class="hero-title">EchoBin</div>'
                f'<div class="hero-sub">{html.escape(subtitle)}</div></div>',
                unsafe_allow_html=True)


# -------------------------------------------------------------------- login
def require_login():
    password = os.environ.get("ECHOBIN_ADMIN_PASSWORD")
    if not password:
        hero("Admin dashboard")
        st.error("No admin password is set, so the dashboard is locked.")
        st.code("set ECHOBIN_ADMIN_PASSWORD=choose-a-password      (Windows)\n"
                "export ECHOBIN_ADMIN_PASSWORD=choose-a-password   (Mac / Linux)")
        st.caption("Set it in the same terminal, then run the dashboard again.")
        st.stop()
    if st.session_state.get("signed_in"):
        return
    hero("Admin sign in")
    with st.form("login"):
        entered = st.text_input("Admin password", type="password")
        go = st.form_submit_button("Sign in")
    if go:
        if hmac.compare_digest(entered.encode(), password.encode()):
            st.session_state["signed_in"] = True
            st.rerun()
        time.sleep(1)                       # slow down password guessing
        st.error("Wrong password.")
    st.stop()


# ------------------------------------------------------------------ helpers
def pct(x):
    return "—" if x is None else f"{x * 100:.1f}%"


def clean(value):
    return None if pd.isna(value) or value == "" else value


def seconds_ago(ts):
    return (datetime.now() - datetime.strptime(ts, db.TS_FORMAT)).total_seconds()


def human_age(seconds):
    seconds = max(0, int(seconds))
    if seconds < 90:
        return f"{seconds}s ago"
    if seconds < 5400:
        return f"{seconds // 60} min ago"
    if seconds < 172800:
        return f"{seconds // 3600} h ago"
    return f"{seconds // 86400} days ago"


def bin_state(info):
    """(state, label, percent). state: none, stale, full, warn or ok."""
    if info is None:
        return "none", "No data yet. Sensor offline or not calibrated.", None
    age = seconds_ago(info["ts"])
    p = info["percent"]
    if age > STALE_SECONDS:
        return "stale", f"Sensor silent, last reading {human_age(age)}", p
    if p >= FULL_PERCENT:
        return "full", "Full: empty it", p
    if p >= WARN_PERCENT:
        return "warn", "Filling up", p
    return "ok", "OK", p


def bin_card(name, info):
    """One bin as a small card (HTML on a single line so Markdown leaves it alone)."""
    state, label, percent = bin_state(info)
    width = 0 if percent is None else max(0, min(100, int(percent)))
    number = "–" if percent is None else f"{int(percent)}"
    unit = "" if percent is None else '<span class="unit">%</span>'
    meta = "" if info is None else (
        f"{info['distance_mm']} mm to contents · updated {human_age(seconds_ago(info['ts']))}")
    dot = BIN_COLORS.get(name, "#8e8e93")
    return (
        '<div class="bin-card">'
        f'<div class="bin-name"><span class="dot" style="background:{dot}"></span>'
        f'{html.escape(name.title())}</div>'
        f'<div class="bin-pct">{number}{unit}</div>'
        f'<div class="bar"><div class="fill" style="width:{width}%;background:{STATE_BAR[state]}"></div></div>'
        f'<div class="bin-status" style="color:{STATE_TEXT[state]}">{html.escape(label)}</div>'
        f'<div class="bin-meta">{html.escape(meta)}</div>'
        '</div>'
    )


# --------------------------------------------------------------------- page
require_login()

conn = db.connect(DB_PATH)
new_det, new_lvl = db.sync(conn, DETECTIONS_CSV, LEVELS_CSV)

with st.sidebar:
    st.header("EchoBin")
    period_name = st.selectbox("Period", list(PERIODS), index=1)
    hours, bucket = PERIODS[period_name]
    start = db.since(hours)
    live = st.checkbox("Live mode (auto-refresh)", value=False)
    every = st.slider("Refresh every (seconds)", 5, 60, 10)
    st.divider()
    st.caption(f"Data folder: {DATA_DIR.resolve()}")
    st.caption(f"Database: {DB_PATH.name}")
    st.caption(f"Imported this refresh: {new_det} drops, {new_lvl} level readings")
    if st.button("Sign out"):
        st.session_state["signed_in"] = False
        st.rerun()

hero("Admin dashboard · Listen to your waste.")

if THEME_CHANGE:
    st.info(f"The EchoBin theme file was {THEME_CHANGE}. If the page does not look right, stop "
            "the dashboard (Ctrl+C in the terminal) and start it again.")

levels_now = db.latest_levels(conn)
for name in db.BIN_ORDER:
    info = levels_now.get(name)
    if info and info["percent"] >= FULL_PERCENT and seconds_ago(info["ts"]) <= STALE_SECONDS:
        st.error(f"{name.title()} bin is {info['percent']}% full. Please empty it.")

total_ever = conn.execute("SELECT COUNT(*) FROM detections").fetchone()[0]
if total_ever == 0 and not levels_now:
    st.info("No data yet. Start echobin_host.py in live mode (it writes detections.csv and "
            "bin_levels.csv), or try the fake data: "
            "`python dashboard/make_demo_data.py --out demo_data`, then run the dashboard "
            "with `ECHOBIN_DATA_DIR=demo_data`.")

tab_overview, tab_bins, tab_review = st.tabs(["Overview", "Bin fullness", "Review & export"])

# ---------------------------------------------------------------- overview
with tab_overview:
    s = db.summary(conn, start)
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Total drops", s["total"])
    c2.metric("Success rate", pct(s["success_rate"]),
              help="Share of drops sorted into a material bin (glass, metal, paper or plastic) "
                   "instead of reject. This is NOT accuracy: the system cannot know if the "
                   "sorted item was really that material. See Verified accuracy.")
    c3.metric("Reject rate", pct(s["reject_rate"]),
              help="Share of drops the model was not sure about (confidence below the host's "
                   "CONF_MIN, default 40%). They go to the reject bin for manual checking.")
    c4.metric("Verified accuracy", pct(s["verified_rate"]),
              help=f"Among the {s['reviewed']} drops you reviewed in this period, the share "
                   "that ended up in the correct bin. Review drops in the third tab.")
    if s["reviewed"] == 0 and s["total"] > 0:
        st.caption("Verified accuracy needs your input: open 'Review & export' and tell the "
                   "dashboard what a few items really were.")
    elif s["reviewed"]:
        st.caption(f"Based on {s['reviewed']} reviewed drops. The model's top guess was right "
                   f"{pct(s['guess_rate'])} of the time (before the reject rule).")

    tl = db.timeline(conn, start, bucket)
    left, right = st.columns(2)
    with left:
        with st.container(border=True):
            st.subheader("Drops over time")
            if tl.empty:
                st.caption("No drops in this period.")
            else:
                st.bar_chart(tl, color=[SORTED_COLOR, REJECTED_COLOR])   # Sorted, Rejected
    with right:
        with st.container(border=True):
            st.subheader("Success rate over time")
            if tl.empty:
                st.caption("No drops in this period.")
            else:
                rate = (tl["Sorted"] / (tl["Sorted"] + tl["Rejected"]) * 100).rename("Success rate (%)")
                st.line_chart(rate, color=ACCENT)

    left, right = st.columns(2)
    with left:
        with st.container(border=True):
            st.subheader("Where the items went")
            counts = db.counts_by_bin(conn, start)
            if counts.sum() == 0:
                st.caption("No drops in this period.")
            else:
                st.bar_chart(counts.rename("Items"), color=ACCENT)
    with right:
        with st.container(border=True):
            st.subheader("Model confidence")
            hist = db.confidence_histogram(conn, start)
            if hist.sum() == 0:
                st.caption("No drops in this period.")
            else:
                st.bar_chart(hist.rename("Drops"), color=ACCENT)
                st.caption("Drops under the CONF_MIN threshold (default 40%) become rejects. "
                           "Lots of rejects just above that line suggest the threshold is too "
                           "strict; lots of wrong sorts at high confidence suggest the model "
                           "needs more data.")

# -------------------------------------------------------------------- bins
with tab_bins:
    st.subheader("Current fullness")
    cols = st.columns(len(db.BIN_ORDER))
    for col, name in zip(cols, db.BIN_ORDER):
        col.markdown(bin_card(name, levels_now.get(name)), unsafe_allow_html=True)
    st.caption("A bin only appears once its distance sensor has been calibrated "
               "(CAL EMPTY and CAL FULL commands). Left to right as built.")

    with st.container(border=True):
        st.subheader("Fullness history")
        hist_levels = db.level_history(conn, start, bucket)
        if hist_levels.empty:
            st.caption("No level readings in this period.")
        else:
            st.line_chart(hist_levels,
                          color=[BIN_COLORS.get(c, "#8e8e93") for c in hist_levels.columns])
            st.caption("A drop back to near 0% means somebody emptied that bin.")

    with st.container(border=True):
        st.subheader("Full-bin alerts")
        alerts = db.full_alerts(conn, 20)
        if alerts.empty:
            st.caption("No bin has reached 80% yet.")
        else:
            alerts = alerts.rename(columns={"ts": "Time", "bin": "Bin", "percent": "Fullness (%)"})
            st.dataframe(alerts, hide_index=True)

# ------------------------------------------------------------------ review
with tab_review:
    st.subheader("Check recent drops")
    st.write("The system cannot see what an item really was. Open the reject bin and the "
             "material bins now and then, and tell the dashboard the true material of a few "
             "recent drops. That gives the Verified accuracy number and the table below.")

    if "review_ids" not in st.session_state:
        st.session_state["review_ids"] = db.recent_ids(conn, 50)
        st.session_state["review_ver"] = 0

    if st.button("Load the newest 50 drops"):
        st.session_state["review_ids"] = db.recent_ids(conn, 50)
        st.session_state["review_ver"] += 1
        st.rerun()

    shown = db.detections_by_ids(conn, st.session_state["review_ids"])
    if shown.empty:
        st.caption("No drops to review yet.")
    else:
        table = pd.DataFrame({
            "id": shown["id"],
            "Time": shown["ts"],
            "Model guess": shown["predicted"],
            "Confidence (%)": (shown["confidence"] * 100).round().astype(int),
            "Sent to bin": shown["sent_to_bin"],
            "True material": shown["true_label"].astype(object).where(shown["true_label"].notna(), None),
        })
        with st.form("review_form"):
            edited = st.data_editor(
                table,
                hide_index=True,
                disabled=["id", "Time", "Model guess", "Confidence (%)", "Sent to bin"],
                column_config={
                    "True material": st.column_config.SelectboxColumn(
                        "True material", options=db.MATERIALS, required=False),
                    "Confidence (%)": st.column_config.NumberColumn(format="%d%%"),
                },
                key=f"review_editor_{st.session_state['review_ver']}",
            )
            save = st.form_submit_button("Save reviews")
        if save:
            changes = []
            for (_, before), (_, after) in zip(table.iterrows(), edited.iterrows()):
                if clean(before["True material"]) != clean(after["True material"]):
                    changes.append((int(before["id"]), clean(after["True material"])))
            if changes:
                db.save_reviews(conn, changes)
                st.session_state["review_ver"] += 1
                st.rerun()
            else:
                st.info("Nothing changed.")

    st.subheader("Reviewed drops: true material vs bin")
    cm = db.confusion(conn, start)
    if cm.values.sum() == 0:
        st.caption("No reviewed drops in this period yet.")
    else:
        st.dataframe(cm)
        st.caption("Correct sorts are on the diagonal (glass→glass, metal→metal, ...). "
                   "Anything in the 'reject' column was held back for manual checking.")

    st.subheader("Export")
    e1, e2 = st.columns(2)
    e1.download_button("Download drops (CSV)", db.detections(conn).to_csv(index=False).encode(),
                       file_name="echobin_drops.csv", mime="text/csv")
    e2.download_button("Download bin levels (CSV)", db.levels(conn).to_csv(index=False).encode(),
                       file_name="echobin_levels.csv", mime="text/csv")

if live:
    time.sleep(every)
    st.rerun()
