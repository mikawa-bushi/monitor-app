# Monitor App 🚀

[![PyPI version](https://img.shields.io/pypi/v/monitor-app.svg)](https://pypi.org/project/monitor-app/)
[![Python versions](https://img.shields.io/pypi/pyversions/monitor-app.svg)](https://pypi.org/project/monitor-app/)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://github.com/mikawa-bushi/monitor-app/blob/main/LICENSE)

**Drop in a CSV, write one config file, and get a live-updating Web UI + REST API.**

Monitor App is a data monitoring tool for shop floors, labs and small teams. Point it at
a folder of CSV files and you get a dashboard in a minute. When you need more, describe
your tables, views, alerts and KPI cards in one `config.py` and Monitor App serves a
live dashboard, an Andon wallboard, operator entry forms and a REST API with Swagger
docs. It runs on a single PC or Raspberry Pi with SQLite, needs no frontend build and
works on offline factory networks.

日本語のドキュメントは [README_ja.md](https://github.com/mikawa-bushi/monitor-app/blob/main/README_ja.md) を参照してください。

> The command-line messages and the built-in UI labels are in Japanese. Titles, column
> labels and alert messages you write in `config.py` are shown as you write them. The
> REST API speaks JSON; its error responses carry a stable `code` and a Japanese `message`.

---

## 👀 See it first: a warehouse inventory demo

Open the inventory screen of a fictional distribution center, with nothing to prepare:

```sh
uvx monitor-app demo --open      # if installed: monitor-app demo --open
```

Open http://127.0.0.1:9990. What to look at:

- **Stock list**: location, lot, best-before date, days left, cases and pieces. Stock is
  the SQL sum of a ledger of stock movements.
- **It moves on its own**: every 4 seconds a receipt, shipment or move happens, and the
  movement history, KPI cards and charts update by themselves.
- **Alerts**: right after start, rows at the top of the page show lots within 2 days of
  their best-before date (重大, critical) and an item below safety stock (注意, warning).
  The link in a row opens its table. About 90 seconds later a delivery arrives and the
  safety-stock row clears.
- **Other screens**: `/kiosk` (wallboard; it stays on the view with the critical alert)
  and `/form/movements` (entry form). When the demo runs on your own PC, the dashboard's
  「レイアウトを編集」 (Edit layout) and `/settings` (edit settings in the browser) work too.

The data lives in a temporary database that is deleted on exit. At start the demo
prints where its `config.py` is.

To start your own project with the same configuration and fictional data:

```sh
monitor-app startproject my-warehouse --template warehouse
cd my-warehouse
monitor-app runserver --import-csv-if-empty
```

In a project, movements do not happen on their own. The project's `README.md` explains
how to replace the data with your own.

## ✨ What's new in 2.6

- **A simpler screen that shows more.** Tables and the dashboard use the full width of
  the window, and table cells no longer wrap. On a 1440x900 screen the demo's stock list
  shows 20 rows instead of 8. White cards sit on a light grey background, and colour marks
  only states, links and main actions. The entry, settings and upload pages keep a
  readable width.
- **A wallboard that fills the screen.** `/kiosk` now uses the full width of the screen,
  and its warning and critical banners are solid yellow and red.
- **Fewer dependencies.** Bootstrap's CSS (about 230 KB) is no longer bundled. The cell
  style classes such as `bg-danger`, `text-white` and `fw-bold` still work. monitor-app
  depends on plain `uvicorn` instead of `uvicorn[standard]`. Install `uvicorn[standard]`
  next to it to get uvloop and httptools back.
- **No Docker image.** Install with pipx or uv. `monitor-app deploy` without a target
  writes the start-up files for this OS (systemd on Linux, Task Scheduler on Windows).

Full list: [CHANGELOG.md](https://github.com/mikawa-bushi/monitor-app/blob/main/CHANGELOG.md).
Coming from 2.5? Read the **Upgrade notes** in the CHANGELOG: the screen's HTML, the
bundled CSS and the uvicorn extras changed.
Ran the Docker image? The Docker item in the **Upgrade notes** moves the same project
folder to a pipx or uv install.
Coming from 2.3? Read **Upgrading from 2.3.x** below.

## Features

| Feature | What it does | How |
|---|---|---|
| CSV dashboard without a config file | Types, keys, charts and KPI cards are inferred from the data | `monitor-app serve FOLDER` |
| One declarative config file | Tables, views (any SQL `SELECT`), cell styles, alerts, KPIs, forms; validated at startup, typos reported with the line number | `config.py` + `monitor-app check` |
| Live updates | Server-Sent Events push changes to the browser; polling fallback | default (`refresh_mode="sse"` or `"polling"`) |
| Dashboard | Home page with alerts, KPI cards that say whether the target is met, chart and table cards (1–4 columns) and grouped links to the other pages; drag the cards on the screen to change their order and width; light and dark theme | 「レイアウトを編集」 (Edit layout, `/?edit=1`) or `dashboard=DashboardConfig(...)` |
| Andon wallboard | Full-screen rotating views with a green/amber/red status light; a critical alert brings up its view and keeps it there | `/kiosk`, `kiosk=KioskConfig(...)` |
| Trend / SPC charts | Line and bar charts with upper limit, lower limit and target lines; click a name in the legend to hide or show its line (not on the wallboard) | `ViewDef(chart=ChartDef(...))` |
| Threshold alerts | Rows at the top of the pages (most severe first, each with a link to its table), browser notification, webhook (Slack, Teams), e-mail; notified once per change, retried on failure | `alerts=[AlertRule(...)]` |
| Operator entry forms | Touch-friendly forms generated from the table definition | `TableDef(form=FormDef(...))`, `/form/{table}` |
| Settings and CSV upload in the browser | Edit display options, views (SQL), cell styles, charts, KPIs, alerts and the wallboard in the browser; applied without a restart, and open pages reload themselves. Upload CSV files into tables | `/settings`, `/upload` |
| Data input | CSV import (UTF-8 or Excel cp932), folder watching (replace or append), bulk `POST` for PLC/MES/sensors, read-only `sources` (SQLite/JSONL/JSON) | `import-csv`, `MONITOR_INGEST_WATCH`, `/api/ingest/{table}` |
| REST API | CRUD per table, view data, CSV/Excel export, OpenAPI docs | `/api/...`, `/docs`, `/redoc` |
| AI agents (MCP) | Claude Code and other AI agents look up the current data, alerts and KPIs by themselves (read-only) | `/mcp` (see **Connect an AI agent**) |
| Python API | Build the app from your own code, load and validate `config.py` | `create_app`, `load_config` (see **Python API**) |
| Data safety | SQLite WAL, online backup and restore, retention, schema checks and `migrate`, audit log | `monitor-app backup`, `MONITOR_AUDIT_ENABLED` |
| Databases | SQLite (default, nothing to install), PostgreSQL, MySQL | `MONITOR_DATABASE_URL` |
| Deployment | systemd and Windows start-up files, sub-path behind a reverse proxy, health endpoint | `monitor-app deploy`, `/api/health` |
| Offline use | No Node.js and no build step. Chart.js is bundled and the styles are plain CSS, so the dashboard needs no internet. Only the API documentation pages `/docs` and `/redoc` load Swagger UI / ReDoc (pinned versions) from a CDN; `MONITOR_API_DOCS=false` turns them off. | — |

---

## 🚀 Installation

Monitor App needs **Python 3.11 or newer**. Pick one of these ways:

```sh
pipx install monitor-app         # with pipx
uv tool install monitor-app      # or with uv (it downloads Python for you if needed)
monitor-app --version
```

Both install the `monitor-app` command into its own environment, so it cannot conflict
with other Python software. Upgrade later with `pipx upgrade monitor-app` or
`uv tool upgrade monitor-app`.

**Try it without installing** ([uv](https://docs.astral.sh/uv/) keeps everything in a cache):

```sh
uvx monitor-app serve ./my-csv-folder
```

**pip in a virtual environment** also works:

```sh
python3 -m venv .venv
. .venv/bin/activate             # Windows: .venv\Scripts\activate
pip install monitor-app
```

`python -m monitor_app <command>` is the same as `monitor-app <command>` (handy when the
command is not on your `PATH`).

### Windows

The easiest way is uv. It needs no administrator rights and installs a suitable Python
itself. In PowerShell:

```powershell
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
# open a new PowerShell window, then:
uv tool install monitor-app
monitor-app --version
```

If you already use Python from python.org: `py -m pip install monitor-app`, then run
`py -m monitor_app runserver` (this works even when Python's `Scripts` folder is not
on your `PATH`).

### Debian 12+, Ubuntu 23.04+, Raspberry Pi OS

`pip install monitor-app` outside a virtual environment stops with
`error: externally-managed-environment` (PEP 668). Use pipx or uv instead:

```sh
sudo apt install pipx
pipx ensurepath                  # then open a new terminal
pipx install monitor-app
```

or install uv with `curl -LsSf https://astral.sh/uv/install.sh | sh` and run
`uv tool install monitor-app`.

**64-bit Raspberry Pi OS** works like any Linux PC.
**32-bit Raspberry Pi OS** on a Raspberry Pi 2 or newer (Zero 2 W included) gets every
dependency as a prebuilt package from PyPI, so `pipx install monitor-app` works there
too. On the ARMv6 boards (Pi 1, and the first Pi Zero and Zero W), PyPI has no prebuilt
pydantic-core or MarkupSafe. Raspberry Pi OS configures pip to also use
[piwheels](https://www.piwheels.org/), which builds both for ARMv6. piwheels can lag
behind the newest pydantic-core release, and building pydantic-core yourself needs a
Rust compiler. uv does not read pip's settings, so set
`UV_EXTRA_INDEX_URL=https://www.piwheels.org/simple` when you use uv.
The `[postgres]` extra is not available on 32-bit ARM. Install `[pg8000]` there and write
the database URL as `postgresql+pg8000://...`.

### Optional extras

| Extra | Adds | Needed for |
|---|---|---|
| `xlsx` | openpyxl | Excel export: `/api/views/{view}/export?format=xlsx` (the view page has a CSV button only, so open this URL) |
| `postgres` | psycopg (binary) | PostgreSQL: `postgresql+psycopg://` |
| `mysql` | PyMySQL | MySQL: `mysql+pymysql://` |
| `pg8000` | pg8000 | PostgreSQL on 32-bit ARM, where psycopg has no prebuilt package: `postgresql+pg8000://` (imports are more than ten times slower) |

SQLite, the default database, needs no extra.

```sh
pipx install "monitor-app[xlsx,postgres]"       # add --force if already installed
uv tool install "monitor-app[xlsx,postgres]"    # the same command changes the extras later
```

Reinstalling leaves only the extras you name, so name all that you use.

### Offline / air-gapped PCs

Download the packages on a PC with internet access and copy them over. Set the target
PC's Python version and platform (here Python 3.12 on 64-bit Linux). For PostgreSQL or
MySQL, write for example `monitor-app[xlsx,postgres]` in both places instead of
`monitor-app[xlsx]`:

```sh
# On the PC with internet access (needs uv and pip):
echo "monitor-app[xlsx]" > requirements.in
uv pip compile requirements.in -o requirements.txt --only-binary :all: \
    --python-version 3.12 --python-platform x86_64-manylinux_2_28
python3 -m pip download --no-deps --only-binary=:all: -d wheelhouse -r requirements.txt \
    --python-version 3.12 --platform manylinux_2_28_x86_64 \
    --platform manylinux_2_17_x86_64 --platform manylinux2014_x86_64
# Copy requirements.txt and the wheelhouse folder (about 12 MB) to the target PC, then there:
python3 -m venv ~/monitor-app
~/monitor-app/bin/pip install --no-index --find-links wheelhouse "monitor-app[xlsx]"
~/monitor-app/bin/monitor-app --version
```

Other targets: 64-bit Raspberry Pi uses `--python-platform aarch64-manylinux_2_28` and
the same three `--platform` values with `aarch64` instead of `x86_64`. 64-bit Windows uses
`--python-platform x86_64-pc-windows-msvc` and `--platform win_amd64`, and on the target
`py -m venv monitor-app` and `monitor-app\Scripts\pip install ...`. `--only-binary :all:`
makes uv choose only versions that have a prebuilt package for the target. If
`pip download` still reports "No matching distribution" for a package, add a line to
`requirements.in` that stays below that version (for example `sqlalchemy<2.1.6` when
`sqlalchemy==2.1.6` failed) and run both commands again.

---

## 🔧 Quick start A: a folder of CSV files, no configuration (1 minute)

```sh
uvx monitor-app serve ./my-csv-folder     # or a single file: serve ./data/temperature.csv
```

Open http://127.0.0.1:9990 and press Ctrl+C to stop. (If you installed Monitor App,
leave out `uvx`.) Every CSV file becomes a table, a view and a row-count KPI card, plus a
chart when the file has numeric columns other than the primary key and the numbering
columns described below.
Monitor App infers:

- **The encoding of each file**: UTF-8 (with or without BOM) or Excel's
  「CSV(コンマ区切り)」 format (cp932). Japanese headers such as `温度(℃)` work.
- **Column types from the data**: whole numbers, decimals, `TRUE/FALSE/yes/no` (bool),
  dates and date-times (`2026-10-21 08:00`, `2026/10/21 8:00`). Codes with leading zeros
  such as `0012` stay text.
- **The primary key**: `id` when it is a unique whole number; otherwise an `_row_id`
  column is added.
- **Charts**: a record in the order of its dates or times becomes a line chart, x = the
  first date/time column (else the primary key: the file's `id` or the added `_row_id`).
  A list of things, such as a stock list, becomes a bar chart, x = the name: it has
  2 to 30 rows, no running dates, and a text column (up to 30 characters) that is
  different in every row.
  y = up to four numeric columns, leaving out columns named like a number or a code
  (`番号`, `品番`, `商品コード`, `Lot No`, `user_id`). You can change all this on the
  settings page (「表とグラフ」).
  Views of big files show the newest 5,000 rows; the home page shows the first 6 charts.

The data goes into a temporary database that is deleted when you stop, and is read from the
CSV files again at the next start. What you change on the screen (layout, charts, alerts)
is kept: `serve` with the same CSV folder uses it again. The start message shows where it
is (`~/.local/state/monitor-app/serve/` on Linux and macOS,
`%LOCALAPPDATA%\monitor-app\serve\` on Windows); 「変えた設定をすべて消す」 on the settings
page deletes it. `--db data.db` keeps the data and these settings in that file, but the next `serve` with the same `--db` replaces every table with
the content of its CSV file unless you add `--append`, so rows added in the UI or through
the API are lost. Changed CSV files are imported again automatically; `--append` imports
only the rows appended to the files (logs, measurements), `--no-watch` imports once. It
listens on this PC only; with `--host 0.0.0.0` other PCs can connect, so also set
`MONITOR_API_KEY` (see **Settings** below).

**Keep what it inferred** and continue with a normal project:

```sh
monitor-app startproject myproject --from-csv ./my-csv-folder   # config.py + a copy of your CSVs
cd myproject
monitor-app runserver --import-csv-if-empty
```

(`serve ./my-csv-folder --write-config config.py` instead writes only `config.py`, without
copying the CSV files, and then serves as usual. To run that file later, set
`MONITOR_CSV_DIR` to the CSV folder in `.env` and start
`monitor-app runserver --config config.py --import-csv-if-empty`, as the command prints.)

## 🔧 Quick start B: a project

```sh
monitor-app startproject myproject        # config.py, sample CSV files, .env.example, README
cd myproject
monitor-app runserver --import-csv-if-empty
```

Open http://127.0.0.1:9990 (API docs at http://127.0.0.1:9990/docs). After editing
`config.py`, restart the server. CSV files are imported only into tables that are still
empty (the first start), so after changing the files in `csv/`, load them with
`monitor-app import-csv` (see below).

**Which import option?** The CSV files fill the tables, but the tables can also get rows
from the entry forms, the UI and the API. Choose what should happen to those rows:

| Command | Rows entered in the UI, forms or API | Use it when |
|---|---|---|
| `runserver --import-csv-if-empty` | **kept**: CSV files are imported only into tables that have no rows yet (the first start) | recommended for everyday use |
| `runserver --import-csv` | **replaced on every start**: each table becomes the content of its CSV file | the CSV files are the master data |
| `import-csv` | replaced once, now | you updated a CSV file on purpose |
| `import-csv --keep` | kept; CSV rows whose primary key already exists are skipped | you added rows to a CSV file |
| `import-csv --if-empty` | kept (same as `--import-csv-if-empty`) | scripts |

Two safety rules: an import runs in one transaction, so nothing changes when a file cannot
be read or a primary key repeats inside one file (a row whose value cannot be converted is
skipped with a warning that gives its line, and the other rows are imported); and a
replacing import leaves a table as it is when its CSV header lacks a column declared in
`config.py` (other than the primary key). The other tables are still imported, and
`import-csv` then exits with code 1. `--force` replaces anyway, and that column becomes
empty.
Note that `--keep` adds back rows you deleted in the UI if the CSV file still contains them.

## 🧰 CLI reference

| Command | What it does | Main options |
|---|---|---|
| `monitor-app demo` | Warehouse inventory demo, nothing to prepare (fictional data, deleted on exit) | `--host`, `--port`, `--open` |
| `monitor-app serve [PATH...]` | Dashboard straight from CSV files, no `config.py` | `--host`, `--port`, `--db FILE`, `--append`, `--no-watch`, `--write-config FILE`, `--open` |
| `monitor-app startproject NAME` | Create a project folder | `--template warehouse` (the demo's configuration and data), `--from-csv DIR`, `--deploy systemd,windows` (or `all`) |
| `monitor-app runserver` | Start the web server | `--import-csv-if-empty`, `--import-csv`, `--force`, `--host`, `--port`, `--reload`, `--config` |
| `monitor-app check` | Check `config.py`, SQL, settings and the database tables without starting | `--data` (also the CSV files), `--strict` (warnings fail, for CI), `--fix-schema`, `--config` |
| `monitor-app import-csv` | Import `csv/` into the database (replace) | `--keep`, `--if-empty`, `--force`, `--config` |
| `monitor-app sync-sources` | Import all `sources` once (for cron). If a source cannot be read, the others are still imported and the command exits with code 1 (a source whose file does not exist yet is not an error) | `--config` |
| `monitor-app migrate` | Add columns you added to `config.py` to existing tables (and repair PostgreSQL id sequences left behind by 2.3) | `--dry-run`, `--config` |
| `monitor-app backup` | Consistent SQLite backup, also while the server runs | `--dest DIR`, `--keep N`, `--config` |
| `monitor-app restore FILE` | Restore a backup (stop the server first) | `--yes` / `-y`, `--config` |
| `monitor-app deploy [TARGET...]` | Write start-up files: `systemd`, `windows`, `all` (default: the one for this OS); generates an API key into `.env` | `--project DIR`, `--port N`, `--config FILE`, `--force` |
| `monitor-app mcp [URL]` | Connect an AI agent (such as Claude Desktop) to a running Monitor App. Goes in the agent's settings (see "Connect an AI agent"). `URL` defaults to `http://127.0.0.1:9990` | (none) |

- `monitor-app --version` (`-V`), and `monitor-app --debug <command>` (or `MONITOR_DEBUG=1`)
  for a full traceback. Otherwise, errors the command knows (a wrong setting, an
  unreachable database, an unreadable CSV file and so on) are reported as a message and a
  hint in at most three lines on stderr (`serve` prints one line per CSV file it cannot
  use). Any other, unexpected error prints a traceback.
- `--config` takes the path to `config.py` or the project folder (`~` works too). Run from
  another folder, the command also reads that project's `.env`. Relative paths in the
  settings (`instances/`, `csv/`, `backups/`) still count from the folder you are in. If
  the database (or, when importing, the CSV folder) exists only in the project's folder,
  the command stops with a hint to `cd` there instead of creating an empty database.
  `check` alone does not stop: it prints the hint as a warning and checks `config.py`,
  the SQL and `.env`, but it does not compare the project's database tables, and `--data`
  does not read the project's CSV files. `deploy --config` is different: it takes a file
  path relative to the `--project` folder, or an absolute one (a folder or `~` is refused).
- `monitor-app <command> --help` lists every option. Exit codes: 0 success, 1 error, 2
  wrong usage, 143 when a one-off command such as `import-csv` was stopped by SIGTERM
  (`systemctl stop`, for example).

## 📝 Configuration (`config.py`)

`startproject` writes a commented `config.py`. A realistic one for a production line:

```python
from monitor_app import (
    AlertRule, CellStyle, ChartDef, DashboardConfig, FormDef, KioskConfig,
    KpiCard, MonitorConfig, Retention, TableDef, Threshold, ViewDef,
)

config = MonitorConfig(
    app_title="Line 1 Monitor",
    refresh_interval_ms=2000,
    tables={
        # One table per CSV file: csv/readings.csv -> table "readings".
        "readings": TableDef(
            # Declare every column type: "int" "float" "str" "bool" "date" "datetime"
            columns={"id": "int", "ts": "datetime", "line": "str",
                     "temp": "float", "ok": "bool"},
            primary_key="id",
            indexes=[["ts"]],                                # speeds up ORDER BY / WHERE ts
            retention=Retention(keep_days=90, column="ts"),  # delete rows older than 90 days
            form=FormDef(title="Enter readings",
                         labels={"temp": "Temperature (°C)"},
                         choices={"line": ["L1", "L2"]}),     # entry form at /form/readings
        ),
    },
    views={
        # Any SELECT works (JOIN, GROUP BY ...). Show the newest rows first.
        "temp_trend": ViewDef(
            title="Temperature (latest 500)",
            query="SELECT ts, line, temp FROM readings ORDER BY ts DESC LIMIT 500",
            chart=ChartDef(type="line", x="ts", y="temp", y_label="°C", ucl=80, lcl=20),
            styles={"temp": CellStyle(
                greater_than=Threshold(value=80, **{"class": "bg-danger text-white"}),
            )},
        ),
        "all_readings": ViewDef(
            title="All readings",
            query="SELECT * FROM readings ORDER BY ts DESC",
            max_rows=5000,  # never send more than 5000 rows to the browser
        ),
    },
    alerts=[
        AlertRule(view="temp_trend", column="temp", op=">", value=80,
                  level="critical", message="Temperature above 80 °C",
                  notify=["webhook"]),  # MONITOR_WEBHOOK_URL in .env
    ],
    kpis={
        "avg_temp": KpiCard(title="Average temperature", unit="°C", format="{:.1f}",
                            query="SELECT AVG(temp) FROM readings",
                            target=60, higher_is_better=False, link_view="temp_trend"),
    },
    kiosk=KioskConfig(views=["temp_trend", "all_readings"], rotate_seconds=15),
    dashboard=DashboardConfig(views=["temp_trend"], columns=2),
)
```

- **Column types**: always declare them as above. A plain list such as
  `columns=["id", "temp"]` still works, but then types are guessed from the names (the
  primary key and `*_id` are whole numbers, names containing `price` or `amount` are
  decimals, everything else is text). A `temp` column stored as text sorts and compares
  wrongly (`"9" > "10"`); `monitor-app check --data` warns about such columns.
- **`datetime`** columns accept ISO 8601 (`2026-10-21T08:00:00`, with `Z` or `+09:00`)
  and Excel's `2026/10/21 8:00`; times with a time zone are converted to the PC's local
  time. `date` columns accept `2026-10-21` and `2026/10/21`. SQLite stores datetimes as
  `2026-10-21 08:00:00` (with `.ffffff` only when there are fractions of a second), so raw
  SQL such as `ORDER BY ts` or `WHERE ts >= '2026-10-21 08:00:00'` works on the text.
  MySQL tables created by 2.4 keep fractions of a second (`DATETIME(6)`).
- **`float`** values `NaN`, `inf` and `Infinity` are stored as empty (NULL), so `AVG` and
  `MAX` stay correct on every database.
- **`max_rows`** caps what a view returns. Views that return more than 50,000 rows
  without it log a warning.
- **`Retention`**: `keep_days=` (needs a `date`/`datetime` column, or text in ISO format)
  and/or `keep_rows=` (keeps the newest N). It runs every 10 minutes, the first time 10
  minutes after the start (`MONITOR_RETENTION_INTERVAL_MINUTES`). On text columns, each
  row is compared in its own ISO form; empty and non-ISO values are never deleted.
- **Alerts** evaluate the full data of the view, in the background, even when nobody has
  the page open. Notification channels: `console`, `webhook`, `email`. You are notified
  once when an alert starts and once when it ends, and once more when you raise its level
  or add the webhook or e-mail channel while it is active. A rule cannot be checked while
  the SQL of its view fails or takes longer than 60 s, or when the view no longer has its
  column. The dashboard, the table pages, the wallboard and `/api/alerts` then show a
  `warning` that says so (no webhook, e-mail or browser notification), and an alert that
  was active stays.
- Columns you add to a table later are added to an existing database by
  `monitor-app migrate` (tables are created at the first start and not changed after that).

<details>
<summary>Every config.py key and its default</summary>

**`MonitorConfig`** (`config = MonitorConfig(...)`)

| Key | Default | Description |
|---|---|---|
| `app_title` | `"Monitor App"` | App name, shown in the browser tab and the top bar |
| `header_text` | `Monitor Dashboard` (with a chart emoji in front) | Heading at the top of the sidebar, on the wallboard and on the login page |
| `footer_text` | `"© 2026 Monitor App"` | Text at the bottom of the page |
| `favicon_path` | `"img/favicon.ico"` | Browser-tab icon, a path inside the app's bundled static files |
| `refresh_interval_ms` | `2000` | How often the pages check for new data, in ms. Alerts are evaluated at the same interval (at least 1 s) |
| `refresh_mode` | `"sse"` | `"sse"` (the server pushes changes) or `"polling"` (the page asks at every interval) |
| `tables` | `{}` | Table name → `TableDef` |
| `views` | `{}` | View name → `ViewDef` |
| `alerts` | `[]` | List of `AlertRule` |
| `alert_display` | `AlertDisplay()` | How active alerts look on the screens: `AlertDisplay` |
| `kpis` | `{}` | KPI name → `KpiCard` |
| `kiosk` | (unset) | `KioskConfig`. Without it `/kiosk` still works and rotates all views every 15 seconds in the dark theme |
| `sources` | `{}` | Source name → `SourceDef` |
| `dashboard` | `DashboardConfig()` | Cards on the home page: `DashboardConfig` |

**`TableDef`** (values of `tables`)

| Key | Default | Description |
|---|---|---|
| `columns` | (required) | Dict of column name → type (`"int"` `"float"` `"str"` `"bool"` `"date"` `"datetime"`). A plain list of names makes the types guessed from the names |
| `primary_key` | `"id"` | Primary-key column (must be in `columns`) |
| `foreign_keys` | `{}` | Column → referenced column (for example `{"user_id": "users.id"}`). Creates a foreign-key constraint and an index. Only PostgreSQL and MySQL enforce it: a row whose parent does not exist, or deleting a row that other rows reference, gets `409`. SQLite does not check it |
| `indexes` | `[]` | Lists of columns to index (for example `[["ts"], ["line", "ts"]]`) |
| `form` | (unset) | `FormDef`. Adds a link to the entry form on the home page and customises the form. `/form/{table}` works without it |
| `retention` | (unset) | `Retention`: delete old rows on a schedule |

**`Retention`** (`TableDef(retention=...)`; needs `keep_days`, `keep_rows` or both)

| Key | Default | Description |
|---|---|---|
| `keep_days` | (unset) | Delete rows older than this many days (a number above 0; needs `column`) |
| `keep_rows` | (unset) | Keep only this many newest rows (1 or more) |
| `column` | (unset) | Column that tells the age. For `keep_days` a `date`/`datetime` column or text in ISO format; for `keep_rows` the sort column, the primary key when unset |

**`FormDef`** (`TableDef(form=...)`)

| Key | Default | Description |
|---|---|---|
| `title` | `""` | Heading of the form and text of its home-page link. Empty: made from the table name, for example 「readings の入力」 |
| `fields` | (unset) | Columns to enter. Unset: every column except the primary key |
| `labels` | `{}` | Column → label |
| `choices` | `{}` | Column → list of choices |
| `submit_label` | `"登録"` | Text of the submit button |

**`ViewDef`** (values of `views`)

| Key | Default | Description |
|---|---|---|
| `query` | (required) | SQL that starts with `SELECT` or `WITH`. A trailing `;` is removed |
| `title` | `""` | Name shown on the pages. Empty: the view name |
| `description` | `""` | Text under the title on the view's page |
| `labels` | `{}` | Column → heading |
| `styles` | `{}` | Column → `CellStyle` |
| `chart` | (unset) | `ChartDef`. The view's page then shows the chart on top and folds the table |
| `group` | `""` | Heading that groups views in the sidebar and the home-page list. When other groups exist, views without one go under 「その他」 (other) |
| `max_rows` | (unset) | Most rows the view returns (1 or more) |

**`CellStyle`** (values of `ViewDef(styles=...)`; the three conditions are checked in the order `greater_than`, `less_than`, `equal_to`, and the first match wins)

| Key | Default | Description |
|---|---|---|
| `greater_than` | (unset) | `Threshold` for values above it |
| `less_than` | (unset) | `Threshold` for values below it |
| `equal_to` | (unset) | `Threshold` for equal values |
| `width` | (unset) | Cell width, as a CSS value (for example `"120px"`) |
| `font_size` | (unset) | Font size, as a CSS value (for example `"1.2rem"`) |
| `align` | (unset) | Alignment of the column and its heading (`"left"`, `"center"`, `"right"`). Unset: right when every non-empty value is a number, left otherwise. The first column names the row, so it stays left. `NUMERIC` values from PostgreSQL and MySQL (such as `SUM()` or `AVG()` of an integer column) reach the page as text, so set `"right"` for them |
| `bold` | `False` | Bold text |

**`Threshold`** (a condition of `CellStyle`)

| Key | Default | Description |
|---|---|---|
| `value` | (required) | Number to compare with |
| `class` (`css_class`) | (required) | Classes for a matching cell, separated by spaces (for example `bg-danger text-white`). `class` is a Python keyword, so pass it with `**{...}` as in the example above, or write `css_class=` |

**`ChartDef`** (`ViewDef(chart=...)`)

| Key | Default | Description |
|---|---|---|
| `type` | `"line"` | `"line"` or `"bar"` |
| `x` | (required) | Column for the x axis |
| `y` | (required) | Column for the y axis; a list draws several series |
| `x_label` | (unset) | Title of the x axis. Unset: the heading of the column (`labels` of the view), or its name |
| `y_label` | (unset) | Title or unit of the y axis |
| `ucl` | (unset) | Upper control limit: a dashed line, named `上限` (upper limit) with its value |
| `lcl` | (unset) | Lower control limit: a dashed line, named `下限` (lower limit) with its value |
| `target` | (unset) | Target: a dashed line, named `目標` (target) with its value |

**`AlertRule`** (items of `alerts`. Rules with the same condition are all shown, and all of them notify)

| Key | Default | Description |
|---|---|---|
| `view` | (required) | View to watch |
| `column` | (required) | Column to watch |
| `op` | (required) | `">"`, `">="`, `"<"`, `"<="`, `"=="` or `"!="` |
| `value` | (required) | Number to compare with |
| `level` | `"warning"` | `"info"`, `"warning"` or `"critical"`. The pages show お知らせ, 注意 or 重大 |
| `message` | `""` | Text for the pages and the notifications. Empty: a sentence made from the column label and the condition, such as 「温度(℃)が 80 より大きい行があります」 (there are rows whose 温度(℃) is greater than 80) |
| `notify` | `[]` | Channels (`"console"`, `"webhook"`, `"email"`). The pages show the alert without any channel |
| `enabled` | `True` | `False` keeps the rule in the settings but switches it off: it is not evaluated and sends nothing |

**`AlertDisplay`** (`alert_display`; only how alerts look. Evaluation, the channels in `notify` and `/api/alerts` ignore it)

| Key | Default | Description |
|---|---|---|
| `critical` | `"rows"` | How `"critical"` alerts are shown: `"rows"` (one by one) or `"summary"` (folded into one row that opens to the single alerts; on the wallboard it stays closed). They cannot be hidden: switch a rule off with `enabled=False` or lower its `level` instead |
| `warning` | `"rows"` | How `"warning"` alerts are shown: `"rows"`, `"summary"` or `"off"` (no row and no browser notification; while such alerts are active, the home page and the wallboard only give their number, and the light of the wallboard is amber). The notice that some alerts cannot be checked, because their data cannot be read, is shown even with `"off"` |
| `info` | `"rows"` | How `"info"` alerts are shown: `"rows"`, `"summary"` or `"off"` |
| `blink` | `True` | The frame and the light of a `"critical"` alert blink. `False` keeps them steady |
| `hold_kiosk` | `True` | While a `"critical"` alert is active, the wallboard stays on its view. `False` keeps the rotation going |

**`KpiCard`** (values of `kpis`)

| Key | Default | Description |
|---|---|---|
| `title` | (required) | Card heading |
| `query` | (required) | SQL that returns one value (starts with `SELECT` or `WITH`) |
| `unit` | `""` | Unit |
| `target` | (unset) | Target. The card then says 「達成」 (met) or 「未達」 (not met) and shows the target, for example `未達 目標 0 品目以下` |
| `higher_is_better` | `True` | Whether higher values are better (`False`: lower is better). The card writes 「以上」 (or more) after the target for `True` and 「以下」 (or less) for `False` |
| `format` | `"{:.0f}"` | Number format of the value and the target (Python format string; `"{:.1f}"` shows one decimal). When rounding would hide whether the target is met, decimals are added: 74.6 against a target of 75 stays `74.6` |
| `link_view` | (unset) | View opened when the card is clicked |

**`KioskConfig`** (`kiosk=...`)

| Key | Default | Description |
|---|---|---|
| `views` | `[]` | Views to rotate. Empty: all views. While a `"critical"` alert is active, only the views with such an alert are shown (in turn; if none of them is in this list, the rotation goes on as usual) |
| `rotate_seconds` | `15` | Seconds per view |
| `theme` | `"dark"` | `"dark"` or `"light"` |

When a table does not fit the screen, a line below it says so:
`ほか 8 行(全 17 行)、3 列(全 10 列)` ("8 more of 17 rows, 3 more of 10 columns"). Nobody
scrolls a wallboard, so write the view's SQL with the rows that matter at the top
(`ORDER BY`) and the columns that matter on the left (the order in `SELECT`).

Alerts get up to five lines, fewer when the table or chart needs the room. A last line
counts the others: `ほか 重大 2 件、注意 1 件` ("2 more critical, 1 more warning"). Among
alerts of the same severity, those of the view on the screen come first. If even those do
not all fit, each turn of the view starts one alert further.

When one line of alerts still leaves too little room, the lower rows of number cards are
hidden, and a note under the clock counts them: `数字のカード ほか 9 枚` ("9 more number
cards").

The screen may also hang upright. The text size follows the shorter side of the screen.

**`DashboardConfig`** (`dashboard=...`; every key except `views` can also be changed on the screen with 「レイアウトを編集」, Edit layout)

| Key | Default | Description |
|---|---|---|
| `views` | `[]` | Views with a mini chart on the home page (only views with a `chart`). Empty: every view with a `chart` |
| `columns` | `3` | Charts per row (1–4) |
| `cards` | `[]` | Order and look of the cards: a list of `DashboardCard`. The cards you list come first, in that order; views you do not list follow by the rule of `views`, so a view with a `chart` that you add later still appears |
| `kpis` | `[]` | Order of the KPI cards: a list of `DashboardKpi`. The KPIs you list come first; the rest follow |

**`DashboardCard`** (items of `cards` in `dashboard`)

| Key | Default | Description |
|---|---|---|
| `view` | (required) | View to show. A view without a `chart` works too and is shown as a table: its first 6 rows and a link 「すべて見る」 (See all) to the rest. A name that is not in `views` is skipped (`monitor-app check` reports it) |
| `hidden` | `False` | `True` removes the card. The view stays reachable from 「そのほかの画面」 (Other pages) on the home page and from the sidebar |
| `as_table` | `False` | `True` shows a view that has a `chart` as a table |
| `width` | `"normal"` | `"normal"` (one column), `"wide"` (two columns) or `"full"` (the whole row). On a screen narrower than 900px the cards stand in one column |

**`DashboardKpi`** (items of `kpis` in `dashboard`; the wallboard and `/api/kpis` ignore it)

| Key | Default | Description |
|---|---|---|
| `kpi` | (required) | Name of a KPI in `kpis`. An unknown name is skipped (`monitor-app check` reports it) |
| `hidden` | `False` | `True` removes the KPI from the home page |

**`SourceDef`** (values of `sources`: read-only import from files of other tools; the rules are in [docs/design/integrations_v2_2.md](https://github.com/mikawa-bushi/monitor-app/blob/main/docs/design/integrations_v2_2.md), Japanese)

| Key | Default | Description |
|---|---|---|
| `kind` | (required) | `"sqlite"`, `"jsonl"` or `"json"` |
| `path` | (required) | File to read (`~` works) |
| `table` | (required) | Target table (must be in `tables`) |
| `source_table` | (unset) | `sqlite`: table to read (required without `query`) |
| `query` | (unset) | `sqlite`: your own `SELECT` (`:wm` receives the last read position) |
| `watermark_column` | (unset) | `sqlite`: column used to read only new rows (only with `mode="append"`) |
| `record_path` | (unset) | `json`: dotted path to the list of records |
| `mapping` | `{}` | Column name → source key. Dots reach into nested values: `{"machine": "meta.machine_id"}`. With a mapping, only the columns it names are filled |
| `mode` | `"append"` | `"append"` or `"replace"` (`jsonl`: `"append"` only) |

</details>

**Check your work before you start the server:**

```sh
monitor-app check                 # config.py, SQL of every view and KPI, settings, database tables
monitor-app check --data          # also the CSV files: headers, types, encodings
monitor-app check --strict        # warnings also fail (exit code 1), e.g. in CI
```

A misspelled key is reported with its line, and the configuration still loads:

```text
警告(1 件):
  - config.py 15 行目: TableDef の未知のキー 'primay_key' は無視されます('primary_key' の誤りではありませんか?)
```

(“config.py line 15: unknown key 'primay_key' in TableDef is ignored — did you mean
'primary_key'?”) `check` also reports misspelled `MONITOR_*` names in `.env` (a typo in
`MONITOR_API_KEY` is an error, because authentication would stay off; the server also
logs a warning about them at start), API keys that are
example values (`change-me`), shorter than 16 characters or not ASCII, alert and chart
columns that do not exist in the view, and alert channels that are not configured.
`check --data` reads the CSV files exactly as `import-csv` does, so it reports the same
header matches, conversion problems and duplicate primary keys, and, with a PostgreSQL or
MySQL `MONITOR_DATABASE_URL`, values those databases would reject.

The legacy dict-style `config.py` of v0.x (`ALLOWED_TABLES` ...; the app's messages call
it 「v1 形式」, the v1 format) still loads; see **Migrating from v0.x** below.

## 🖱 Change settings and upload CSV files in the browser

Change settings on the screen without editing `config.py`. Saving applies the change at
once, without restarting the server, and open pages (the wallboard too) reload themselves.

**The dashboard layout** is changed with 「レイアウトを編集」 (Edit layout, `/?edit=1`) at the
top right of the dashboard, on the real cards:

- Drag a card by its dotted grip with the mouse or a finger, or move it one place at a
  time with the arrow buttons. Everything works with the keyboard alone, too.
- Choose for each card whether it is a chart or a table, and its width. Choose the number
  of charts per row (1–4) at the top right.
- 「隠す」 (Hide) moves a card to 「出していないカード」 (Cards not shown) at the bottom. Press it
  there to put it on the dashboard. Views without a chart are listed there as well and
  become table cards.
- 「保存」 (Save) changes the dashboard for everyone (not the wallboard). 「やめる」 (Quit)
  changes nothing. 「最初の配置に戻す」 (Back to the first layout) followed by a save returns
  to the layout in `config.py`.

**All other settings** are on the **Settings** page (「設定」 in the sidebar, `/settings`):

| Tab | What you can change |
|---|---|
| 「全般」 General | App name, header and footer text, refresh interval (in seconds) and mode |
| 「表とグラフ」 Tables and charts | Views: title, description, group, row limit, SQL, column labels, cell styles, chart (upper, lower and target lines); add and delete views |
| 「数字のカード」 Number cards | KPIs: title, SQL, unit, target, number format, linked view; add and delete KPIs |
| 「アラート」 Alerts | Condition (view, column, value), severity, text and channels of each alert; switch alerts off, add and delete them. How alerts look: per severity one by one, folded into one row or not shown; blinking and holding of the wallboard |
| 「大型表示」 Wallboard | Rotation, theme and screens |

- Tables, `sources` and the favicon stay in `config.py` (changing them would
  rebuild tables or read files on the server).
- Only the difference from `config.py` is stored, in the database (internal
  table `_settings`), so it survives restarts and is part of SQLite backups.
  Fields changed in the browser win over the same fields in `config.py`; the
  rest still come from `config.py` (a list such as the alerts is replaced as a
  whole). 「変えた設定をすべて消す」 (delete all changed settings) deletes the
  stored difference, so that `config.py` alone applies again.
- The condition of an alert reads as a sentence with choices in it ("when there
  are rows whose [column] in [view] is less than [value], report them as
  [critical]"). After every change, and before anything is saved, the page shows
  how many rows of the current data match and the row that would appear on the
  screens. 「アラートを設定」 on a table page (`/settings?view=<view>#alerts`)
  opens the alerts of that table, or a new one when there is none.
- Before saving, the same checks as `monitor-app check` run (dry-run of the
  SQL, alert and chart columns, channels); an error that the save would add
  blocks it. Errors that the settings in use already have are reported but do
  not block it. 「保存せずに確かめる」 runs the checks without saving. SQL
  entered in the browser must be a single `SELECT` with no `;` (not even inside
  quotes or comments; a trailing one is fine) and runs read-only. Put SQL that
  needs `;` in `config.py`.
- If someone else saved in the meantime, the save is refused and the page asks
  you to reload (for the dashboard layout, only if they changed the layout too).
  With `MONITOR_AUDIT_ENABLED=true` changes go to the audit log
  (`/api/audit?table=_settings`).
- If a view, KPI or chart that was changed in the browser is later removed from
  `config.py`, only the changes to it (title, alerts, its place on the
  wallboard, …) are left out; the settings page and the log name them, and the
  other changes stay in use. The stored difference is not rewritten, so
  restoring `config.py` brings them back (unless someone saves in the browser
  first). If nothing else is left, or the rest still does not fit, the server
  starts with `config.py` alone.

**Upload CSV** (「CSV の取り込み」 in the sidebar, `/upload`) imports a CSV file into a
table with the same code as `monitor-app import-csv`: encoding detection (UTF-8, Excel's
Shift_JIS), header variants, one transaction (nothing changes when the file cannot be read
or a primary key repeats inside it) and refusing to replace a table from a CSV that lacks
its columns. A row whose value cannot be converted does not fail the import. That row is
skipped with a warning that names the line, and the other rows are imported. Choose
whether to keep the current rows and add those of the CSV (a row whose key exists is not
added, and the current one stays) or to delete all current rows and put the CSV's rows in
their place (a CSV without a usable row deletes nothing). The uploaded file is not kept on
the server.

**Who can use them.** Settings, the dashboard layout and CSV upload are *admin features*:

| Configuration | Who can use the admin features |
|---|---|
| `MONITOR_ADMIN_KEY` set | Whoever logs in with the admin key (or sends it as `X-API-Key`). Holders of `MONITOR_API_KEY` cannot |
| Only `MONITOR_API_KEY` | Whoever logs in with the API key (same as writes) |
| Neither | Only this PC (`MONITOR_HOST=127.0.0.1` and no reverse-proxy settings). Disabled when the server is exposed on the LAN or behind a proxy |

Requests sent from pages on other sites (CSRF) are refused. If operators log in
with the API key to use the entry forms, set a separate `MONITOR_ADMIN_KEY` so
they cannot change the settings.

## ⚙️ Settings (`MONITOR_*` / `.env`)

Settings that differ per PC (database URL, port, passwords) do not belong in `config.py`.
Put them in `.env` in the project folder (copy `.env.example`, which explains every
setting) or set them as environment variables, which win over `.env`.

| Variable | Default | Description |
|---|---|---|
| **Database** | | |
| `MONITOR_DATABASE_URL` | `sqlite:///instances/database.db` | Database URL (SQLAlchemy form). PostgreSQL: `postgresql+psycopg://…` (with `[postgres]`); MySQL: `mysql+pymysql://…` (with `[mysql]`). URL-encode `@ : /` in passwords (`@` → `%40`). |
| `MONITOR_SQLITE_JOURNAL_MODE` | `wal` | SQLite journal mode: `wal` (readers and writers don't wait for each other), `delete`, `truncate`, `persist`, `memory` or `off`. Databases on network shares use `delete` automatically. |
| `MONITOR_SQLITE_SYNCHRONOUS` | `normal` | `off`, `normal`, `full` or `extra`. `normal` applies only in WAL mode: a power cut can lose the last commits but never corrupts the file. Otherwise SQLite's `full` is used. |
| `MONITOR_SQLITE_BUSY_TIMEOUT_MS` | `5000` | How long SQLite waits for a lock, in milliseconds. |
| `MONITOR_DB_WAIT_TIMEOUT` | `15` | Seconds to wait at startup until PostgreSQL/MySQL accepts connections (`0` = don't wait). Wrong passwords fail at once. Establishing a connection gives up after 10 s unless the URL sets its own timeout (after 60 s when a MySQL port accepts the connection and then sends nothing). |
| **Server and web** | | |
| `MONITOR_HOST` | `127.0.0.1` | Address to listen on. `127.0.0.1` = this PC only; `0.0.0.0` = other PCs too (then set `MONITOR_API_KEY`). |
| `MONITOR_PORT` | `9990` | Port to listen on (0–65535). |
| `MONITOR_ROOT_PATH` | `""` | Sub-path behind a reverse proxy, e.g. `/monitor` (`monitor` and `/monitor/` are accepted too). |
| `MONITOR_FORWARDED_ALLOW_IPS` | (unset) | Proxy addresses whose `X-Forwarded-*` headers are trusted (comma list, `*` = any). Unset: uvicorn's default (`FORWARDED_ALLOW_IPS`, else `127.0.0.1`). |
| `MONITOR_COMPRESS_RESPONSES` | `true` | gzip responses of 1 KiB or more (live updates are never compressed). |
| `MONITOR_ACCESS_LOG` | `true` | One log line per HTTP request. |
| `MONITOR_API_DOCS` | `true` | Serve the API documentation (`/docs`, `/redoc`, `/openapi.json`). `false` removes all three. |
| **Security** | | |
| `MONITOR_API_KEY` | (unset) | Turns on authentication: writes (API, forms, ingest) need the key — `X-API-Key` header, or a login in the browser (the session lasts 12 hours). Use 16 or more random characters; `monitor-app deploy` writes one into `.env`. An empty value counts as unset. |
| `MONITOR_PROTECT_READS` | `false` | Require the key for reading too (pages, read APIs and the API documentation). Has no effect unless `MONITOR_API_KEY` is set (with `MONITOR_ADMIN_KEY` alone, reading and writing need no key). |
| `MONITOR_ADMIN_KEY` | (unset) | Key for the admin features only (settings page, dashboard layout, CSV upload). When set, they accept this key and nothing else; logging in with it also allows reading and writing. Unset: `MONITOR_API_KEY` works. See **Change settings and upload CSV files in the browser** above. |
| `MONITOR_ALLOWED_HOSTS` | (unset) | Host names the server answers to (comma list; `*.example.com` matches subdomains, `*` turns the check off). Unset: a server that listens on `127.0.0.1` refuses host names other than `localhost`, its own names and IP addresses (DNS-rebinding protection); a server that listens on `0.0.0.0` or another address, and the reverse-proxy setups below, are not checked. A list is enforced on every interface. |
| `MONITOR_CORS_ORIGINS` | `[]` | Other web origins allowed to call the API, as JSON: `["http://localhost:3000"]`. Empty = same origin only. |
| **CSV import** | | |
| `MONITOR_CSV_DIR` | `csv` | Folder with the CSV files (relative to the folder you start the command in). |
| `MONITOR_CSV_ENCODING` | `auto` | `auto` = UTF-8 (with or without BOM), else the fallback encodings. Or a fixed encoding: `utf-8-sig`, `cp932`, `cp1252`, … |
| `MONITOR_CSV_ENCODING_FALLBACK` | `cp932` | Encodings `auto` tries after UTF-8 (comma list). |
| `MONITOR_INGEST_WATCH` | `false` | Watch the CSV folder and import changed files automatically (also polls `sources`). |
| `MONITOR_INGEST_INTERVAL` | `5` | Seconds between checks of the CSV folder. |
| `MONITOR_INGEST_MODE` | `replace` | `replace` (the table becomes the CSV's content) or `append` (only rows appended to the CSV; the read position is kept in the database, so rows appended while the server was stopped are imported at the next start; a file with no saved position is read from its end, see **Folder watching** below). |
| **View cache** | | |
| `MONITOR_VIEW_CACHE_TTL_MS` | `1000` | How long a view result is shared between clients, in ms (`0` = no cache). Applies to PostgreSQL/MySQL and to time-dependent SQL. |
| `MONITOR_VIEW_CACHE_MAX_AGE_MS` | `15000` | File SQLite: changes are detected at once; an unchanged result is reused for at most this long (ms). |
| `MONITOR_VIEW_CACHE_MAX_MB` | `256` | Approximate memory limit of the view cache; the least recently used results are dropped above it (`0` = no size limit). Use less on small PCs such as a Raspberry Pi. |
| **Backup and retention** | | |
| `MONITOR_BACKUP_DIR` | (unset) | Folder for automatic SQLite backups. Unset = no scheduled backups. |
| `MONITOR_BACKUP_INTERVAL_HOURS` | `24` | Hours between automatic backups (`0` = off). An overdue backup is taken at startup. |
| `MONITOR_BACKUP_KEEP` | `7` | Backups to keep, newest first (`0` = keep all). Also the default of `backup --keep`. |
| `MONITOR_RETENTION_INTERVAL_MINUTES` | `10` | Minutes between `TableDef.retention` clean-ups (`0` = off). |
| **Alert notifications** | | |
| `MONITOR_WEBHOOK_URL` | (unset) | Webhook for `notify=["webhook"]` (Slack, Teams or any JSON POST). |
| `MONITOR_SMTP_HOST` | (unset) | SMTP server for `notify=["email"]`. |
| `MONITOR_SMTP_PORT` | `587` | SMTP port. When not set: 587 / 465 / 25 to match `MONITOR_SMTP_SECURITY`. |
| `MONITOR_SMTP_SECURITY` | `starttls` | `starttls`, `ssl` (SMTPS) or `none` (plain, for internal relays). |
| `MONITOR_SMTP_TLS_VERIFY` | `true` | Verify the SMTP server's certificate (`starttls`, `ssl`). For an in-house CA, set the environment variable `SSL_CERT_FILE` to the CA file (in `.env` it has no effect); use `false` only for a self-signed relay that cannot be verified. |
| `MONITOR_SMTP_USER` | (unset) | SMTP user name. |
| `MONITOR_SMTP_PASSWORD` | (unset) | SMTP password. |
| `MONITOR_ALERT_EMAIL_TO` | (unset) | Recipients (comma list). |
| `MONITOR_NOTIFY_RETRIES` | `2` | Retries after a failed notification (waits 1, 2, 4 … s, at most 30 s). |
| **Audit log** | | |
| `MONITOR_AUDIT_ENABLED` | `false` | Record changes made through the table API and the entry forms (who, when, before/after), settings saved or reset on the settings page (table `_settings`) and CSV files uploaded in the browser (action `import`); read them at `/api/audit`. Bulk ingest (`/api/ingest/{table}`), the `import-csv` command, folder watching, `sources` and retention are not recorded. |
| **Logging** | | |
| `MONITOR_LOG_LEVEL` | `INFO` | `critical`, `error`, `warning`, `info`, `debug` or `trace` (any case). |
| `MONITOR_LOG_FORMAT` | `text` | `text` or `json` (one JSON object per line, for log collectors). |

- Two variables work **only as environment variables**, not in `.env`:
  `MONITOR_DEBUG=1` (full tracebacks, same as `--debug`) and `MONITOR_CONFIG_PATH` (the
  `config.py` read by `uvicorn monitor_app.main:app_factory --factory`, also a project
  folder or a path starting with `~`; `runserver` sets it from `--config`).
- A wrong value is explained in a short message instead of a traceback, for example
  `MONITOR_PORT='abc'(整数を指定してください)` ("give a whole number"). Passwords, keys
  and URLs are never printed.
- `monitor-app check` reports `MONITOR_*` names that are not settings (typos), and the
  server logs a warning about them at start.
- Every response carries the headers `X-Content-Type-Options: nosniff`,
  `X-Frame-Options: SAMEORIGIN` and `Referrer-Policy: same-origin`.

## ⚡ Performance and data safety

**SQLite in WAL mode.** File databases use `journal_mode=wal` and `synchronous=normal`:
readers and writers no longer wait for each other and writes need far fewer disk syncs.
A power cut can lose the last few commits, but does not corrupt the database; set
`MONITOR_SQLITE_SYNCHRONOUS=full` if every commit must survive. WAL keeps two side files
next to the database (`database.db-wal`, `database.db-shm`): move or copy them together,
or better, use `monitor-app backup`. On network shares WAL does not work, so Monitor App
switches to `delete` automatically for UNC paths, mapped network drives, NFS/SMB mounts,
WSL's `/mnt/c` and folders a virtual machine shares with its host (for example 9p and
virtiofs). macOS network shares are not detected: set
`MONITOR_SQLITE_JOURNAL_MODE=delete` there. `delete` is also the setting to get the
2.3 behaviour back.

**Backups.** Do not copy `database.db` while the server runs: in WAL mode the newest
rows may still be in the `-wal` file.

```sh
monitor-app backup                       # now, also while the server runs → backups/database-YYYYmmdd-HHMMSS.db
monitor-app restore backups/database-20261021-172955.db         # shows what would be replaced
monitor-app restore backups/database-20261021-172955.db --yes   # stop the server first
```

- Set `MONITOR_BACKUP_DIR=backups` in `.env` for automatic backups (every
  `MONITOR_BACKUP_INTERVAL_HOURS`, the newest `MONITOR_BACKUP_KEEP` are kept). A PC that
  is switched off at night gets its overdue backup at the next start.
- A backup is a single file, readable only by its owner. `restore` first checks the
  backup (SQLite `quick_check`; a damaged backup is refused and the database is left as
  it is), then copies the current database into the backup folder. It also repairs a
  database that no longer opens (for example after a power cut on an SD card): the
  damaged file is kept as `backups/database-damaged-YYYYmmdd-HHMMSS.db`. Files without
  tables (such as an empty file from a failed copy) are refused.
- Several projects may share one backup folder: each database marks its backups with an
  id in the file header, and rotation and the "last backup" time count only its own
  files. Temporary files left by an interrupted backup are deleted after an hour, and a
  backup dated in the future (wrong clock) does not stop the schedule.
- PostgreSQL and MySQL: use `pg_dump` / `mysqldump` (the commands tell you).

**Big and growing tables.** Give time-series tables a `Retention(...)`, add
`indexes=[["ts"]]` for the columns you sort or filter by, and limit what views return
(`ORDER BY ts DESC LIMIT 1000` or `max_rows=`). Behind the scenes, each view is computed
once and shared by all browsers, kiosks and alert checks. On SQLite, a change made by any
program (even `sync-sources` from cron) is noticed at once, and an unchanged result is
reused for up to `MONITOR_VIEW_CACHE_MAX_AGE_MS` (15 s). On PostgreSQL/MySQL, results are
reused for `MONITOR_VIEW_CACHE_TTL_MS` (1 s); writes made through the server itself (API,
forms, folder watching) show at once. The cache stays below `MONITOR_VIEW_CACHE_MAX_MB`
(256 MB). Unchanged data answers with `304 Not Modified`, and responses are
gzip-compressed; a view's compressed body is kept with the cached result, so it is
compressed once per change, not once per request.

**CSV encodings.** With the default `MONITOR_CSV_ENCODING=auto`, each file is read as
UTF-8 (with or without BOM) and, if that fails, as cp932 (Excel's
「CSV(コンマ区切り)」); a warning names the file and the encoding used. Caution:
Western-European Windows files (cp1252) are then also read as cp932. Depending on their
bytes, they import with garbled characters (`25°C` → `25ｰC`) or fail as unreadable. For
such files set `MONITOR_CSV_ENCODING=cp1252` (or
`MONITOR_CSV_ENCODING_FALLBACK=cp1252`). A few corrupt bytes in a UTF-8 file do not switch
it to cp932: only the rows that contain them are skipped, each with a warning that names
the line. NUL bytes (left by a power cut on SD cards) are removed, and rows that cannot be
parsed as CSV are skipped with a warning.

**Importing safely.** Every import runs in one transaction, so when an import stops on
an unreadable file or a repeated primary key, no table changes. A value that cannot be
converted does not stop it; only that row is skipped, with a warning that names the line.
Header spelling variants (`Name` vs `name`, full-width letters, extra spaces, BOM) are
matched to the declared columns. A replacing import keeps a table as it is when a declared column
(other than the primary key) is missing from its header (`--force` overrides). CSV files
that match no table are listed, with a suggestion when only the letter case differs. Rows
whose values are all empty (Excel's `,,,` lines) are skipped. A primary key that appears
twice in one CSV stops the import with both line numbers. A whole number that does not
fit in 64 bits skips only that row, with a warning, on every database. On PostgreSQL/MySQL
the same happens to any other value that does not fit its column (text longer than 255
characters, a number out of range). On SQLite, a replacing import first reads the CSV into a
temporary table and locks the database only for the final swap, so forms and the API keep
working during a large import (it needs temporary disk space about the size of the table).

**Folder watching.** With `MONITOR_INGEST_WATCH=true`, changed CSV files are imported
while the server runs. `MONITOR_INGEST_MODE=replace` replaces the table (CSV files that
change together are replaced together); `append` reads only the bytes added to the file,
so a 1-million-row log costs nothing extra, and a half-written last line waits until it
is complete. If a file is rotated or rewritten, it is read again from the top; rows whose
primary key exists are skipped, but files without a primary-key column get those rows
again. The read position is saved in the database, so rows appended while the server was
stopped are imported at the next start. A file with no saved position is read from its
end, and the rows already in it are not imported. A file has no saved position the first
time append watching reads it (the first start after upgrading from 2.3 counts too),
after `MONITOR_CSV_ENCODING` or `MONITOR_CSV_ENCODING_FALLBACK` changes between encodings
that can be read from the middle of a file (UTF-8, Shift_JIS (cp932), EUC-JP, Latin-1,
cp1252) only and a setting that includes any other encoding, and after any import that
wrote rows to its table, whether or not the server was running:
`import-csv` (with `--keep` or `--if-empty` only when it added rows),
`runserver --import-csv`, `--import-csv-if-empty` when it filled an empty table, and an
upload in the browser in either mode. To lose no rows, make the first start
`runserver --import-csv-if-empty`, so the rows already in the file are imported before
watching begins. After an import while the server is stopped, start the server before
rows are appended to that CSV file. After an import while it runs, keep it running until
the next row appended to that file has been imported. Right after a full import at
startup (`runserver --import-csv`, or the first start with `--import-csv-if-empty`), rows
appended during the few seconds before the watcher starts are not imported either
(`monitor-app serve --append` has no such gap). A file whose import failed (for example
"database is locked") is tried again at the next check, then at growing intervals up to
60 s. Until it succeeds, `tasks."ingest watcher".last_error` in `/api/health` names the
error type; `status` stays `ok` and the HTTP code stays `200`.

**Stopping.** `systemctl stop` (SIGTERM) and Ctrl+C stop running background work
(folder watching, retention, alert checks, `sources`) at its next SQL statement and roll
back its transaction. The server waits at most about 4.5 s for it, so even during a long
import it stops before systemd kills it (after 15 s in the unit that `deploy` writes).

## 🖥 Deploy

`monitor-app deploy` writes the start-up files for this OS: `systemd` on Linux and
`windows` on Windows. On other systems, name the target. It also writes a random
`MONITOR_API_KEY` into `.env` when there is none (it prints where, never the key itself).
Viewing stays open; adding, changing and deleting rows needs the key (log in on the page,
or send `X-API-Key`).

### Linux and Raspberry Pi (systemd)

Install Monitor App with pipx or `uv tool` first (not `uvx`: the service needs a Python
that stays where it is). Then, in the project folder:

```sh
monitor-app deploy systemd       # writes monitor-app.service for this folder, user and Python
sudo cp monitor-app.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now monitor-app
systemctl status monitor-app
journalctl -u monitor-app -f     # logs
```

The service runs `runserver --import-csv-if-empty` as your user, restarts after a crash
and reads the project's `.env` (where `deploy` put a generated API key; with `sudo`, the
new `.env` belongs to the user who ran `sudo`). The service listens on `127.0.0.1`, so
only this PC can open it. To open it from other PCs, set `MONITOR_HOST=0.0.0.0` in `.env`
and restart the service (`deploy` says so too). `deploy systemd` stops when the folder has
no `config.py` (`--force` writes the unit anyway; `--config FILE` uses another settings
file). For more than one project, rename the unit file (`monitor-app-line2.service`).

### Windows (start with the PC)

In the project folder:

```powershell
monitor-app deploy windows       # writes start-monitor.bat and install-task.ps1
.\start-monitor.bat              # test it (log: logs\monitor.log)
# As administrator: start at every boot (runs as you; no password is stored)
powershell -ExecutionPolicy Bypass -File .\install-task.ps1
# Without administrator rights: start when you sign in
powershell -ExecutionPolicy Bypass -File .\install-task.ps1 -AtLogon
# Remove the task
powershell -ExecutionPolicy Bypass -File .\install-task.ps1 -Uninstall
```

`start-monitor.bat` also listens on `127.0.0.1`. To open the app from other PCs, set
`MONITOR_HOST=0.0.0.0` in `.env` before you start it. Keep the project on a local drive
(the boot task cannot use network drives). The script warns when other users of the PC
can change the project folder, `config.py` or `start-monitor.bat` (it does not check
when run with `-AtLogon`). `-AsSystem` runs the task as the SYSTEM account instead (not
recommended: anything in the project folder then runs with full rights). Task Scheduler
does not restart a server that crashed: check `logs\monitor.log`.

### Behind a reverse proxy, under a sub-path

To serve Monitor App as `https://server/monitor/`, set `MONITOR_ROOT_PATH=/monitor` in
`.env`. It works whether or not the proxy strips the prefix. nginx:

```nginx
location /monitor/ {
    proxy_pass http://127.0.0.1:9990/;    # with the trailing "/" nginx strips /monitor; without it, keeps it
    proxy_http_version 1.1;
    proxy_set_header Host $http_host;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    proxy_set_header X-Forwarded-Proto $scheme;
    proxy_buffering off;                  # live updates (SSE) arrive immediately
    proxy_read_timeout 1h;
}
```

Caddy:

```caddyfile
# ":80" serves plain HTTP on port 80. Write your host name instead (for example
# monitor.example.com) and Caddy also gets an HTTPS certificate for it.
:80 {
    handle /monitor* {
        reverse_proxy 127.0.0.1:9990
    }
}
```

- Monitor App trusts `X-Forwarded-*` headers only from `MONITOR_FORWARDED_ALLOW_IPS`
  (default `127.0.0.1`). If the proxy runs on another machine, set it to the proxy's
  address, or to `*` when only the proxy can reach the port. Only then does
  the login cookie get the `Secure` flag behind HTTPS.
- Do not choose a sub-path that is also an app path (`/api`, `/static`, `/table`,
  `/form`, `/kiosk`, `/login`, `/settings`, `/upload`, `/docs`, `/redoc`,
  `/openapi.json`); a warning is logged if you do.
- The login cookie is limited to the sub-path, so several instances on one host keep
  separate sessions.
- A proxy on the same machine that serves Monitor App at the root path (no
  `MONITOR_ROOT_PATH`) and passes the original `Host` header to `127.0.0.1` needs
  `MONITOR_ALLOWED_HOSTS=<public name>`; otherwise requests get `400 Invalid host header`
  and the log names the setting.

### PostgreSQL and MySQL

```sh
pipx install "monitor-app[postgres]"   # PostgreSQL
pipx install "monitor-app[mysql]"      # MySQL
```

If monitor-app is already installed, add `--force`. With uv, use `uv tool install`.

```sh
# .env
MONITOR_DATABASE_URL=postgresql+psycopg://monitor:change-me@db-server:5432/monitor
# MONITOR_DATABASE_URL=mysql+pymysql://monitor:change-me@db-server:3306/monitor
```

- Write special characters in the password URL-encoded: `@` → `%40`, `:` → `%3A`,
  `/` → `%2F`. An unencoded `@` makes every command stop with a short message (the
  password is never printed). `postgres://...` URLs (as handed out by some cloud
  services) are rejected with a hint to write `postgresql+psycopg://...`.
- When the driver in the URL is not installed, every command stops and prints the command
  that installs it.
- At startup Monitor App waits up to `MONITOR_DB_WAIT_TIMEOUT` (15 s) for the database
  server, so it can start together with it (at boot, for example). Establishing a
  connection gives up after 10 s, also for a host that does not answer. A MySQL port that
  accepts the connection and then sends nothing is given up after 60 s.
- When the connection dies silently while Monitor App runs (the database server loses
  power, for example), the screens come back by themselves: a query without an answer for
  30 s is run again over a new connection. The dead connection itself is given up within a
  minute on Linux (other systems may take longer), and the database server is asked to
  drop its side within about 10 minutes. A query that only takes long, because of a lock
  for example, is not cut. At most three queries are run again at the same time, and they
  do not take the places of the other screens. Only a write that was sending data at that
  moment, a large import for example, may stand still for about 15 minutes. With psycopg,
  values in the URL (`?keepalives_idle=60` and so on) decide when a dead connection is
  given up.
- Monitor App uses up to 18 database connections at the same time and keeps up to 5 of
  them open. If its database account has a limit (`MAX_USER_CONNECTIONS` in MySQL,
  `CONNECTION LIMIT` in PostgreSQL; there is none by default), allow at least 18, better
  30: the server may count connections that died for about 10 more minutes. With a limit of
  about 10, a table that stays locked also stops the other screens and the writes until the
  lock ends.
- With PgBouncer or another proxy in between, only the proxy can notice that its own
  connection to the database died. Until it does, a view may stay unreadable, and its
  alerts cannot be checked (the pages say so). PgBouncer needs about two hours by default,
  and about two minutes with `tcp_keepidle = 60`, `tcp_keepintvl = 10` and
  `tcp_keepcnt = 6` in `pgbouncer.ini`.
- Tables are created at the first start. `monitor-app check` compares `config.py` with
  the existing tables and `monitor-app migrate` adds new columns.
- **Tables created by 2.4** store whole-number columns other than keys as `BIGINT` (Unix
  millisecond timestamps fit) and, on MySQL, datetimes with fractions of a second
  (`DATETIME(6)`). In tables created earlier, a row whose value does not fit its column
  is skipped with a warning that names the file, line and column.
- **MySQL tables created by 2.3.x or earlier** store float columns as single precision
  (`1234567.89` becomes `1234570`). For each float column run
  `ALTER TABLE <table> MODIFY <column> DOUBLE;` — the startup warning and `migrate` show
  the exact statements (and `check` the `DATETIME(6)` statement for datetime columns).
  PostgreSQL and SQLite need nothing.
- **PostgreSQL databases filled by 2.3.x**: id sequences that lag behind the rows imported
  from CSV are moved forward once (first start, import, `sync-sources` or `migrate`), so
  form and API inserts no longer fail with a duplicate key. If the database user may not
  change the sequence, a warning shows the SQL for an administrator.
- On MariaDB, write `LIMIT` inside the view's SQL instead of relying on `max_rows` or
  `?limit=` (MariaDB may ignore an `ORDER BY` inside a subquery).
- The integration presets (see **External tool integrations** below) use SQLite date
  functions and need SQLite.

### Monitoring: `/api/health`

```sh
curl http://127.0.0.1:9990/api/health
```

```json
{"status":"ok","version":"2.9.1","database":"ok","tasks":{"alert scheduler":{"running":true,"last_tick":"2026-10-21T17:30:44+09:00","last_error":null}}}
```

It answers `200` when the database responds to `SELECT 1` and `503` (with
`"status":"error"`) when it does not, needs no login and also answers `HEAD` requests.
`tasks` shows the background jobs (`ingest watcher`, `alert scheduler`, `retention`,
`backup`): whether they run, their last successful run and the type of their last error.

## 🌐 Endpoints

| Path | Description |
|---|---|
| `/` | Dashboard (home page): alerts, KPI cards, chart and table cards, links to the other pages and to the entry forms |
| `/?edit=1` | Edit the dashboard layout (admin feature; a server without admin features shows the ordinary dashboard) |
| `/table/{view}` | Live table / chart page |
| `/kiosk` | Andon wallboard (full screen, rotating). Without `kiosk=` it rotates all views every 15 seconds in the dark theme |
| `/form/{table}` | Operator entry form, for every table. `TableDef.form` adds a link on the home page and customises the form |
| `/settings` | Settings page (admin feature) |
| `/upload` | CSV upload (admin feature) |
| `/login` | Login page (used when `MONITOR_API_KEY` or `MONITOR_ADMIN_KEY` is set) |
| `/docs`, `/redoc` | OpenAPI documentation (these two pages load pinned Swagger UI / ReDoc versions from a CDN; login needed with `MONITOR_PROTECT_READS`; off with `MONITOR_API_DOCS=false`) |
| `GET/POST /api/tables/{table}` | List rows (`?limit=`, `?offset=`; `?offset=` works only together with `?limit=`; pages are ordered by primary key) / add a row (an integer primary key you send is ignored and a new number is assigned; a primary key that is not an integer is taken from the request; use `/api/ingest/{table}` to keep your own integer keys) |
| `GET/PUT/DELETE /api/tables/{table}/{id}` | One row |
| `POST /api/ingest/{table}` | Bulk insert (one object or a list). `?on_conflict=error` (default: duplicate key → `409`, nothing saved), `ignore` (skip existing keys; safe to resend), `update` (overwrite) |
| `GET /api/views/{view}` | View data (`?limit=`, `?offset=`; `?offset=` works only together with `?limit=`); sends an `ETag`, answers `304` when unchanged |
| `GET /api/views/batch?names=a,b` | Several views in one request. With `&head=b`, `b` returns only its first 10 rows (alerts are not evaluated for it). A view whose query fails or does not end within 50 seconds is named in `failed`; the others are still returned. A view that could not be read last time gets only half a second |
| `GET /api/views/{view}/stream` | Live updates (Server-Sent Events). Sends `message` when the data or the alerts change (the same JSON as `GET /api/views/{view}`), `failed` when the data cannot be read (`message` follows once it can), and `reload` when the settings change (the stream then ends) |
| `GET /api/views/{view}/export` | `?format=csv` (default) or `xlsx`. `xlsx` without the `xlsx` extra, and any other value, return CSV. `?bom=1` adds a UTF-8 BOM so Excel shows Japanese text correctly. Text that starts with `=` `+` `-` `@` is exported so that spreadsheets do not run it as a formula; `?raw=1` exports the values exactly as stored |
| `GET /api/kpis`, `/api/alerts`, `/api/schema` | KPI values, active alerts, table definitions |
| `GET /api/audit` | Change history (`?table=`, `?limit=`) when `MONITOR_AUDIT_ENABLED=true` |
| `GET/PUT/DELETE /api/settings` | Settings editable in the browser / check and save (`{"settings": {...}, "revision": "..."}`; an error that the save adds → `422`, saved by someone else first → `409`) / return to `config.py`. Admin feature. `issues` lists the problems found; those that stop the save have `blocking: true`. `ok` is `true` only when there is no error at all, so a save next to an older error succeeds with `ok: false` |
| `PATCH /api/settings` | Change and save only the fields you send, for example `{"settings": {"dashboard": {"columns": 2}}, "revision": "..."}` (JSON Merge Patch: `null` removes a field, a list is replaced as a whole). `revision` is required. Checks and response as for `PUT`; a field that cannot be changed in the browser → `422`. Admin feature |
| `POST /api/settings/check` | Check without saving (same rules as `monitor-app check`). Admin feature |
| `POST /api/settings/alert-preview` | Try one alert rule (the fields of `AlertRule`) on the current data without saving or notifying, for example `{"view": "temp_trend", "column": "temp", "op": ">", "value": 80}`. Returns the rows of the view (`rows`), the rows that match (`matches`), the lowest and highest value in the column now (`min`, `max`) and what the screens would show (`alert`, the shape of an `/api/alerts` item; its `count` is 0 when no row matches). `problem` says why the rule cannot fire, for example because the column does not exist or holds no number. Admin feature |
| `POST /api/upload/{table}` | CSV upload (multipart `file`, `mode=append` or `replace`, `force`). Admin feature |
| `POST /api/login` | Log in (form fields `key` and `next`). A matching key sets the session cookie and redirects to `next` (default `/`); a wrong key redirects to `/login?error=1` (both `303`) |
| `POST /api/logout` | Log out: ends the session on the server (until the server restarts), deletes the cookie and redirects to `/login` (`303`) |
| `GET/HEAD /api/health` | Health check (see above) |
| `POST /mcp` | Connection for AI agents (MCP; see "Connect an AI agent" below) |

With `MONITOR_API_KEY` set, send the key in the `X-API-Key` header:

```sh
curl -X POST "http://127.0.0.1:9990/api/ingest/readings?on_conflict=ignore" \
     -H "X-API-Key: YOUR-KEY" -H "Content-Type: application/json" \
     -d '[{"id": 100, "ts": "2026-10-21T08:00:00+09:00", "line": "L1", "temp": 25.5, "ok": true}]'
# {"success":true,"inserted":1,"skipped":0}
```

Errors raised by the app come back as JSON with a code, for example
`{"detail": {"code": "CONFLICT", "message": "..."}}`:

- `401 UNAUTHORIZED` (no key or a wrong key)
- `403 ADMIN_DISABLED` (the admin features are off in this configuration),
  `403 CROSS_SITE_REQUEST` (a request sent from a page on another site)
- `404` (`TABLE_NOT_FOUND`, `VIEW_NOT_FOUND`, `RECORD_NOT_FOUND`)
- `409 CONFLICT` (duplicate primary key; on PostgreSQL/MySQL also a row whose parent does
  not exist, or deleting a row that other rows reference; SQLite does not check foreign
  keys), `409 STALE_SETTINGS` (someone else saved the settings first)
- `422 INVALID_PAYLOAD` (a malformed value, or a whole number that does not fit in 64 bits;
  on PostgreSQL/MySQL also text that is too long or a number out of the column's range),
  `422 INVALID_SETTINGS` (the save would add an error, so nothing was saved)
- `503 DATABASE_BUSY` (the database is busy, for example with a large import; retry after
  the `Retry-After` seconds)
- `500` (`DB_SCHEMA_MISMATCH`, `DATABASE_ERROR`, `INTERNAL_ERROR`,
  `QUERY_EXECUTION_ERROR`, `SETTINGS_NOT_SAVED`) with a `ref=` that points to the details in the server log

SQL and the values you sent are never echoed. Some errors carry no code: a request that
fails FastAPI's own validation (`422` with `detail` as a list), an unknown path or method
(`404`, `405`, with `{"detail": "..."}`) and a refused host name (`400`, plain text).

## 🤖 Connect an AI agent (MCP)

Claude Code and other AI agents can connect to a running Monitor App and look up the
current data by themselves, without being taught the REST API. The connection is MCP
(Model Context Protocol) over Streamable HTTP; there is nothing to install or configure.
In Claude Code, register it like this:

```sh
claude mcp add --transport http monitor http://127.0.0.1:9990/mcp
# when reading needs the key too (MONITOR_PROTECT_READS=true):
claude mcp add --transport http monitor http://127.0.0.1:9990/mcp --header "X-API-Key: YOUR-KEY"
```

For clients whose settings file takes a command, such as Claude Desktop, `monitor-app mcp`
relays between the two. Keep Monitor App itself running separately. When reading needs the
key too, add `"env": {"MONITOR_API_KEY": "YOUR-KEY"}`:

```json
{
  "mcpServers": {
    "monitor": {
      "command": "uvx",
      "args": ["monitor-app@latest", "mcp", "http://127.0.0.1:9990"]
    }
  }
}
```

| Tool | Returns |
|---|---|
| `list_data` | The tables and views, and the current time. Tables come with column names and types; views with headings, row limit (`max_rows`) and chart settings (upper limit, lower limit and target lines) |
| `read_data` | Rows of one table or view, with filters (`where`), sorting (`order_by`) and totals (`group_by` and `aggregates`: count, sum, average, minimum, maximum; times can also be grouped by year, month, day, hour or minute) |
| `list_alerts` | The active alerts and the conditions being watched (pass a condition to `read_data` to see the matching rows) |
| `get_kpis` | KPI values, targets and status |

- Ask things like "which machine had the highest average temperature last month?" The
  database does the arithmetic, so the agent does not miscount long tables. Where a view
  on the page shows only the newest rows, the table still covers all of them.
- `read_data` returns 50 rows per call (`limit` up to 500) and about 100 KB of JSON (always
  at least one row); `offset` reads on. A read that does not end within 50 seconds
  returns an error. Numbers and times stored as text are ordered as such when every
  value in the view's column reads that way. Answers that are easy to misread, such as
  ones in text order, come with `notes`. Blank cells count as having no value. Whether
  two texts are equal follows the database's collation (MySQL's default ignores case,
  accents, and the difference between ハ and バ). Columns
  whose type in the database conflicts with `config.py`, such as numbers stored as text,
  cannot be used in conditions or totals.
- All four only read; they cannot change data or settings, and they do not accept SQL.
  What they can read, and the key they need, are the same as reading through the REST API
  (tables listed under `tables` in `config.py` are readable, including columns no view
  shows).
- Requests sent from a page on another site are refused (`403 CROSS_SITE_REQUEST`), except
  from the origins in `MONITOR_CORS_ORIGINS`.
- Supported MCP versions: `2026-07-28`, `2025-11-25` and `2025-06-18`. Errors in
  the message or in a tool come back in the JSON-RPC form, not in the form above.
  Descriptions and messages are in Japanese.

## 🔌 External tool integrations

Connect procdiag, netdiag and network-checker to Monitor App with a few lines. The
external tools are not changed (Monitor App only reads their files).

```python
from monitor_app.integrations import procdiag, netdiag, network_checker

config = procdiag.attach(config, db_path="/opt/procdiag/data/procdiag.db")
config = netdiag.attach(config)
config = network_checker.attach(config, hosts=["plc-01", "gateway"])
```

Each `attach()` call merges tables, `sources`, views and KPIs into your config. netdiag
and network_checker also add an alert rule; procdiag adds one only when you pass
`findings_json`. Run
`monitor-app sync-sources` to import on demand (for example from cron), or set
`MONITOR_INGEST_WATCH=true` for continuous polling. Full reference (Japanese):
[docs/design/integrations_v2_2.md](https://github.com/mikawa-bushi/monitor-app/blob/main/docs/design/integrations_v2_2.md)

## 🐍 Python API

Most people only need the `monitor-app` command. To build Monitor App into your own
program, use the names below. They are covered by the compatibility tests and keep
working across 2.x releases:

| Name | Use |
|---|---|
| everything in `monitor_app.__all__` (`MonitorConfig`, `TableDef`, `ViewDef`, `Retention`, ...) | the models of `config.py` |
| `monitor_app.main.create_app(config, settings=None)` | the FastAPI app for a `MonitorConfig` and `AppSettings` |
| `monitor_app.main.app_factory` | the same, from `MONITOR_CONFIG_PATH` (`uvicorn monitor_app.main:app_factory --factory`) |
| `monitor_app.settings.loader.load_config(path)`, `ConfigError` | load and validate a `config.py` (or a project folder) |
| `monitor_app.settings.runtime.AppSettings` | the `MONITOR_*` settings |
| `monitor_app.integrations.merge`, `procdiag.attach`, `netdiag.attach`, `network_checker.attach` | the integration presets |

```python
import uvicorn
from monitor_app.main import create_app
from monitor_app.settings.loader import load_config
from monitor_app.settings.runtime import AppSettings

app = create_app(load_config("myproject"), AppSettings(database_url="sqlite:///data.db"))
uvicorn.run(app, host="127.0.0.1", port=9990)
```

The logger names (`monitor_app`, `monitor_app.importer`, ...) stay the same too. Every
other module (`monitor_app.services`, `monitor_app.db`, `monitor_app.checks`,
`monitor_app.cli`, ...) is internal and may change in any release.

---

## ⬆️ Upgrading from 2.3.x

```sh
pipx upgrade monitor-app          # or: uv tool upgrade monitor-app / pip install -U monitor-app
monitor-app check --data          # read-only: reports what to adjust
```

With PostgreSQL or MySQL, reinstall with the extra for the driver instead, for example
`pipx install --force "monitor-app[mysql]"`.

Existing projects and databases keep working. Things you may notice:

- **SQLite switches to WAL** at the first start: `database.db-wal` and `database.db-shm`
  appear next to the database. Back up with `monitor-app backup` instead of copying
  `database.db` alone. `MONITOR_SQLITE_JOURNAL_MODE=delete` restores the old mode.
- **CSV encoding is detected** (`MONITOR_CSV_ENCODING=auto`): cp932 files that used to
  fail now import. cp1252 files, depending on their bytes, import with garbled characters
  or fail as unreadable; in both cases set `MONITOR_CSV_ENCODING=cp1252` for them.
- **Use `runserver --import-csv-if-empty`.** `--import-csv` still replaces the tables at
  every start and now warns when a table with an entry form is replaced.
- **Imports are stricter and safer**: a replacing import keeps the rows of a table whose
  CSV header lacks a declared column other than the primary key (`import-csv` exits 1;
  `--force` overrides), `--keep` skips existing keys instead of failing, and rows whose
  values are all empty are skipped.
- **Command output**: errors are short messages on stderr (`--debug` shows tracebacks);
  uvicorn's lines have timestamps, and access-log lines go to stderr instead of stdout.
  `runserver` checks that the port is free before importing, and always runs one worker
  process.
- **`/api/health`** returns `503` when the database is unreachable, and its body gained
  `version`, `database` and `tasks`.
- **Log in again once**: login sessions from 2.3.x are no longer accepted. A session now
  ends after 12 hours, and logging out ends it on the server too. The server keeps the
  logged-out sessions in memory only, so after a restart a logged-out cookie works again
  until its 12 hours are up.
- **An empty `MONITOR_API_KEY=` line** now means "no key". Before, authentication looked
  switched on, but it could be bypassed. Set a real key or remove the line.
- **E-mail notifications verify the SMTP server's certificate.** A relay with a
  self-signed or otherwise invalid certificate fails until you set the environment
  variable `SSL_CERT_FILE` (in-house CA) or `MONITOR_SMTP_TLS_VERIFY=false`.
- **Host names are checked** when the server listens on `127.0.0.1` (see
  `MONITOR_ALLOWED_HOSTS`). Only a reverse proxy on the same machine that serves the app at
  the root path and passes the original `Host` header needs
  `MONITOR_ALLOWED_HOSTS=<public name>`.
- **PostgreSQL databases filled by 2.3.x** get their id sequences moved forward
  automatically at the first start (nothing to do).
- **Alerts** are evaluated on the full view data only: `?limit=` pages no longer fire or
  clear alerts (no more repeated notifications).
- **Responses are gzip-compressed** (`MONITOR_COMPRESS_RESPONSES=false` turns it off).
  Duplicate keys in `POST /api/ingest` return `409` JSON. On PostgreSQL/MySQL,
  `/api/views/batch` now returns DECIMAL values as strings, like `GET /api/views/{view}`.
  A locked database answers `503 DATABASE_BUSY` (was `500 DATABASE_ERROR`), other
  unexpected errors return JSON (`500 INTERNAL_ERROR`) instead of plain text, and exports
  protect text that starts with `=` `+` `-` `@` from spreadsheets (`?raw=1` turns it off).
- **`date` / `datetime` values** accept more formats (`2026/10/21`, `Z`, `+09:00`); values
  with a time zone are stored in the PC's local time.
- **config.py**: unknown keys now produce a warning (with `python -W error` an error);
  a trailing `;` in view and KPI SQL is allowed.
- **MySQL**: float columns of tables created by 2.3 are single precision; run the
  `ALTER TABLE ... DOUBLE` statements printed at startup.
- **Docker**: there is no Docker image any more. Install with pipx or uv and let
  `monitor-app deploy` write the start-up files (see **Deploy**).
- **Removed** the unused images `img/background.webp` and `img/logo.webp`.
- **Going back to 2.3.x**: a `config.py` that uses `"datetime"` columns, `retention` or
  `max_rows`, or imports `Retention`, `DashboardConfig` or `SourceDef` from `monitor_app`,
  does not load in 2.3.x. If `config.py` uses `sources` or the procdiag / netdiag /
  network-checker presets, 2.4 has saved their read positions in a form 2.3.x cannot
  compare. **Do not delete the `_ingest_state` rows**: 2.3.x would import everything again
  and fail on every poll or add the rows twice. Instead, stop the server and convert the
  positions while 2.4 is still installed, in the project folder:

  ```sh
  python -c "from monitor_app.db.ingest_state import unwrap_typed_cursors as u; print(u('sqlite:///instances/database.db'))"
  ```

  Use the Python that has monitor-app 2.4 (the `python` of its venv; for pipx or
  `uv tool` installs, `uvx --from monitor-app python -c "..."` works), and for
  PostgreSQL/MySQL your `MONITOR_DATABASE_URL` instead of the SQLite URL (with `uvx`, add
  the extra for the driver: `--from "monitor-app[mysql]"`). It prints how many rows it
  converted. The same in SQL:
  `UPDATE _ingest_state SET cursor = json_extract(cursor, '$.v') WHERE cursor LIKE '{"v":%'`
  (SQLite), `UPDATE _ingest_state SET cursor = (cursor::json ->> 'v') WHERE cursor LIKE '{"v":%'`
  (PostgreSQL),
  ``UPDATE _ingest_state SET `cursor` = JSON_UNQUOTE(JSON_EXTRACT(`cursor`, '$.v')) WHERE `cursor` LIKE '{"v":%'``
  (MySQL). Then install 2.3.x; it continues where 2.4 stopped. 2.4 reads the converted
  positions too, so upgrading again later is safe. WAL mode and the backup id in the
  SQLite file header do not bother 2.3.x.

Details and the reasons: [CHANGELOG.md](https://github.com/mikawa-bushi/monitor-app/blob/main/CHANGELOG.md).

## 🔄 Migrating from v0.x

v2 was rebuilt on FastAPI + Pydantic. The legacy dict-style `config.py`
(`ALLOWED_TABLES` / `VIEW_TABLES` / `TABLE_CELL_STYLES`) **still loads** through a
compatibility shim, but new projects should use `MonitorConfig`. Key changes:

- `python app.py runserver` → `monitor-app runserver` (the app no longer lives in your project)
- DB settings (`DB_TYPE`, passwords) → `MONITOR_DATABASE_URL` environment variable
- API paths: `/api/<table>` → `/api/tables/{table}`, `/api/view/<v>` → `/api/views/{view}`
- Tables created by v0.x may have no primary key: `monitor-app check` reports them and
  explains how to rebuild them.

Design notes (Japanese): [redesign](https://github.com/mikawa-bushi/monitor-app/blob/main/docs/design/redesign_v2.md) ·
[v2.1 features](https://github.com/mikawa-bushi/monitor-app/blob/main/docs/design/feature_expansion_v2.1.md) ·
[v2.2 integrations](https://github.com/mikawa-bushi/monitor-app/blob/main/docs/design/integrations_v2_2.md) ·
[v2.3 UI](https://github.com/mikawa-bushi/monitor-app/blob/main/docs/design/ui_redesign_v2_3.md) ·
[all documents](https://github.com/mikawa-bushi/monitor-app/blob/main/docs/README.md)

## 🛠 Development

```sh
git clone https://github.com/mikawa-bushi/monitor-app.git
cd monitor-app
uv sync --all-extras                  # .venv with all extras and the dev tools, from uv.lock
uv run pytest                         # full test suite
uv tool install pre-commit            # runs the git hooks (once per machine)
pre-commit install                    # hooks (see below)

# Try your working copy on a project in another folder:
uv run monitor-app startproject ../demo
cd ../demo
uv run --project ../monitor-app monitor-app runserver --import-csv-if-empty
```

See [CONTRIBUTING.md](https://github.com/mikawa-bushi/monitor-app/blob/main/CONTRIBUTING.md)
for the test markers, the compatibility tests and the coding conventions.

### Pre-push security & quality checks

A [pre-commit](https://pre-commit.com/) config scans for **secrets** and enforces
formatting locally, before code leaves your machine. Enable it once per clone:

```sh
uv tool install pre-commit   # once per machine
pre-commit install           # installs the commit + pre-push hooks
pre-commit run --all-files   # optional: run across the repo now
```

- **gitleaks** — blocks hard-coded secrets (PyPI/AWS/GCP tokens, GitHub PATs, private keys)
- **detect-private-key / check-added-large-files / check-merge-conflict**, plus **ruff-check / ruff-format** (the hooks pin their own version in `.pre-commit-config.yaml`; CI uses the version in `uv.lock`)
- **check-commit-identity** (pre-push) — rejects commits whose author/committer e-mail is off the allowlist, keeping work/other identities out of history (`scripts/check_commit_identity.py`; extend via the `MONITOR_ALLOWED_EMAILS` env var)
- **check-ai-traces** (commit + pre-push) — flags traces of AI-agent tools (config dirs, file content, commit metadata) so they don't leak into the repo. Tool patterns are data-driven in `scripts/check_ai_traces.py` (extend the `TOOLS` list or `MONITOR_AI_TRACE_EXTRA`; ignore paths via `.ai-trace-ignore`)

Audit **every file git tracks and the full git history** on demand (untracked files are
not scanned; `README.md`, `README_ja.md`, `.pre-commit-config.yaml`,
`scripts/check_ai_traces.py` and the paths in `.ai-trace-ignore` are always skipped):

```sh
python3 scripts/check_ai_traces.py --all   # exit 0 = no traces found
```

> ⚠️ Local hooks can be skipped with `git commit/push --no-verify`. For an
> unbypassable gate, also make `gitleaks` a required GitHub Actions check.

## 📜 License

[MIT](https://github.com/mikawa-bushi/monitor-app/blob/main/LICENSE)
