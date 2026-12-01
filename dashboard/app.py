"""
EchoBin admin dashboard.

Run from the repo root (the folder that holds detections.csv and bin_levels.csv):

    set ECHOBIN_ADMIN_PASSWORD=choose-a-password          (Windows)
    export ECHOBIN_ADMIN_PASSWORD=choose-a-password       (Mac / Linux)
    streamlit run dashboard/app.py

Optional: ECHOBIN_DATA_DIR=<folder> to read the CSVs and keep echobin.db elsewhere.
"""
import hmac
import os
import time
from datetime import datetime
from pathlib import Path

import pandas as pd
import streamlit as st
from streamlit_echarts import st_echarts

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

DASHBOARD_TITLE = "EchoBin Admin Dashboard"
st.set_page_config(page_title=DASHBOARD_TITLE, page_icon="♻️", layout="wide")


def toggle_appearance():
    current = st.session_state.get("appearance", "Light")
    st.session_state["appearance"] = "Light" if current == "Dark" else "Dark"


appearance = st.session_state.get("appearance", "Light")
dark_mode = appearance == "Dark"
toggle_label = "Switch to light mode" if dark_mode else "Switch to dark mode"
toggle_icons = "☀\u2003\u2002**☾**" if dark_mode else "**☀**\u2003\u2002☾"
toggle_track = "#343e63" if dark_mode else "#dbe1e9"
toggle_inactive = "#b6c0db" if dark_mode else "#596477"
toggle_active = "#4358b8" if dark_mode else "#9e5100"
toggle_offset = "52px" if dark_mode else "0"
with st.container(key="theme_toolbar"):
    st.button(toggle_icons, key="appearance_toggle", help=toggle_label, on_click=toggle_appearance)

if dark_mode:
    page, surface, text, muted, border = "#101524", "#1a2238", "#f1f3f8", "#b4bdce", "#36415d"
else:
    page, surface, text, muted, border = "#f3f5fb", "#ffffff", "#1d2330", "#505b70", "#dce1ea"

metric_wash = "24%" if dark_mode else "12%"

