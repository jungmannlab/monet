# Monet

<img src="release/logos/monet-logo.png" alt="Monet logo" width="120" align="right"/>

A Python-based laser power calibration and control suite for microscopy systems. Monet automates calibration of laser power through attenuators (rotation mounts, NIDAQ, AOTF) and power meters, storing results in a SQLite database behind a FastAPI server or in a legacy Excel file. Named after the impressionist painter for his mastery of light intensity.

## Features

- Automated power calibration across multiple lasers and power levels
- Sinusoidal, linear, and polynomial curve fitting for attenuation mapping
- Three power-setting modes — combined (laser + attenuator), fixed-laser (adjust attenuator only), fixed-attenuator (adjust laser only)
- **Closed-loop power setting** with a PI controller against a power meter, with configurable tolerance and gains
- **Guided onboarding wizard** (`python -m monet setup` + GUI first-run wizard) that connects a new machine to the server, authors its config, and verifies the hardware
- Interactive CLI for calibration, adjustment, and power setting
- **PyQt6 GUI** with a Calibrate / Set Power / Database tab set, including a live feedback-convergence plot
- **Embeddable widget API** (`monet.qt`) — the GUI can be dropped into any other Qt application
- Centralized database server for concurrent multi-microscope access
- Hardware abstraction layer with pluggable laser, attenuator, and power-meter drivers
- Migration tooling from legacy Excel databases to SQLite
- MicroManager integration: measured power is written into the acquisition comment when available

## Prerequisites

**Python >= 3.10** with Anaconda (recommended):

```bash
conda create -n monet python=3.10
conda activate monet
```

**Hardware drivers** are loaded *lazily*, only when the corresponding hardware class is first instantiated. You can install Monet and run it (in test/simulation mode, with the headless test hardware, or as an embedded widget) without any of these. Install the ones you actually use:

- Kinesis rotation mount → Thorlabs Kinesis software (`msl-equipment`)
- Thorlabs PM100 power meter → Thorlabs Optical Power Monitor software (`ThorlabsPM100`, `pyvisa`)
- NI DAQ analog-output attenuator → NI-DAQmx driver (`nidaqmx`)
- Cobolt lasers → `pycobolt`
- Toptica iBeam lasers → `microscope`
- Beam path (filter wheels, shutters) → Micro-Manager + `pycromanager`

## Installation

All dependencies are declared in `pyproject.toml`. The base install covers the
CLI and analysis (and runs against the simulated `Test*` hardware); optional
extras add the GUI, the database server, and the real-instrument SDKs.

```bash
# Base install (development mode)
pip install -e .

# Optional extras — combine in one bracket as needed, e.g. ".[gui,server]"
pip install -e ".[gui]"       # PyQt6 GUI (python -m monet gui)
pip install -e ".[server]"    # FastAPI calibration server (python -m monet serve)
pip install -e ".[hardware]"  # real-instrument SDKs (pyvisa, nidaqmx, ...)
pip install -e ".[dev]"       # test / development tooling
pip install -e ".[setup]"     # paramiko, for the wizard's SSH server install
pip install -e ".[all]"       # everything above
```

monet installs **no console-script `.exe`** (`Scripts\monet.exe`). pip renders
console entry points as small, unsigned launcher executables on Windows, and
Trend Micro Apex One's machine-learning engine false-positives them
(`Troj.Win32.TRX.*`) and quarantines them on install, silently breaking it. Run
monet via the module form instead — identical behaviour, no executable to flag:

```bash
python -m monet gui             # was: monet gui
python -m monet serve ...       # was: monet serve
python -m monet.admin.cli       # was: monet-admin-cli
python -m monet.admin.qt        # was: monet-admin-gui
```

To keep the bare `monet` command on Windows, copy `deploy/monet.cmd` (a non-PE
batch wrapper that forwards to `python -m monet`) onto `PATH`. The standalone
Windows installer below likewise ships **no custom `.exe`** — it launches the
GUI with the signed CPython interpreter (see below).

### Standalone Windows install (`Monet-Setup-<version>.exe`)

