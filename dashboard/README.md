# EchoBin admin dashboard

For the admin only (not for residents). Shows how well the sorter is doing and how full each bin is.

## What it shows

| Where | What |
|---|---|
| Overview | Total drops, **success rate**, **reject rate**, verified accuracy, drops over time, where items went, model confidence |
| Bin fullness | Current % per bin (glass, metal, plastic, paper, reject), history, full-bin alerts |
| Review & export | Tell the dashboard what recent items really were, then download everything as CSV |

### What the numbers mean

- **Success rate** = drops sorted into a material bin / all drops. It is *not* accuracy, because the system cannot know what an item really was.
- **Reject rate** = drops sent to the reject bin (model confidence below `CONF_MIN`, default 40%) / all drops.
- **Verified accuracy** = among drops the admin reviewed, the share that ended up in the correct bin. This is the honest accuracy number, but it only exists after someone reviews some drops.

## Run it

```bash
pip install -r dashboard/requirements.txt

# Windows:  set ECHOBIN_ADMIN_PASSWORD=choose-a-password
export ECHOBIN_ADMIN_PASSWORD=choose-a-password

streamlit run dashboard/app.py
```

Run it from the folder where `echobin_host.py live` writes `detections.csv` and `bin_levels.csv`. The dashboard copies new rows into `echobin.db` (SQLite) every time the page refreshes, so nothing needs to change in the host script. Turn on **Live mode** in the sidebar to refresh automatically.

The dashboard refuses to start without `ECHOBIN_ADMIN_PASSWORD`. This is basic protection for a demo on your own laptop or LAN, not for the open internet.

## Try it before the hardware works

```bash
python dashboard/make_demo_data.py --out demo_data --days 3
# Windows:  set ECHOBIN_DATA_DIR=demo_data
export ECHOBIN_DATA_DIR=demo_data
streamlit run dashboard/app.py
```

The demo data is fake. Keep it in its own folder.

## Database

`echobin.db` has three tables: `detections` (one row per drop, with an optional `true_label` from the review), `bin_levels` (at most one reading per bin per minute, plus every FULL alert) and `import_state` (remembers how much of each CSV was imported). Deleting the CSVs does not delete history. Deleting `echobin.db` does, so back it up before the demo.

## Notes

- Bin percentages only appear after each distance sensor is calibrated (`CAL EMPTY <bin>` and `CAL FULL <bin>`).
- Times are the laptop's local time, as written by `echobin_host.py`.
- Add `echobin.db`, `detections.csv`, `bin_levels.csv` and `demo_data/` to `.gitignore`.