st.markdown(
    f"""
    <style>
    .stApp {{
        color-scheme: {appearance.lower()};
        --text-color: {text};
        --background-color: {page};
        --secondary-background-color: {surface};
        background-color: {page};
        color: {text};
    }}
    [data-testid="stHeader"] {{ background-color: {page}; color: {text}; }}
    [data-testid="stSidebar"], [data-baseweb="popover"],
    [data-baseweb="popover"] [role="listbox"],
    [data-baseweb="select"] > div, [data-baseweb="input"],
    [data-baseweb="base-input"], .stApp pre {{
        background-color: {surface};
        color: {text};
        border-color: {border};
    }}
    .stApp :is(h1, h2, h3, h4, label, input, [role="tab"], [role="option"],
                [data-testid="stMetricValue"], [data-testid="stMetricLabel"]) {{ color: {text}; }}
    .stApp [data-testid="stCaptionContainer"] {{ color: {muted}; }}
    .stApp [data-testid="stAlert"] {{ color: #1d2330; }}
    .stApp :is(.stButton, .stDownloadButton, .stFormSubmitButton) button {{
        color: {text};
        background-color: {surface};
        border-color: {border};
    }}
    .stApp .st-key-theme_toolbar [data-testid="stButton"] {{
        display: grid;
        width: 100%;
        justify-items: end;
        text-align: end;
    }}
    .stApp .st-key-theme_toolbar [data-testid="stButton"] > * {{
        width: max-content;
        margin-inline-start: auto;
    }}
    .stApp h1.echo-dashboard-title {{
        text-align: center;
        font-size: clamp(2.35rem, 1.9rem + 1.75vw, 3.5rem);
        line-height: 1.12;
        margin: -0.75rem 0 0;
        padding-top: 0;
    }}
    .stApp .st-key-dashboard_period [data-baseweb="select"] > div,
    [data-baseweb="popover"] [role="listbox"] {{
        color: #111;
        background-color: #f5f6f8;
        color-scheme: light;
    }}
    .stApp .st-key-dashboard_period [data-baseweb="select"] :is(input, span, div),
    [data-baseweb="popover"] [role="listbox"] [role="option"] {{
        color: #111 !important;
        -webkit-text-fill-color: #111 !important;
        caret-color: #111;
    }}
    .stApp .st-key-dashboard_period [data-baseweb="select"] svg {{
        fill: #111;
    }}
    .stApp [data-testid="stTabs"] [role="tablist"] {{
        justify-content: safe center;
        gap: clamp(0.5rem, 2vw, 1.75rem);
    }}
    .stApp [data-testid="stTabs"] [role="tab"] :is(p, span) {{
        font-size: clamp(0.95rem, 0.83rem + 0.4vw, 1.125rem);
    }}
    .stApp .st-key-appearance_toggle button {{
        position: relative;
        isolation: isolate;
        display: grid;
        place-items: center;
        width: 104px;
        height: 48px;
        padding: 0;
        border: 1px solid {border};
        border-radius: 999px;
        background: {toggle_track};
        color: {toggle_inactive};
        box-shadow: inset 0 2px 6px rgb(10 20 40 / 25%);
    }}
    .stApp .st-key-appearance_toggle button::before {{
        content: "";
        position: absolute;
        z-index: -1;
        top: 2px;
        left: 3px;
        width: 42px;
        height: 42px;
        border-radius: 50%;
        background: linear-gradient(#fff, #e9edf5);
        box-shadow: 0 2px 5px rgb(10 20 40 / 28%);
        transform: translateX({toggle_offset});
        transition: transform 160ms ease-out;
    }}
    .stApp .st-key-appearance_toggle button p {{
        margin: 0;
        font: 21px/1 "Segoe UI Symbol", system-ui, sans-serif;
        color: {toggle_inactive};
        white-space: nowrap;
    }}
    .stApp .st-key-appearance_toggle button strong {{
        color: {toggle_active};
        font-weight: 600;
    }}
    .stApp .st-key-appearance_toggle button:focus-visible {{
        outline: 2px solid #3686e8;
        outline-offset: 2px;
    }}
    @media (prefers-reduced-motion: reduce) {{
        .stApp .st-key-appearance_toggle button::before {{ transition: none; }}
    }}
    .stApp [data-testid="stMetric"] {{
        --metric-accent: #a77be5;
        padding: clamp(0.75rem, 1.5vw, 1.25rem);
        min-height: 108px;
        border: 1px solid {border};
        border-top: 3px solid var(--metric-accent);
        border-radius: 16px;
        background: {surface};
        background: linear-gradient(135deg,
            color-mix(in srgb, var(--metric-accent) {metric_wash}, {surface}), {surface});
    }}
    .stApp [data-testid="stHorizontalBlock"] > :nth-child(2) [data-testid="stMetric"] {{
        --metric-accent: #31b9d1;
    }}
    .stApp [data-testid="stHorizontalBlock"] > :nth-child(3) [data-testid="stMetric"] {{
        --metric-accent: #eb8553;
    }}
    .stApp [data-testid="stHorizontalBlock"] > :nth-child(4) [data-testid="stMetric"] {{
        --metric-accent: #34af94;
    }}
    .stApp [class*="st-key-overview_chart_"] {{
        background-color: {surface};
        border: 1px solid {border};
        border-radius: 18px;
        padding: clamp(0.75rem, 2vw, 1.5rem);
    }}
    .stApp [class*="st-key-overview_chart_"] h3 {{
        font-size: clamp(1.125rem, 1rem + 0.7vw, 1.4rem);
    }}
    </style>
    """,
    unsafe_allow_html=True,
)