For a lab acquisition PC that shouldn't need a Python/conda setup, each tagged
release ships a one-click Windows installer, **`Monet-Setup-<version>.exe`**, on
its [GitHub Release](https://github.com/jungmannlab/monet/releases). Run it to
*install* Monet per-user (no admin rights): it adds a **Monet GUI** entry to the
Start menu, an Add/Remove-Programs entry, and an uninstaller. The first-run
setup wizard then connects the machine to the calibration server and records the
default microscope (see `MONET_MICROSCOPE` below), so the Start-menu shortcut
launches straight into that microscope — no command-line argument needed.

The same Release also carries a **portable zip** (`monet-gui-portable-<version>.zip`)
for anyone who prefers to run it without installing — unzip it and run
**`Monet GUI.cmd`** (or `pythonw.exe monet_gui.py`) inside. Both are built by CI
(`.github/workflows/release-windows.yml`): `packaging/build-embedded.ps1`
assembles a folder from the **python.org embeddable CPython** plus a real
`pip install .[gui,hardware,setup]` into it, and `packaging/monet-gui.iss`
(Inno Setup) lays that folder down with a Start-menu shortcut.

The GUI launches via the bundle's **`pythonw.exe monet_gui.py`** — the only
executables shipped are `python.exe`/`pythonw.exe` (Authenticode-signed by the
Python Software Foundation) and vendor DLLs, so there is **no custom unsigned
`.exe`**. The earlier PyInstaller build shipped a `monet-gui.exe` bootloader
that Trend Micro Apex One's TrendX engine false-positived as `Troj.Win32.TRX.*`
and quarantined; the embeddable build removes that artifact entirely. (If you
have a code-signing certificate, the release CI will also sign the installer
when `WINDOWS_CODESIGN_PFX_B64` / `WINDOWS_CODESIGN_PASSWORD` secrets are set.)

The build bundles the `[hardware]` extra, so the **vendor SDK Python packages**
(msl-equipment, pyvisa, nidaqmx, pycobolt, python-microscope, pycromanager,
ThorlabsPM100) ship inside the exe — a real rig can connect without a separate
Python install. What the exe **cannot** carry is each vendor's **DLL/runtime**:
Thorlabs Kinesis (`C:/Program Files/Thorlabs/Kinesis`), the NI-DAQmx runtime,
Micro-Manager, etc. must still be installed on the acquisition PC; the bundled
GUI drives whatever is present.

Once installed, **Help ▸ Check for Updates…** compares the running version
against the latest GitHub release, and the GUI's **Doctor** tab shows where
monet reads its configuration and whether the calibration server is reachable —
the first stop when a rig misbehaves.

## Quick Start

### First-time setup wizard (`python -m monet setup`)

On a freshly installed acquisition machine, the fastest path is the guided
wizard — it connects you to the lab's calibration server (or stands a new one
up), points monet at your `configs.yaml` / `protocols.yaml`, authors a
microscope entry, verifies the hardware, and writes the per-machine `.env`:

```bash
python -m monet setup          # interactive terminal wizard
```

The PyQt6 GUI opens the same wizard **automatically on first launch** (when the
machine is not configured yet), and you can re-open it anytime from its
**Setup → Setup Wizard…** menu. To let the wizard install the server on a Linux
box over SSH, add the optional extra: `pip install -e ".[setup]"` (otherwise it
prints the manual steps to run there). See
[`docs/ONBOARDING.md`](docs/ONBOARDING.md) for the full walkthrough.