def echo_chart(data, *, key, kind="bar", colors=None, percent=False,
               stacked=False, color_by_category=False):
    """Render a dashboard series or table as an interactive ECharts chart."""
    frame = data.to_frame() if isinstance(data, pd.Series) else data
    palette = colors or ["#3686e8", "#eb8553", "#22a386", "#a77be5", "#ca558c", "#b29435",
                         "#33a5bd", "#db646b", "#6d9740", "#737fd8"]
    font = "Times New Roman, Times, serif"
    show_legend = len(frame.columns) > 1

    if isinstance(frame.index, pd.DatetimeIndex):
        single_day = frame.index.normalize().nunique() == 1
        date_format = "%H:%M" if single_day else "%b %d, %Y %H:%M"
        labels = frame.index.strftime(date_format).tolist()
    else:
        labels = frame.index.map(str).tolist()

    series = []
    for name, values in frame.items():
        trace = {
            "name": str(name),
            "type": kind,
            "data": [None if pd.isna(value) else float(value) for value in values],
        }
        if kind == "bar":
            trace["barMaxWidth"] = 36
            if stacked:
                trace["stack"] = "drops"
            else:
                if color_by_category:
                    trace["colorBy"] = "data"
                trace["itemStyle"] = {"borderRadius": [5, 5, 0, 0]}
        else:
            trace["showSymbol"] = len(frame) == 1 or int(values.count()) == 1
            trace["lineStyle"] = {"width": 3}
        series.append(trace)

    options = {
        "color": palette,
        "backgroundColor": "transparent",
        "textStyle": {"fontFamily": font, "color": text},
        "tooltip": {
            "trigger": "axis",
            "backgroundColor": surface,
            "borderColor": border,
            "textStyle": {"fontFamily": font, "color": text},
        },
        "legend": {"show": show_legend, "type": "scroll", "top": 0, "textStyle": {"color": text}},
        "grid": {
            "top": 42 if show_legend else 16,
            "left": 12,
            "right": 16,
            "bottom": 14,
            "containLabel": True,
        },
        "xAxis": {
            "type": "category",
            "data": labels,
            "boundaryGap": kind == "bar",
            "axisLabel": {"hideOverlap": True, "color": muted},
            "axisTick": {"show": False},
            "axisLine": {"lineStyle": {"color": border}},
        },
        "yAxis": {
            "type": "value",
            "min": 0,
            "axisLabel": {
                "color": muted,
                "formatter": "{value}%" if percent else "{value}",
            },
            "splitLine": {"lineStyle": {"color": border}},
        },
        "series": series,
    }

    if percent:
        options["yAxis"]["max"] = 100
    elif kind == "bar":
        options["yAxis"]["minInterval"] = 1

    chart_theme = "dark" if dark_mode else ""
    st_echarts(options=options, height="280px", theme=chart_theme, key=f"{key}-{appearance}")


# -------------------------------------------------------------------- login
def require_login():
    password = os.environ.get("ECHOBIN_ADMIN_PASSWORD")
    if not password:
        st.markdown(f'<h1 class="echo-dashboard-title">{DASHBOARD_TITLE}</h1>', unsafe_allow_html=True)
        st.error("No admin password is set, so the dashboard is locked.")
        st.code("set ECHOBIN_ADMIN_PASSWORD=choose-a-password      (Windows)\n"
                "export ECHOBIN_ADMIN_PASSWORD=choose-a-password   (Mac / Linux)")
        st.caption("Set it in the same terminal, then run the dashboard again.")
        st.stop()
    if st.session_state.get("signed_in"):
        return
    st.markdown(f'<h1 class="echo-dashboard-title">{DASHBOARD_TITLE}</h1>', unsafe_allow_html=True)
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