The wizard also records the microscope it authored as **`MONET_MICROSCOPE`** in
the `.env` — the microscope the GUI connects to when launched without a `<Name>`
argument (e.g. from the installed build's Start-menu shortcut). A command-line
name still overrides it: `python -m monet gui OtherScope`.

**Moving an Excel database onto a server.** If a rig already has an Excel
calibration database and you're adopting the central server, use
**Setup ▸ Migrate Excel database → server…** in the GUI (or the setup wizard's
optional *Import existing data* step, or the CLI `python -m monet migrate
--source power_database.xlsx --url http://server:8000`). It uploads the Excel
records to the server and **merges** into whatever is already there —
rows with the same microscope / wavelength / power / date / time are skipped,
so it's safe to re-run and to point several rigs' databases at one server.
Use the dialog's **Preview** to see how many records are new before committing.

### Single-microscope setup (Excel database)

Place the power meter head above the objective, connect the power meter, and switch on the laser.

```bash
# Calibrate a microscope
python -m monet calibrate Voyager

# Set power interactively
python -m monet set Voyager

# Or launch the graphical interface
python -m monet gui Voyager
```

Inside the interactive `set` shell:

```
(monet set) laser 561              # select the 561 nm laser
(monet set) mode fixed_attenuator  # keep attenuator fixed, adjust laser power
(monet set) range                  # show the accessible power range
(monet set) power 50               # set 50 mW (open-loop, from calibration)
(monet set) feedback 50            # set 50 mW closed-loop against the powermeter
(monet set) measure                # read the powermeter + calibration deviation
(monet set) status                 # show all lasers + accessible range
(monet set) exit
```

`mode` accepts `combined` (default), `fixed_laser`, or `fixed_attenuator`. `feedback` and the fixed modes require a multi-power calibration (≥ 2 calibrated laser power levels). PI gains and tolerance for `feedback` are tunable via `feedback_config --kp: 0.9 --ki: 0.1 --tol: 1.0 --max_iter: 20`.

### Multi-microscope setup (database server)

Start the centralized database server on one lab machine. `serve` binds
`127.0.0.1` by default; to reach it from other machines you must expose it on the
network **and** configure authentication (see [Authentication](#authentication)
below) — the server will refuse a non-loopback bind without tokens:

```bash
# tokens configured -> may bind the network interface
export PAINT_MONET_TOKENS="s3cr3t-write:write:microscope-mercury,s3cr3t-read:read:dashboards"
python -m monet serve --db-path /shared/calibrations.db --host 0.0.0.0 --port 8000
```

Then configure each microscope's YAML config to point at the server:

```yaml
database: http://server-hostname:8000
```

All `calibrate`, `set`, `adjust`, and `gui` commands work unchanged — `monet` automatically routes through HTTP when the database path is a URL.

### Target-power API (for the recommender)

Passing a microscope name to `serve` additionally exposes a **target-power API**
so an external recommender (PycroFlow) can set a per-laser power and log the
measured value:

```bash
python -m monet serve <MicroscopeName> --host 127.0.0.1 --port 8000
```

- `POST /power/set` — set a per-laser target power (`write` scope). Reuses the
  closed-loop PI setter when a power meter is attached, else sets open-loop from
  the calibration; returns the measured power. The request is **clamped to a hard
  per-laser safety ceiling** before the laser is actuated (see below).
- `GET /power` — read back the current measured/predicted power (`read` scope).
- `POST /laser/set` `{laser, enabled}` — enable/disable one laser's emission
  (`write`). `POST /laser/off` disables **all** lasers — the fail-safe the
  recommender/PycroFlow calls on end-of-run and abort (A10/C21). `GET /laser`
  reports per-laser state (`read`).

Without a microscope name, `serve` runs the database only and the `/power` and
`/laser` routes return `503`.

**Safety ceiling (C34).** A monet `write` actuates laser hardware, so power-set
is bounded by a hard per-laser maximum. Until the versioned site descriptor
(WP-FLEET) supplies it, configure the ceiling in the microscope YAML:

```yaml
safety:
  max_power_mw:
    488: 120.0
    561: 200.0
    640: 200.0
```

A request above the ceiling is clamped down (the response flags `clamped: true`
and reports the delivered `target_power_mw`); the hardware is never driven above
the ceiling. Enforcement is in code, not advisory.

### Authentication

The serve API (calibration DB **and** the power actuator) uses the shared
bearer-token auth helper from picasso-registry (`picasso_registry.auth`, WP-3b /
[ADR-001](https://github.com/jungmannlab/picasso-registry/blob/main/docs/adr/001-service-authentication.md)),
so both DNA-PAINT services share one audited implementation.

- **Tokens** live in `PAINT_MONET_TOKENS` (never committed, never in the DB) as a
  comma/semicolon/newline-separated `token:scope:label` map. `scope` is `read` or
  `write`; `label` is the attributable holder (e.g. `microscope-mercury`,
  `cluster`). A `write` token also satisfies `read`.
- **Scopes:** `write` on DB edits (`/calibrations`, `/factors`,
  `/calibrations/delete`, `/database/restart`) and on `POST /power/set`; `read` on
  the query routes and `GET /power`. `/health` is public.
- **monet's own clients** (a microscope running `calibrate`/`set`, or the GUI,
  pointing `database:` at an auth-enabled server) read their token from
  `PAINT_MONET_TOKEN` (a single value, not the server's map). Because the client
  both reads and writes the DB, give it a **`write`** token. Unset ⇒ no header
  sent (works against a loopback / auth-off server). **Enable auth on a networked
  server and set `PAINT_MONET_TOKEN` on the clients together** — a token-enforcing
  server rejects token-less clients with 401.
- **Toggle (`PAINT_MONET_AUTH`)** for easy onboarding — `off` | `on` | `auto`
  (default `auto`): `auto` enforces iff tokens are set (backward-compatible);
  `off` runs open on loopback and makes the client omit its token (debugging);
  `on` requires tokens and makes `python -m monet serve` refuse to start without them. Set
  it in `.env` alongside the token.
- **Fail-closed:** with auth inactive the service refuses any non-loopback bind
  (startup guard) and any non-loopback request (request-time net). Loopback dev
  stays zero-config.
- **TLS:** terminate TLS at a reverse proxy (Caddy/nginx) or run uvicorn with
  `--ssl-keyfile`/`--ssl-certfile`. Do not expose plain HTTP off-box.
- **Dashboard:** the browser dashboard (`/dashboard/`) is **bearer-guarded** —
  when auth is enabled it shows a login prompt, and you paste a token (a `read`
  token views; a `write` token also deletes). The token is kept in the browser's
  `localStorage` and sent as `Authorization: Bearer` on each request; sign out
  clears it. You may still add a reverse-proxy layer (HTTP Basic / lab SSO) in
  front, per ADR-001.

#### Creating, storing & rotating tokens

**The easy way — `monet token`** (run on the server box, where the `.env` lives).
It generates the token, writes the `PAINT_MONET_TOKENS` map for you, and prints
the value once with the exact line to paste on the client:

```bash
python -m monet token add --scope write --label microscope-mercury  # prints PAINT_MONET_TOKEN=…
python -m monet token add --scope read  --label dashboards
python -m monet token list        # scopes + labels only (never the values)
python -m monet token rotate --label microscope-mercury
python -m monet token revoke --label microscope-mercury
# --env-file PATH targets a specific .env (default: the package-root .env)
```

Tokens are read at startup. To apply a change, restart `serve` — or, on Unix,
`kill -HUP <serve-pid>` **live-reloads** the tokens with no downtime.

> **systemd `EnvironmentFile` deployments:** `monet token` and the SIGHUP reload
> both target a **`.env`**, not a systemd `EnvironmentFile`. If your unit sets
> tokens via `EnvironmentFile=/etc/monet/monet.env`, pass `--env-file
> /etc/monet/monet.env` to `monet token` and `systemctl restart` the unit to
> apply — editing the package-root `.env` (the default) would be silently ignored
> by such a server.

Give each machine/role its **own** label so it can be rotated/revoked
independently; the
`label` is what attributes writes in the logs.

**Verify from a client — `python -m monet auth test`.** On a rig whose `.env`
has `PAINT_MONET_TOKEN`, check the whole chain (reachability + auth) and see the
label/scope the server knows the token by:

```bash
python -m monet auth test --url http://<server>:8000   # or: ... auth test <MicroscopeName>
# -> Authenticated: YES — 'microscope-mercury' (scope: write)
```

Exit code is 0 when the server accepts the token (or auth is off), 1 otherwise.

**By hand** (equivalent): a token is just a high-entropy string that must not
contain `:` `,` `;` or a newline (the map's separators):

```bash
python -c "import secrets; print(secrets.token_urlsafe(32))"   # or: openssl rand -hex 32
# then add one `token:scope:label` entry per holder, comma-separated, to
# PAINT_MONET_TOKENS (see below).
```

**Store** it out of the repo and off the DB: a per-machine, root-owned
`EnvironmentFile` is the simplest fit for the systemd unit that runs `serve`:

```ini
# /etc/monet/monet.env   (chmod 600, owned by the service user; NEVER committed)
PAINT_MONET_TOKENS=Xy7...q:write:microscope-mercury,Zq9...t:read:dashboards
MONET_DB_PATH=/shared/calibrations.db
```
```ini
# /etc/systemd/system/monet-serve.service
[Service]
EnvironmentFile=/etc/monet/monet.env
ExecStart=/opt/monet/.venv/bin/monet serve Mercury --host 0.0.0.0 --port 8000
```

A gitignored `.env` (loaded by your shell/`direnv`) or a secrets manager works
too; the only hard rules are *never in git* and *never in the calibration DB*.

**Rotate / revoke** with `python -m monet token rotate/revoke --label <holder>` (or edit the
map by hand), then restart `serve`. Because each holder has a distinct `label`,
you can rotate/revoke one microscope or the dashboards without disturbing the
others. There is no online revocation list — a change applies on restart, so keep
the map small and per-role.

```bash
# clients send the bearer token
curl -H "Authorization: Bearer $TOKEN" \
     -X POST http://scope:8000/power/set \
     -d '{"laser": 488, "target_power_mw": 30}'
```

**Testing & rollout:** to validate server–client auth before touching production
(how to generate `<wtok>`/`<rtok>`, a hardware-free harness, a two-machine dry run
against a copy of the prod DB, and the safe cutover ordering), see
[`docs/staging/ROLLOUT.md`](docs/staging/ROLLOUT.md).

## Usage

| Mode | Command | Description |
|---|---|---|
| Calibrate | `python -m monet calibrate <Name>` | Run power calibration protocol |
| AOTF Calibrate | `python -m monet caliaotf <Name>` | Calibrate AOTF frequency and power |
| Adjust | `python -m monet adjust <Name>` | Interactive laser alignment and adjustment |
| Set | `python -m monet set <Name>` | Set laser power from existing calibration |
| GUI | `python -m monet gui <Name>` | Launch the PyQt6 graphical interface |
| Serve | `python -m monet serve` | Start the database server |
| Migrate | `python -m monet migrate --source <xlsx> --db-path <db>` | Migrate Excel database to SQLite |
| Token | `python -m monet token add --scope write --label <holder>` | Manage server auth tokens (add/list/revoke/rotate) |

### Server options

```bash
# loopback by default; add a microscope name to enable the power API
python -m monet serve <MicroscopeName> --host 127.0.0.1 --port 8000 --db-path calibrations.db
```

Binding a non-loopback `--host` requires `PAINT_MONET_TOKENS`
(see [Authentication](#authentication)); otherwise the server refuses to start.

### Migration from Excel

If you have an existing Excel calibration database, migrate it to SQLite:

```bash
python -m monet migrate --source power_database.xlsx --db-path calibrations.db
```

This preserves all historical calibration dates and times.

## GUI

`python -m monet gui <MicroscopeName>` opens a PyQt6 window with four tabs:

- **Set Power** — closed-loop feedback control with live convergence plot, accessible-range readout, and direct attenuator / laser power controls.
- **Calibrate** — run 1D or 2D calibration protocols with progress and cancel.
- **Database** — browse calibration records and compute objective-transmission factors.
- **Adjust** — direct alignment controls (also reachable from inside Set Power).

### Embedding Monet in another Qt application

The full GUI (or any individual tab) can be embedded in any host PyQt6 application via the `monet.qt` module:

```python
from monet.qt import MonetWidget, SetPowerTab

# Pattern A — drop the whole 4-tab interface into a host window
widget = MonetWidget(show_toolbar=False)        # hide the microscope picker
widget.set_pc(my_calibration_protocol)          # inject an externally-built pc
widget.status_changed.connect(host.statusBar().showMessage)
host_layout.addWidget(widget)

# Pattern B — drop just one tab next to your own widgets
tab = SetPowerTab()
tab.set_pc(my_calibration_protocol)
tab.status.connect(host.statusBar().showMessage)
host_tabs.addTab(tab, 'Laser')
```

`MonetWidget` exposes:

- `set_microscope(name)`, `connect_microscope(name=None)`, `set_pc(pc)`, `shutdown()`
- Signals: `status_changed(str, int)`, `connected(object)`, `connect_error(str)`, `calibration_started()`, `calibration_finished()`
- `tab('set_power' | 'calibrate' | 'database' | 'adjust')` for direct access to an embedded tab
- Construction options: `show_toolbar`, `tabs=(...)`, `initial_microscope`

A runnable end-to-end demo is in [`examples/embed_monet.py`](examples/embed_monet.py).

## API Reference

When running in server mode, monet exposes these HTTP endpoints:

| Endpoint | Method | Scope | Description |
|---|---|---|---|
| `/calibrations` | POST | `write` | Save a new calibration record |
| `/calibrations/query` | POST | `read` | Query calibration records (supports filtering and time modes) |
| `/calibrations/delete` | POST | `write` | Delete calibration records matching a query |
| `/database/restart` | POST | `write` | Backup current database and prune to latest entries |
| `/factors` | POST | `write` | Save/update an objective-transmission factor |
| `/factors/query` | POST | `read` | Query objective-transmission factors |
| `/power/set` | POST | `write` | Set a per-laser target power (clamped to the safety ceiling); returns measured power. Requires `serve <Name>` |
| `/power` | GET | `read` | Read back measured/predicted power. Requires `serve <Name>` |
| `/laser/set` | POST | `write` | Enable/disable one laser's emission. Requires `serve <Name>` |
| `/laser/off` | POST | `write` | Disable ALL lasers (fail-safe, A10/C21). Requires `serve <Name>` |
| `/laser` | GET | `read` | Per-laser enabled state + current laser. Requires `serve <Name>` |
| `/dashboard/` | GET | public | Browser dashboard HTML shell (public so the login UI loads) |
| `/dashboard/api/*` | GET/POST | `read` | Dashboard data (bearer token via the page's login) |
| `/auth/whoami` | GET | `read` | Report the caller's token `(label, scope)` — used by `monet auth test` and the dashboard login |
| `/health` | GET | public | Health check |

Scopes are enforced only when `PAINT_MONET_TOKENS` is set; see [Authentication](#authentication).

## Configuration

### Per-machine settings (`.env`)

monet reads its per-machine settings from environment variables, loaded from a
gitignored **`.env`** in the package root at import (via `python-dotenv`,
`override=False` — an already-exported variable or a systemd `EnvironmentFile`
still wins). Copy [`.env.template`](.env.template) to `.env` and fill in:

| Variable | Purpose |
|---|---|
| `MONET_CONFIG_PATHS` | `os.pathsep`-separated list of `configs.yaml` paths (first that exists wins) |
| `MONET_PROTOCOL_PATHS` | same, for `protocols.yaml` |
| `PAINT_MONET_AUTH` | auth toggle: `off` \| `on` \| `auto` (default `auto`) |
| `PAINT_MONET_TOKEN` | client bearer token (a `write` token; see [Authentication](#authentication)) |
| `PAINT_MONET_TOKENS` | server token→scope→label map (on the `serve` host) |

> **Deprecation:** the config/protocol paths used to live in `env.yaml`
> (`config_paths` / `protocol_paths`). That file is still read as a fallback but
> emits a `DeprecationWarning`; migrate to `MONET_CONFIG_PATHS` /
> `MONET_PROTOCOL_PATHS` in `.env`.

### Microscope configs

Microscope configurations are defined in YAML files referenced by `MONET_CONFIG_PATHS` (or, deprecated, `env.yaml`). Each config specifies:

- `database` — file path (`.xlsx`) or server URL (`http://...`)
- `index` — microscope name, wavelength, laser power
- `powermeter` — classpath and init kwargs
- `attenuation` — classpath and init kwargs
- `analysis` — classpath and init kwargs (curve fitting parameters)
- `lasers` — per-wavelength laser definitions (for 2D protocols)
- `beampath` — filter wheel and shutter definitions
- `secondary_attenuator` — *optional* second, discrete attenuator (e.g. a
  Thorlabs FW102C filter wheel) alongside the primary one. `mode: fixed`
  parks it at `default_position` (the primary calibration, taken with that
  filter in the beam, applies); `mode: switchable` lets you change position
  at run time, with a **separate calibration per position** stored under a
  name sub-label (e.g. `Voyager | ND1`). Omit the key entirely for rigs
  without one. See the commented block in `docs/examples/configs.yaml`.

See `monet/__init__.py` for example configurations.

### Available hardware drivers

| Kind | Classes |
|---|---|
| Lasers (`monet.laser`) | `TestLaser`, `MPBVFL`, `Toptica`, `Cobolt`, `Cobolt_OEM`, `LaserQuantum` |
| Attenuators (`monet.attenuation`) | `TestAttenuator`, `KinesisAttenuator`, `AAAOTFAttenuator`, `NIdaqmxAOAttenuator`, `FW102CFilterWheel` (secondary) |
| Power meters (`monet.powermeter`) | `TestPowerMeter`, `ThorlabsPowerMeter` |
| Beam-path devices (`monet.beampath`) | `TestShutter`, `NikonShutter`, `NikonFilterWheel`, `NikonNosepiece` |

`Test*` classes are simulation-only — no hardware or SDK required.

For a copy-paste catalogue of **every** driver above with its exact
`init_kwargs` (and the optional `secondary_attenuator` / FW102C block), see
[`docs/examples/hardware_reference.yaml`](docs/examples/hardware_reference.yaml).
Runnable example machines are in
[`docs/examples/configs.yaml`](docs/examples/configs.yaml).

## Architecture

```
monet/
├── __init__.py        # Configuration loading, constants
├── __main__.py        # CLI entry point (calibrate, set, adjust, gui, serve, migrate)
├── calibrate.py       # CalibrationProtocol1D / 2D
├── analysis.py        # Curve fitting (sinusoidal, linear, polynomial, point)
├── control.py         # IlluminationControl / IlluminationLaserControl + run_power_feedback
├── io.py              # Database I/O with Excel/HTTP dispatch
├── cache.py           # Local SQLite mirror + offline outbox for HTTP mode
├── server.py          # FastAPI database server
├── dashboard.py       # /dashboard HTML view served by the FastAPI app
├── models.py          # SQLAlchemy models
├── schemas.py         # Pydantic request/response schemas
├── migrate.py         # Excel → SQLite migration
├── laser.py           # Laser drivers (Toptica, MPBVFL, Cobolt, LaserQuantum, Test)
├── attenuation.py     # Attenuator drivers (Kinesis, AAAOTF, NIdaqmxAO, Test)
├── powermeter.py      # Power-meter drivers (Thorlabs, Test)
├── beampath.py        # Beam path control (filter wheels, shutters)
├── aotf_cali.py       # AOTF frequency/power calibration
├── gui.py             # PyQt6 widget + MonetWidget container + MonetMainWindow
├── qt.py              # Public Qt-level API for embedding
├── util.py            # Dynamic class loading + MicroManager comment writer
└── tests/             # pytest suite (uses Test* hardware)
```

## Testing

```bash
# Run all tests
pytest

# Run a specific test file
pytest monet/tests/test_server.py -v

# Run with coverage report
pytest --cov=monet
```

Tests use `unittest.TestCase` with pytest as the runner. Hardware is simulated via `TestPowerMeter`, `TestAttenuator`, and `TestLaser` classes. Server tests use FastAPI's `TestClient` for in-process testing without a running server. The GUI smoke test (`test_gui_widget.py`) auto-skips when PyQt6 is not installed.

## License

BSD 2-Clause. See [LICENSE.md](LICENSE.md) for details.