def bin_status(info):
    """(label, percent or None) for one bin's latest reading."""
    if info is None:
        return "No data yet (sensor offline or not calibrated)", None
    age = seconds_ago(info["ts"])
    if age > STALE_SECONDS:
        return f"Sensor silent, last reading {human_age(age)}", info["percent"]
    p = info["percent"]
    if p >= FULL_PERCENT:
        return "🔴 Full: empty it", p
    if p >= WARN_PERCENT:
        return "🟡 Filling up", p
    return "🟢 OK", p


# --------------------------------------------------------------------- page
require_login()

conn = db.connect(DB_PATH)
new_det, new_lvl = db.sync(conn, DETECTIONS_CSV, LEVELS_CSV)

with st.sidebar:
    st.header("EchoBin Admin")
    period_name = st.selectbox("Period", list(PERIODS), index=1, key="dashboard_period")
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

st.markdown(f'<h1 class="echo-dashboard-title">{DASHBOARD_TITLE}</h1>', unsafe_allow_html=True)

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

tab_overview, tab_bins, tab_review = st.tabs(["Overview", "Bin fullness", "Review & report"])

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
        st.caption("Verified accuracy needs your input: open 'Review & report' and tell the "
                   "dashboard what a few items really were.")
    elif s["reviewed"]:
        st.caption(f"Based on {s['reviewed']} reviewed drops. The model's top guess was right "
                   f"{pct(s['guess_rate'])} of the time (before the reject rule).")

    left, right = st.columns(2)
    with left, st.container(key="overview_chart_drops"):
        st.subheader("Drops over time")
        tl = db.timeline(conn, start, bucket)
        if tl.empty:
            st.caption("No drops in this period.")
        else:
            echo_chart(tl, key="drops-over-time", stacked=True)
    with right, st.container(key="overview_chart_success"):
        st.subheader("Success rate over time")
        if tl.empty:
            st.caption("No drops in this period.")
        else:
            rate = (tl["Sorted"] / (tl["Sorted"] + tl["Rejected"]) * 100).rename("Success rate (%)")
            echo_chart(rate, key="success-rate", kind="line", percent=True)

    left, right = st.columns(2)
    with left, st.container(key="overview_chart_bins"):
        st.subheader("Where the items went")
        counts = db.counts_by_bin(conn, start)
        if counts.sum() == 0:
            st.caption("No drops in this period.")
        else:
            echo_chart(counts.rename("Items"), key="items-by-bin", color_by_category=True)
    with right, st.container(key="overview_chart_confidence"):
        st.subheader("Model confidence")
        hist = db.confidence_histogram(conn, start)
        if hist.sum() == 0:
            st.caption("No drops in this period.")
        else:
            echo_chart(hist.rename("Drops"), key="model-confidence", color_by_category=True)
            st.caption("Drops under the CONF_MIN threshold (default 40%) become rejects. "
                       "Lots of rejects just above that line suggest the threshold is too strict; "
                       "lots of wrong sorts at high confidence suggest the model needs more data.")

# -------------------------------------------------------------------- bins
with tab_bins:
    st.subheader("Current fullness")
    cols = st.columns(len(db.BIN_ORDER))
    for col, name in zip(cols, db.BIN_ORDER):
        info = levels_now.get(name)
        label, percent = bin_status(info)
        with col:
            st.markdown(f"**{name.title()}**")
            st.metric("Fullness", "—" if percent is None else f"{percent}%")
            st.progress(0 if percent is None else max(0, min(100, int(percent))))
            st.caption(label)
            if info:
                st.caption(f"{info['distance_mm']} mm to contents · "
                           f"updated {human_age(seconds_ago(info['ts']))}")
    st.caption("A bin only appears once its distance sensor has been calibrated "
               "(CAL EMPTY and CAL FULL commands). Left to right as built.")

    st.subheader("Fullness history")
    hist_levels = db.level_history(conn, start, bucket)
    if hist_levels.empty:
        st.caption("No level readings in this period.")
    else:
        echo_chart(hist_levels, key="fullness-history", kind="line", percent=True)
        st.caption("A drop back to near 0% means somebody emptied that bin.")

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
