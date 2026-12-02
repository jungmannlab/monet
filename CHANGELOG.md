# Changelog

All notable changes to **monet** are documented here.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/)
and this project adheres to [Semantic Versioning](https://semver.org/). The
version is derived from git tags via setuptools-scm, so cutting a release means:
move the `[Unreleased]` notes into a new `[x.y.z]` section dated today, then
`git tag vx.y.z && git push --tags`.

## [Unreleased]

## [0.7.17] - 2026-12-02

### Added
- **Optional second attenuator (Thorlabs FW102C/FW212C filter wheel).** A
  discrete, serial filter wheel can now sit in the beam alongside the primary
  attenuator, configured via an optional `secondary_attenuator` config section
  (rigs without one are unaffected). Two modes: `fixed` parks it at a default
  position (the existing calibration applies); `switchable` lets you change
  position at run time, with a **separate calibration per position** stored
  under a microscope-name sub-label (e.g. `Voyager | ND1`) — so no database
  schema change. Manual switching via the GUI Adjust tab and the `filter`
  command in the CLI adjust shell; `CalibrationProtocol2D.run_protocol_all_positions()`
  calibrates every position. Switching to an as-yet-uncalibrated position fails
  closed (leaves the instrument uncalibrated rather than applying the wrong
  calibration). The default-position move is gated on `auto_home`, so `serve`
  does not actuate at startup.
- **`docs/examples/hardware_reference.yaml`.** A copy-paste catalogue of every
  supported driver (power meters, attenuators, analyzers, lasers, beam-path
  devices, and the FW102C second attenuator) with its exact `init_kwargs`. A
  new `test_hardware_reference` drift guard keeps it complete and accurate.

### Fixed
- **Sinusoidal calibration inverts on a downward flank.** A half-wave-plate
  calibration whose operating range covers a *descending* flank (power
  decreasing with increasing angle) now inverts to an in-range angle instead of
  an out-of-range one a period away: the inverse considers both sine branches
  and returns whichever lands in `[min, max]` (preferring the rising flank when
  both do, so upward calibrations are unchanged).
- **Kinesis rotation-mount angles wrap into `[0, 360)`.** A control value the
  calibration inverse legitimately produces just below the range (e.g. `-4°`,
  or a user-configured `min < 0`) now maps to the mechanically identical `356°`
  instead of being rejected by the stage. Covers both the power-set and
  calibration-sweep paths.

## [0.7.16] - 2026-11-27

### Fixed
- **Set Power model plot follows the selected laser.** Switching the laser in
  the Set Power tab now switches the instrument's active laser (emission-safe —
  auto-enable is forced off across the switch), so the model-power curve, range
  label and power slider update immediately instead of only after a power was
  set. The plot's power axis is explicitly the **sample plane** (the curve is
  projected by the objective transmission factor), now labelled as such.
- **Measure / feedback read-outs say "projected" when the meter is in the BFP.**
  A back-focal-plane reading reported in the sample plane is a *projection*
  (raw × T_obj), not a direct measurement — the status now reads "Projected
  sample-plane power: … (= measured … in BFP × T_obj=…)" (and "Target → projected
  …" for a feedback run), keeping the raw reading and factor in brackets.
- **Auto-tuner now converges in ~3 steps instead of ~25.** The fixed-laser
  feedback loop is *multiplicative* (`corrected = target·(1 + Kp·e + Ki·∫e)`),
  so the integral term is what corrects the plant/calibration gain error; a
  large Kp just adds a slow (~0.9) closed-loop pole. `autotune_pi_gains` derived
  a proportional-heavy pair (`Kp = 0.35/g`, `Ki = 0.4·Kp`), which crawled to
  the target over ~20–30 corrections. It now derives an **integral-led** pair
  (`Ki ≈ 0.8/g`, `Kp ≈ 0.1/g`) that places the closed-loop poles at 0.37 / −0.27
  for any plant gain, reaching 1% in ~3 steps and staying robust to a ±30% error
  in the measured gain (verified by simulation and against the real loop).

## [0.7.15] - 2026-11-26

### Changed
- **Standalone Windows build no longer ships a custom `.exe` (Apex One
  quarantine fix, part 2).** 0.7.14 removed pip's `Scripts\monet.exe`; the
  one-click installer still shipped a PyInstaller **`monet-gui.exe`** bootloader,
  which Apex One's TrendX engine also false-positived as `Troj.Win32.TRX.*` and
  quarantined. The standalone build is now assembled by
  `packaging/build-embedded.ps1` from the **python.org embeddable CPython** plus
  a real `pip install .[gui,hardware,setup]`; the GUI launches via the bundle's
  **`pythonw.exe monet_gui.py`**. The only executables shipped are
  `python.exe` / `pythonw.exe` (Authenticode-signed by the PSF) and vendor DLLs
  — no custom unsigned PE. The PyInstaller spec is removed.
- **`default_env_path` honours `MONET_HOME` on the (non-frozen) embeddable
  build.** It previously keyed only on `sys.frozen` (PyInstaller-only), so the
  embeddable build — not frozen, but with `MONET_HOME` set by its launcher —
  would have written `.env` beside the package where monet never finds it.

### Added
- **Optional Authenticode signing in the Windows release CI.** When the
  `WINDOWS_CODESIGN_PFX_B64` / `WINDOWS_CODESIGN_PASSWORD` secrets are set, the
  release workflow signs `Monet-Setup-<ver>.exe`; absent, the build is unchanged.

## [0.7.14] - 2026-11-26

### Changed
- **No console-script `.exe` is installed (Apex One quarantine fix).** pip
  renders console entry points as small, unsigned launcher `.exe` stubs in
  `Scripts\` on Windows; Trend Micro Apex One's TrendX machine-learning engine
  false-positives them as `Troj.Win32.TRX.*` and quarantines `Scripts\monet.exe`
  on install, silently breaking it. The `[project.scripts]` entry points are
  removed; every one has an equivalent module form that runs the same code with
  no executable to flag: `python -m monet`, `python -m monet.admin.cli`,
  `python -m monet.admin.qt`. `deploy/monet.cmd` (a non-PE batch wrapper)
  restores the bare `monet` command on Windows. The systemd unit
  (`deploy/monet.service`) and the standalone PyInstaller installer
  (`monet-gui.exe`) are updated/unaffected accordingly.

## [0.7.13] - 2026-11-26

### Fixed
- **Closed-loop PI auto-suggester no longer drives Ki to zero.**
  `suggest_pi_gains` hard-tied `Ki = 0.2·Kp` and lowered Kp on every slow or
  non-converged run, so it shrank both gains together and removed the integral
  action that eliminates steady-state offset — the loop then crept ever more
  slowly toward a target it could never reach (e.g. "set 18.3 mW, settle at
  ~17.2 with Ki=0"). Kp and Ki are now tuned independently: a persistent
  same-sign offset (`stalled`) *raises* Ki and leaves Kp; oscillation / slow
  decay scales Kp toward the target decay and leaves Ki as set.

### Added
- **Active PI auto-tuner (`autotune_pi_gains` + "Auto-tune" button).** Instead
  of inferring gains from one past run, it runs a deliberate open-loop step
  test around the target, measures the local plant gain `g = d(measured)/
  d(setpoint)`, and derives `Kp = target-decay / g` and a non-zero `Ki`
  directly, then confirms with a short feedback run. Exposed in the Set Power
  tab's PI panel (fixed-laser mode, needs a power meter).
- **PI gains persist across sessions.** Kp, Ki and max-iterations are saved
  per microscope to `~/.monet/hardware_state.json` and restored on connect, so
  a tuned loop survives a restart instead of resetting to defaults.

## [0.7.12] - 2026-11-24

### Added
- **Laser-power slider next to the Set Power plot.** A vertical slider between
  the controls and the model plot sets the laser power, with tick marks at the
  calibrated preset levels. It snaps to those presets in combined / fixed-laser
  mode and is continuous in fixed-attenuator mode. Dragging previews the plot
  live; the laser power is applied to the hardware on release. The model plot
  follows the slider — for a between-presets (continuous) laser power it
  interpolates the two neighbouring preset curves so the shown curve matches.

## [0.7.11] - 2026-11-24

### Changed
- **Set Power model plot is now interactive and placed to the right.** The
  plot sits to the right of the Power-adjustment box at ~half width (instead of
  stretching the full width below it). The current operating point is labelled
  with its power; hovering reads the modeled power at the attenuator angle
  under the cursor; and left-clicking the plot sets that modeled power (fills
  the target-power box and runs Set). The curve it reads off is the pinned one
  when a one-point pin is active, else the base model.

## [0.7.10] - 2026-11-24

### Fixed
- **Windows install no longer fails with "CreateProcess failed; code 2".**
  v0.7.9 embedded the app icon into `monet-gui.exe`; a custom icon resource on
  an unsigned PyInstaller bootloader is a known antivirus false-positive nudge,
  and Defender silently removed the freshly-installed exe (so the installer's
  "launch now" and the shortcuts hit a missing file). The exe no longer carries
  an embedded icon; the Start-menu / desktop shortcuts now take their icon from
  a standalone `monet.ico` the installer lays down, and the running window /
  taskbar icon still loads from the bundled icon via `app_icon()`.

## [0.7.9] - 2026-11-24

### Changed
- **Combined mode keeps 15% headroom.** When setting power in "combined"
  (laser power + attenuator) mode, the chosen laser-power level now leaves
  ≥15% below its reachable maximum (was 5%), so the usual workflow — coarse-set
  via combined, then switch to fixed-laser feedback — can still raise the power
  without the attenuator already sitting on its ceiling.
- **Pin calibration is now an expert-only control** (shown with the other
  expert controls), and the Set Power model plot overlays the pinned
  calibration as a dashed curve when a one-point pin is active.

### Fixed
- **App icon now appears in the Windows build.** The PyInstaller bundle now
  collects `monet/icons/monet.ico` (so the GUI window/taskbar icon loads via
  `sys._MEIPASS` when frozen) and embeds it in `monet-gui.exe`; the Inno Setup
  installer sets its own icon and the Start-menu / desktop shortcut icons.
- **Set Power model plot now refreshes on every hardware change** — direct
  attenuator set/home and hardware-state refresh now redraw the plot (laser
  power / mode / power-meter changes already did), so the operating-point
  marker and curve stay in sync.

## [0.7.8] - 2026-11-24

### Added
- **App icon.** A single-line logo in the Picasso-suite style (`#231f20`
  line-art on a white rounded tile) — the sinusoidal attenuation/power curve
  monet calibrates (also an imager strand / photon wave) rising into a
  radiating light spot (an emitting fluorophore / laser), a sibling of
  Picasso's DNA-helix mark. Vector source and a cross-platform build script
  live in
  `release/logos/` (`monet-logo-square.svg`, `make_monet_icon.py`, which emits
  `monet.ico`, `monet-logo.png`, and `monet.icns` where `iconutil` is
  available). The GUI window and taskbar now use it (`monet/icons/monet.ico`,
  shipped as package data), and the README shows the logo.
- **Set Power tab: modeled power vs. attenuator-angle plot.** The tab now shows
  the calibrated model's beam power across the attenuator range (sample-plane
  projected) for the current laser / laser power, with the current operating
  point marked — updated whenever the laser, power, mode or power-meter
  position changes.
- **Suggest improved PI gains from a feedback run.** After a closed-loop run, a
  "Suggest from last run" button (and `control.suggest_pi_gains`) analyses the
  convergence trajectory and proposes Kp / Ki / max-iterations, which can be
  applied with one click. A max-iterations spin box was added to the PI panel.

### Changed
- **Faster closed-loop feedback.** The per-step settle is no longer a fixed 3 s
  and the redundant throwaway power-meter read was removed; the settle/averaging
  times are now `run_power_feedback` parameters (`settle_time`, `step_settle`,
  `read_settle`, `read_averaging`) with faster defaults. The attenuator's `set`
  already blocks until the move completes, so the extra margin was redundant.

### Fixed
- **Closing the feedback live-plot dialog aborts the run.** The PI loop polls
  the cancel flag, so closing the dialog now stops an in-flight run (guarded so
  a stale dialog can't cancel a newer run).

## [0.7.7] - 2026-11-24

### Fixed
- **"Regenerate plots" now rebuilds both the latest sample-plane and the
  latest back-focal-plane calibration**, instead of only whichever was most
  recent per laser/power. The database load used `"last combinations"`, which
  collapses a (device, wavelength, laser_power) to a single row and therefore
  dropped the other plane (`powermeter_type` is a column, not an index level).
  Regeneration now loads every stored row (`"all"`), splits by normalized
  power-meter plane, and regenerates each plane's latest calibration per
  laser/power into its own subfolder(s). The per-wavelength model-parameter
  plot (`<wl>nm.png`) is shared across planes, so the last plane written (BFP)
  wins.

## [0.7.6] - 2026-11-23

### Added
- **Regenerate calibration plots from the latest stored calibrations.** A new
  "Regenerate plots" button in the GUI calibration tab (and
  `CalibrationProtocol2D.regenerate_plots()`) re-saves the attenuation curves,
  power-measurement tables, model-parameter plots and device-history plots from
  the latest calibrations already in the database — no hardware and no
  re-measuring. The stored fit model is evaluated over the attenuator control
  range to reconstruct each table/curve, written into the same per-view
  subfolders a fresh run produces; the power-meter position recorded with each
  calibration decides the subfolder(s) and whether the sample-plane projection
  applies. This makes it possible to populate (or refresh) the
  power-measurement folders without running a new calibration.

### Changed
- **Saved calibration plots/tables are now grouped into per-view subfolders.**
  Instead of writing the attenuation curves (`<wl>nm_<power>mW.png`) and
  measured-value tables (`pwrmeasured_<wl>nm.png/.xlsx`) flat into the plot
  folder, each run now files them under `sample plane measurement`,
  `BFP measurement - raw`, or `BFP measurement - projected`. A sample-plane run
  fills only the sample subfolder with the direct values. A back-focal-plane
  run fills *both* `BFP measurement - raw` (the directly measured values) and
  `BFP measurement - projected` (the same values projected to the sample plane
  via the objective transmission factor), with the factor value shown in the
  plot title. The model-parameter plot (`<wl>nm.png`) and device-history plots
  stay at the top level, and stale-plot pruning now reaches into the
  subfolders.

## [0.7.5] - 2026-11-22

### Fixed
- **Auto-compute transmission factors from existing calibrations, regardless of
  date.** `compute_and_save_factor` (the Database tab's "Auto-compute") only
  paired calibrations recorded *today*, so a laser whose hardware is off — and
  thus can't be recalibrated today — never got a factor even with sample and BFP
  calibrations already in the database. It now pairs each plane's **latest**
  calibration (any date), making the whole transmission-factor calculation
  independent of the laser hardware (DB-only), consistent with the "Pair runs…"
  path. Works for the Excel and the HTTP server database. Unparseable dates are
  ignored (not treated as latest), the latest *time* within a day is used, and a
  cross-day pairing is logged for traceability; the physical-band / MAD /
  offset-bias safeguards still catch a mismatched pairing.

## [0.7.4] - 2026-11-22

### Fixed
- **Database inspection and transmission-factor tools now work with the laser
  hardware down.** Previously, if *every* laser's COM port was down the control
  refused to construct (`No lasers could be loaded`), so the whole GUI
  connection failed and the Database/Doctor tabs never opened — even though the
  calibration server was reachable and held the device's data. The control now
  constructs in a **degraded mode** when no laser loads: `curr_laser` is `None`,
  the database/factor tools (all DB-based) and the Doctor tab work, and only
  power-setting is disabled until a laser comes back. This is the server-backed
  "empty Database tab with hardware off" case.
- **An empty Database tab now says *why*** — "No calibrations found for
  '<device>'" vs "Could not read database: <error>" — instead of a bare
  "0 run(s)", since the underlying listing swallows load errors to an empty
  list.

## [0.7.3] - 2026-11-22

### Fixed
- **Transmission factor is now capped at 1.** The objective transmission is a
  loss (`P_sample / P_bfp`), so it is physical only for `0 < T ≤ 1`; monet now
  rejects any factor above unity (previously a generous `≤ 100` backstop let
  mildly-above-1 garbage through). The manual-override spin box is likewise
  bounded at 1.
- **No-signal (dark) planes are now dropped on *both* ends when pairing runs.**
  Previously only a dark **BFP** plane was caught (its ratio explodes `≫1`); a
  dark **sample** plane collapses the ratio to `~0`, which slipped through the
  bare `0 < T` check and was stored as `T ≈ 0` — then `newpwr / factor` drove
  the laser to the rails. The physical band is now `1e-6 < T ≤ 1`, so a dark
  sample plane is rejected too. This is per-(wavelength, power): in a "Pair
  runs…" calibration where the chosen sample run has signal in some lasers but
  not others (e.g. a dark 642 but good 488/560), the dark wavelength is dropped
  and the good ones are kept — exactly the mixed-run case.
- **All configured lasers can be addressed, not just the ones that loaded.**
  A laser whose COM port was down this session is popped from the live config,
  which previously left the manual-factor dialog, the auto-compute button and
  the Doctor tab able to see only the one laser that connected (e.g. 405). The
  originally-configured wavelengths are now preserved (`_configured_lasers`), so
  you can set *and compute* the transmission factor for every configured laser
  from its stored calibration regardless of whether its hardware is present.
- **Setup wizard no longer overflows the screen.** The "Microscope" step split
  its identity / power-meter / attenuator / curve-model / lasers / beam-path
  sections into tabs (growable tabs also scroll), and the Edit-configuration
  dialog scrolls its body, so neither grows taller than the display on a fresh
  single-computer setup.
- **A non-physical factor is never *applied*, not just never stored.** The band
  check previously guarded only the write/compute paths; a garbage factor
  persisted by an older monet (before the gate) still loaded and drove
  `newpwr / factor` wrong. `reload_factors` and the local-pair fallback now drop
  a non-physical stored factor on load (with a warning) and fall back to no
  sample-plane correction.

## [0.7.2] - 2026-11-22

### Added
- **Manual override for the objective transmission factor** — a "Set factor
  manually…" button in the GUI Database tab lets you enter `P_sample / P_bfp`
  for a wavelength by hand (any configured laser, even one whose hardware didn't
  load), bypassing auto-computation. It writes to the same projection store the
  power path reads and reloads the live control, so it takes effect immediately.

### Fixed
- **Non-physical transmission factors are no longer stored.** A dark/degenerate
  run in one plane (power-meter noise ~1e-13 W) paired with a normal run made
  `P_sample / P_bfp` explode to 1e6…1e14; monet stored that nonsense and applied
  it to power-setting. Both compute paths (`compute_and_save_factor` and the
  "Pair runs…" `compute_run_pair_factors`) now reject factors outside a generous
  physical band (0 < T ≤ 100) and log a clear warning naming the bad run, rather
  than storing them. For a **mixed calibration** the bad plane is filtered and
  the good data is kept: the "Pair runs…" path is already per-(wavelength,
  power), and auto-compute now drops individual dark/degenerate *power levels*
  before pooling, so one bad level no longer tips or rejects the whole
  wavelength. Use the manual override when auto-compute can't produce a sane
  value.
- **Auto-compute now reloads the live control** too (not just the Database-tab
  recompute/remove paths), so a freshly computed factor is applied without a
  reconnect.
- **Doctor tab reports every configured laser**, not only the ones whose
  hardware loaded this session; a laser that failed to open its COM port is
  shown with its stored factor and a `[laser not loaded]` note. `reload_factors`
  now loads factors for all configured wavelengths.

## [0.7.1] - 2026-11-21

### Fixed
- **Objective transmission factor is now applied when setting power after a
  recompute.** Setting a sample-plane power on a BFP-calibrated laser drove the
  *back-focal-plane* power to the requested value instead of `sample / T`, so
  the sample plane received `T ×` the request (e.g. "set 40 mW, measure ~32").
  Two causes: (1) the running control cached the per-laser transmission factors
  only at calibration-load time, so a factor computed afterwards in the Database
  tab never reached the live control — added `IlluminationLaserControl.reload_factors()`
  and call it when the Database tab recomputes/removes transmission pairs; and
  (2) a non-connection failure on `POST /factors` was silently dropped (so the
  projection factor the power path reads diverged from the pair store the
  Database tab shows and the loss survived restarts) — `io._save_factor_http`
  now caches the factor on any failure (and outboxes *transient* failures for
  retry; a permanent 4xx is cached but not queued, so it can't become a poison
  outbox entry), and `compute_run_pair_factors` logs a failed projection save
  at warning level.
- **Transmission factors computed on an older monet keep working after the
  upgrade without a recompute:** `reload_factors` falls back to the local
  factor-*pair* store (which survives on the same machine) for any laser the
  projection store is missing, recovering factors whose original `POST /factors`
  was dropped. A transient load failure no longer wipes a good factor cache.
- **Doctor tab now reports the loaded transmission factors** (per-laser
  calibration power-meter position and the in-effect factor), so this
  divergence is visible for support.

## [0.7.0] - 2026-11-11

### Added
- **Containerized deploy path for the DB-only calibration server** (`Dockerfile`
  + `.dockerignore` + `deploy/install-docker.sh` + a server-side `deploy/monet-admin`
  wrapper + a `docker-image.yml` CI workflow). Runs `monet serve` (no microscope)
  in a container — no host Python needed — reusing the **same** `/var/lib/monet`
  (DB) and `/etc/monet/monet.env` (tokens) layout as the systemd path, so a host
  can switch between the two. `install-docker.sh` is idempotent (re-run = upgrade),
  mints auth on first run, and the container reads the mounted token file via the
  new `MONET_ENV_FILE` env var so `docker kill --signal=HUP` live-reloads tokens.
  The CI `smoke` job builds + runs the image (bind `0.0.0.0`, mint a token, poll
  `/health`) and asserts the image reports a real `__version__` (not `unknown`);
  `publish` pushes `ghcr.io/jungmannlab/monet:<version>` on `v*` tags. The
  **instrument** server (`monet serve <Microscope>`) is intentionally not
  containerized — it stays on systemd/SSH. Mirrors picasso-registry's deploy path.
- **SSH admin console — `monet-admin-cli` / `monet-admin-gui`** (the new `[admin]`
  extra: PyQt6 + paramiko, both lazy-imported). An admin workstation (a laptop)
  drives the deployed container **over SSH** — status, tokens (list/add/rotate/
  revoke), logs, restart, upgrade — with **no local monet server or hardware**
  required (`pip install 'monet[admin]'` is the only install there). The console
  runs the server-side `monet-admin` wrapper, so monet adds **no network admin
  surface** (authority stays SSH access, ADR-001 / C18). Reachable standalone or
  from the app (**Setup ▸ Admin console (SSH)…**). The monet counterpart of
  `picasso-registry-admin-*`, so one laptop administers both services on the
  shared host. New `monet/admin/` package (`core`/`cli`/`qt`/`profile`) +
  `MONET_ENV_FILE` support in `monet._load_env_files`.

## [0.6.14] - 2026-11-04

### Added
- **Setup ▸ Update monet server (SSH)…** — upgrade the server (which runs on
  its own machine) to the latest release and restart its systemd service, over
  SSH, from the GUI. "Check for Updates" only updates the GUI itself; this
  re-runs the idempotent `setup-server.sh` and restarts `monet` **without**
  minting a new token (the rig keeps its own). Host/port prefill from the
  configured server URL; you supply SSH credentials. Backed by a new
  `remote_update_server()` that shares the install path's SSH connect / run /
  health-poll helpers.

## [0.6.13] - 2026-11-04

### Added
- Setup wizard ▸ **Connect to an existing server**: a *Mint a token over SSH*
  box that SSHes into the already-running server, runs `monet token add` for
  this rig, restarts the service and fills in the token — so onboarding a new
  rig against an existing server no longer needs a manual SSH session. The
  server host is taken from the URL.

### Changed
- Set Power tab: the laser **auto-off timer** now shows only in Expert view,
  grouped at the right edge of the laser row (right-aligned with the window). It
  stays visible while *armed* so the countdown and Cancel remain reachable even
  after leaving Expert view.

### Fixed
- Database tab (review follow-ups): in an *annotated* database a calibration row
  with a missing/unrecognized `powermeter_type` is now **skipped** rather than
  mislabelled BFP (so it can't be wrongly paired); a database with **no**
  `powermeter_type` column at all (migrated from Excel) is still treated as
  all-BFP so its calibrations appear.
- Automated SSH server install: the post-restart health check **polls** for the
  service to become active (up to ~15 s) instead of a single 2 s sample, so a
  slow-starting server isn't falsely reported as failed; the result is parsed
  from a marked line, robust to shell/stderr noise.
- Edit configuration dialog: clearing a driver field now actually **removes**
  that `init_kwarg` (it was being resurrected from the old value); a driver
  section the config lacks is shown **disabled** (previously, editing it was
  silently discarded on save). A finishing Set-Power worker no longer nulls the
  reference to a newer in-flight worker.

## [0.6.12] - 2026-11-04

### Fixed
- **Database tab now shows legacy / migrated calibrations.** It listed only
  calibrations annotated with a `powermeter_type` (bfp/sample) and returned
  nothing when that column was absent — so calibrations migrated from an old
  Excel database (which predate the annotation) were invisible in the GUI even
  though the server and web dashboard had them. Such calibrations are now
  treated as **BFP** (the historical single-meter position) so they appear and
  can be paired.
- Code-review follow-ups: a second Set-Power hardware action (e.g. the auto-off
  timer firing mid-operation) can no longer drop a still-running worker thread;
  the automated SSH server install now **verifies the service actually came up**
  after `systemctl restart` (a restart that exits 0 then crash-loops is reported
  as a failure, not success); and the sudo-failure hint is locale-independent
  (shown on any sudo-command failure instead of matching English error text).

### Changed
- **Setup ▸ Edit configuration…** pre-selects the microscope the GUI is
  connected to (falling back to the `.env` default).

## [0.6.11] - 2026-11-04

### Fixed
- **Edit configuration dialog no longer corrupts entries** (code-review fixes):
  it no longer adds a default driver section for a section the config didn't
  have, preserves driver `init_kwargs` the form doesn't model (unchanged
  driver), and validates all protocol power inputs *before* writing — so a typo
  can't leave configs.yaml written while the status says "Save failed".
- **Laser auto-off timer** is cancelled when the microscope disconnects, and no
  longer claims "lasers off" at the deadline when nothing is connected.

### Added
- Setup wizard SSH install: an optional **sudo password** field (defaults to the
  SSH login password) — so a key-based login with a password-protected sudo can
  complete the automated server install.

### Added
- **Setup ▸ Edit configuration…** — an editable dialog to change a microscope's
  saved config (database, index, and the power-meter / attenuator / curve-model
  drivers) and its protocol's per-laser power set-points, loaded from the saved
  values. Lasers, beam-path devices and any unrecognized drivers are preserved
  as-is (structural changes still go through the wizard); writes back to
  configs.yaml / protocols.yaml with backups.

## [0.6.9] - 2026-11-04

### Added
- Set Power tab: **auto-off timer** — arm a countdown (default 8 h) after which
  every laser is switched off automatically, so lasers aren't left on overnight.
- Help menu: **Server tokens (mint / rotate / revoke)…** — copy-paste SSH
  commands to manage tokens on the server (e.g. mint a read token for the web
  dashboard, a write token for a rig), prefilled with the configured server.

### Fixed
- Setup wizard: picking an **existing microscope** when a server is configured
  now **re-points its `database` to the server** if it still pointed at a local
  `.xlsx` — so after migrating that file to the server, the GUI reads the
  migrated calibrations from the server instead of a stale/absent local file
  (which is why the Database tab showed nothing). `repoint_microscope_to_server`
  also now reads the entry from the configs file, so it works on a microscope
  the wizard just wrote this session.

## [0.6.8] - 2026-11-04

### Added
- Setup wizard, Microscope page: **pick an existing entry** from the shared
  `configs.yaml` by name (a dropdown alongside "author a new entry"). Choosing
  one makes it this rig's default microscope without re-authoring it or its
  protocol — useful when the lab's microscopes are already defined centrally.

### Changed
- Packaging: declare the license as the SPDX string `BSD-2-Clause` with
  `license-files = ["LICENSE.md"]` and drop the deprecated `License ::`
  classifier (requires `setuptools>=77`). Clears the `project.license`
  TOML-table and license-classifier deprecation warnings seen when installing
  monet on the server.

## [0.6.7] - 2026-11-04

### Added
- GUI setup wizard: **show/hide (eye) toggle** on the password fields (SSH
  password, server tokens) so you can check what you typed.

### Fixed
- **Automated SSH server install works under sudo-rs.** The install passed the
  setup script's configuration as `sudo GIT_REF=… MONET_HOST=… bash …`, but
  sudo-rs (the Rust sudo default on recent Ubuntu) doesn't accept setting
  environment variables on the sudo command line, so the install would fail
  right after sudo authenticated. The variables are now passed via `env`
  (`sudo -S env GIT_REF=… bash …`), which is portable across sudo and sudo-rs.
- **No more "Failed to load Python DLL" on first launch.** The Windows build is
  now a PyInstaller **onedir** bundle (a folder the installer lays down) instead
  of a onefile exe. A onefile exe unpacked the whole ~270 MB bundle to
  `%TEMP%\_MEIxxxx` on every launch and loaded `python3xx.dll` from there, which
  antivirus scanning could race and fail; onedir has no per-launch extraction,
  so it fixes that and starts faster. The portable download is now a zip of the
  folder (`monet-gui-portable-<version>.zip`).

## [0.6.6] - 2026-11-04

### Fixed
- **Automated SSH server install now authenticates sudo.** The wizard's "set up
  a new server over SSH" ran its install commands with `sudo` over a
  non-interactive exec channel and never fed the password, so it failed with
  "sudo: Authentication failed" even though the SSH login itself succeeded. It
  now runs each command under `sudo -S` and feeds the password on stdin
  (defaulting to the SSH login password; `sudo_password` can override it, or
  give the user passwordless sudo). `-p ''` is avoided for sudo-rs
  compatibility, and a failed-sudo error now explains the fix. SSH login also
  forces password auth when a password is given (no key), so paramiko can't
  exhaust the server's `MaxAuthTries` on agent keys and fail before trying the
  password.

## [0.6.5] - 2026-11-04

### Fixed
- **Installer bundles paramiko (the `[setup]` extra).** The setup wizard's
  automated SSH server install failed on the installed build with "needs
  paramiko: pip install 'monet[setup]'" because the frozen exe was built from
  `[gui,hardware]` only. The release build now installs `[gui,hardware,setup]`
  and the PyInstaller spec bundles paramiko, so the SSH install works with no
  separate pip step; `--selfcheck` verifies it's present.

## [0.6.4] - 2026-11-04

### Added
- **Excel → server migration in the GUI.** A new **Setup ▸ Migrate Excel
  database → server…** dialog uploads an existing Excel calibration database
  to a monet server, with a **Preview** (dry-run) that reports how many records
  are new vs. already present, a progress bar, and an optional "re-point this
  microscope at the server" step. It safely **merges** into a server that
  already holds data — rows with the same microscope/wavelength/power/date/time
  are skipped. The setup wizard gains a matching optional **"Import existing
  data"** step to seed a freshly stood-up server. Both reuse the existing
  `monet migrate` engine (now with a progress callback and a `dry_run`
  preview); init-populating a fresh server no longer prints a spurious
  "may create duplicates" warning.

### Fixed
- **Windows installer now bundles the hardware SDKs.** The frozen build was
  `[gui]`-only, so connecting a real rig raised `ModuleNotFoundError` for the
  driver's vendor SDK (e.g. `msl` for the Thorlabs `KinesisAttenuator`). The
  build now installs the `[hardware]` extra and the PyInstaller spec collects
  each SDK's submodules (msl-equipment, pyvisa, nidaqmx, pycobolt,
  python-microscope, pycromanager, ThorlabsPM100), so a rig can connect with no
  separate Python install. Vendor DLLs/runtimes (Thorlabs Kinesis, NI-DAQmx,
  Micro-Manager) still have to be installed on the acquisition PC. `--selfcheck`
  now also verifies the core SDKs import, to catch an incomplete bundle at
  release time.
- GUI **Help ▸ Check for Updates…**: when a newer release is found, the
  download URL is now a clickable link (the update, update-error, and About
  dialogs all follow their links to the browser).
- **GUI no longer crashes on connect.** Binding a connection called `set_pc`
  on every tab, but the new Doctor tab didn't implement it, so a successful
  connect raised and PyQt6 aborted the process with no message. The Doctor tab
  now implements `set_pc`, each tab is isolated during bind, and a global
  `sys.excepthook` turns any unhandled GUI error into a logged, visible dialog
  instead of a silent abort.
- **"Connecting to <rig>…" is shown again.** The Doctor tab's background
  server check was posting to the shared status bar and overwriting the connect
  status; it now reports only in its own view.
- **Connecting is responsive when the power meter is absent.** The power meter
  is now opened in the background *after* the GUI comes up, instead of on the
  connect's critical path — so an absent meter (whose vendor driver blocks on a
  hardware scan) no longer delays the whole connect. The power-dependent
  controls grey out / enable when the probe resolves. The deferred probe no
  longer logs a spurious "PowerMeter not available" warning during its pending
  window, and always resolves (never leaves the GUI stuck on "checking…").
- Connect/robustness hardening (code-review follow-ups): re-entrant connects
  can't drop a running worker thread; a shared base `Tab` class makes the
  tab/connection contract structural; the Doctor tab probes the server lazily
  (first view) instead of on every launch; the log-file path has one source of
  truth; and the Windows selfcheck won't let an unpinned SDK (pycobolt) block a
  release.

### Changed
- License copyright line now spans **2022-2026** (was 2022), in `LICENSE.md`
  (the installer's license page + GUI Help ▸ License).

## [0.6.3] - 2026-11-03

### Fixed
- License/author name: the copyright line now reads **Heinrich Grabmayr** (was
  truncated to "Heinrich"), so the Windows installer's license page and the
  GUI's **Help ▸ License** show the full author name.

## [0.6.2] - 2026-11-03

### Added
- **One-click Windows installer.** Each release now ships
  `Monet-Setup-<version>.exe` (Inno Setup, `packaging/monet-gui.iss`) alongside
  the portable `monet-gui.exe`. It installs Monet per-user (no admin), creating
  a **Monet GUI** Start-menu shortcut, an Add/Remove-Programs entry, and an
  uninstaller — so the GUI is actually installed rather than run from the
  Downloads folder. The release workflow builds and attaches both.
- **Default microscope in `.env` (`MONET_MICROSCOPE`).** The setup wizard records
  the microscope it authors, and the GUI connects to it when launched without a
  `<Name>` argument (e.g. from the installed Start-menu shortcut). A command-line
  name still overrides it. Exposed as `monet.DEFAULT_MICROSCOPE`.
- **GUI Doctor tab.** A read-only diagnostics tab showing where monet reads its
  configuration (`.env`, `configs.yaml`/`protocols.yaml`, log file, user data
  dir, version) and a threaded re-check of calibration-server reachability +
  authentication — the first stop when a rig misbehaves.
- **GUI Help menu.** **Check for Updates…** compares the running version against
  the latest GitHub release (`monet/updates.py`); plus **License** and **About**
  (version, author, copyright) entries.

## [0.6.1] - 2026-11-02

### Added
- GUI Set Power tab: an **"All lasers ON"** button next to the existing "All
  lasers OFF", switching every configured laser on at once.

### Fixed
- GUI Set Power tab: on connect the direct **"Power (mW)"** field now shows the
  laser's *live* current power (e.g. a ~10 mW idle floor) instead of being
  overwritten by a stale saved set-point (often 0). The saved settings are
  still applied first as a fallback for when the live read is unavailable.
- GUI Set Power tab: the per-laser **switch ON/OFF** button is re-synced to the
  hardware when a calibration run finishes, so it no longer keeps showing the
  selected laser as "on" after a run has switched every laser off.

### Changed
- CI: bumped the GitHub Actions to their Node-24 majors (`actions/checkout@v5`,
  `actions/setup-python@v6`, `actions/upload-artifact@v6`,
  `softprops/action-gh-release@v3`), clearing the Node 20 deprecation warnings.
  The hosted unit-test matrix now also exercises Python 3.13 and 3.14 (with
  `fail-fast: false` so a new-CPython leg can't cancel the supported 3.11/3.12
  legs); these two legs are exploratory and not yet required status checks.

## [0.6.0] - 2026-11-02

### Added
- **Upgrade a single-computer lab to a server (migrate database over HTTP).**
  `monet migrate --source x.xlsx --url http://host:8000` uploads a local Excel
  calibration database to a running server over the HTTP API — preserving every
  record's original date/time (the `POST /calibrations` schema gained optional
  `calibration_date`/`calibration_time`) and skipping records already present so
  it is safe to re-run — for the case where the server's SQLite file isn't on
  the local filesystem. On top of it, `monet setup` detects microscopes still on
  a local database file and offers a guided upgrade: connect to / stand up a
  server, migrate each local database to it, re-point each microscope's
  `database` to the server URL, then add the new microscope — no history lost.
- **Guided onboarding wizard (`monet setup`) + GUI first-run wizard.** A new
  headless engine (`monet/setup_core.py`) orchestrates the existing primitives
  so onboarding an acquisition machine is a single guided flow instead of a
  hand-edited `.env` + `configs.yaml`. It connects to an existing calibration
  server (URL + token, verified via `io.check_server_auth`) or stands up a new
  one — automatically over SSH (`remote_install_server`, needs the new optional
  `[setup]` extra = `paramiko`) with a guided-manual fallback
  (`guided_server_instructions`) — wires up the central config/protocol folder
  (optionally scaffolding the `docs/examples` templates), interactively authors
  a microscope `configs.yaml` entry from a driver registry (`DRIVERS`, with
  best-effort device enumeration), verifies the hardware without actuating power
  (`test_microscope`), and writes the per-machine `.env` at `0600`. Two
  surfaces share the engine: the `monet setup` CLI (`monet/setup_cli.py`) and a
  PyQt6 `QWizard` (`monet/setup_wizard_qt.py`) that `python -m monet gui`
  auto-opens on first run (no `.env` and only built-in configs) and re-opens via
  the new **Setup** menu.
- **Wizard authors `protocols.yaml`, with Micro-Manager `.cfg` preset
  pick-lists.** The wizard now also builds a multi-laser calibration sweep
  (laser sequence / power set-points / beam-path) in both surfaces. A
  dependency-free `.cfg` parser (`setup_core.parse_mm_config`, needs neither
  Micro-Manager running nor `pycromanager`) scrapes config groups → preset
  names and the Core shutter, so the protocol's `beampath` presets are chosen
  from what Micro-Manager actually has instead of typed free-hand — closing the
  `Position '…' not available` footgun. The GUI microscope page also gained
  laser / beam-path authoring to feed the protocol.
- **Single-computer (no-server) mode + collision-safe config append.** The
  server step now offers a third option — *single computer: a local database
  file, no server* — which points the microscope's `database` at a local
  `.xlsx` (no server/token/port). Onboarding another rig into a shared
  `configs.yaml` / `protocols.yaml` already appended; the wizard now also shows
  what the file already holds and confirms before overwriting a same-named
  entry (`setup_core.existing_entry_names`).
- **Standalone Windows GUI installer + release pipeline.** A PyInstaller build
  (`packaging/monet-gui.spec` + `packaging/monet_gui.py`) produces a single
  `monet-gui.exe` so a lab Windows acquisition PC can run the GUI (and the
  first-run setup wizard) without a Python/conda install. A new tag-triggered
  CI workflow (`.github/workflows/release-windows.yml`) builds the exe on every
  `v*` tag, runs a headless `--selfcheck` to verify the bundle is complete, and
  attaches it to that tag's GitHub Release. The frozen build persists its
  `.env`/logs under a per-user dir (`setup_core.user_config_dir`,
  `MONET_HOME`/`MONET_LOG_DIR`) instead of the ephemeral PyInstaller temp dir.

### Fixed
- **Log rotation on Windows no longer crashes with `PermissionError: [WinError
  32] … used by another process` (`monet.log` → `monet.log.1`).** Running
  `python -m monet …` opened two `RotatingFileHandler`s on the same `monet.log`
  — one at package import (`monet/__init__.py`) and a second, redundant one from
  `monet/__main__.py`. With both handles held open, the rollover `os.rename`
  failed on Windows (POSIX tolerates renaming an open file). `config_logger()`
  is now idempotent — it skips attaching a second rotating handler for a path
  already configured — and `__main__` delegates to it instead of opening its own
  handle. The same guard was applied to the test logger (`calipower.log`).

### Changed
- Python baseline raised 3.10 → 3.11 (`requires-python`, black `target-version`, classifier, CI matrix).

## [0.5.2] - 2026-10-05

### Fixed
- **Calibrating a new power level no longer aborts with a bare `KeyError`
  (GUI "Error: 10").** The `laserpower` setter indexed the per-power analyzer
  dict while the instrument still counted as calibrated from previously stored
  rows, so a calibration run that added a power level (or whose stored row was
  model-incompatible) crashed at the first power set. The setter now degrades
  to uncalibrated with a warning and restores symmetrically: selecting a power
  with a loaded calibration makes the instrument calibrated again (rows saved
  during the current session become visible after the calibration database is
  reloaded, which a calibration run does on completion). On the degraded path
  a fresh analyzer is installed so a subsequent 1D calibration cannot refit —
  and thereby corrupt — another power's stored analyzer in place. The GUI
  power-set handlers and the CLI shell now report the uncalibrated state
  instead of plain success, and the GUI refreshes the power-range display.

## [0.5.1] - 2026-10-05

### Changed
- **Combined-mode set-power picks the lowest adequate laser-power level.** The
  2-D ``power`` setter now always selects the lowest calibrated level whose
  (95 %) max reaches the target, instead of only switching level when the
  target left the *current* level's range. A low set-point requested right
  after a high one is therefore served near the gentle top of a low-power
  curve, not on the steep, error-amplifying trough of the high-power one — the
  main driver of the residual low-power set-power error seen in the pin_check
  rig test.

### Added
- **`docs/diagnostics/suggest_levels.py`** — proposes a set of laser-power
  levels to calibrate (geometric from a ``--floor-frac`` of each laser's
  ``--laser-max`` up to the max) so common set-points land near a curve's
  gentle top; reads current levels/sample-tops from the calibration DB, does
  not move hardware.
- **Reproducibility probe `pin_check` experiment** — replicates the GUI
  pin→set→measure and quantifies how much (and where) the one-point pin reduces
  open-loop set-power deviation, logging deviation as % of target *and* % of
  full scale, the pinned getter vs the meter, and the laser-power level used
  per target (so a residual is attributable to trough inflation, a level
  switch, or a getter gap).

### Fixed
- **Pin calibration now applies in every power mode and range** (code review).
  The one-point pin previously only affected combined-mode set/read, so
  fixed-laser / fixed-attenuator set-power and `predict_power_fixed_attenuator`
  silently ignored it while the power getter reported corrected values, and
  `accessible_power_range` / the GUI range label / the combined-mode clamp used
  the unpinned ranges. The pin factor is now folded into all set-power paths and
  into the stored `_power_ranges` (reapplied in `_populate_analyzers`), so set,
  read, predict, and ranges agree. `pin_calibration` also rejects an implausible
  reading (beam not on the meter / laser off) instead of storing a near-zero
  factor, restores the attenuator afterwards, and the GUI pins the *selected*
  laser. The spline inverse now restricts to the dominant monotonic branch
  rather than silently returning a cross-branch angle.
- **Diagnostics probe:** `power_warmup` floors `--warmup-interval` (no busy-spin
  / unbounded CSV at 0) and honors `--enable-watch 0`; `--plan weekend`
  enforces `--max-hours` during the single-line phases too (not just the soak);
  `--plot` imports `plot_results` regardless of the working directory.

### Added
- **One-point calibration rescale ("Pin calibration").**
  `IlluminationLaserControl.pin_calibration()` measures the current laser's
  power at the calibration's peak angle and stores a per-(laser, power)
  multiplicative factor, correcting slow laser-power drift between a full
  calibration and use without re-sweeping. A second check point flags a curve
  *shape* change (where a one-point rescale isn't enough). Exposed as a "Pin
  calibration" button in the Set-power tab's normal view. The weekend drift
  study showed the calibrate-vs-use deviation is (bar a small common thermal
  phase shift) amplitude drift, which this recovers to ~0.5–0.7 %FS for every
  laser line when pinned after warm-up. Pins are cleared when a fresh
  calibration is loaded.
- **Reproducibility probe `power_warmup` experiment + `--plan weekend`.**
  `power_warmup` steps the laser output-power setpoint at a fixed angle and
  watches the meter settle (enable + power-change transients). `--plan weekend`
  runs a staggered protocol (per-line enable→warmup→aging, then an all-lines
  soak, with `--enable-watch` / `--max-hours` auto-shutdown and per-line
  `--disable-after-single`), analysed by `analyze_warmup.py` (warm-up / enable
  vs standby / disable-vs-keep) and `analyze_aging.py` (calibration-aging:
  drift vs systematic, and whether a one-point rescale recovers it).
- **Spline attenuation model (`SplineAttenuationCurveAnalyzer`).** A scipy
  smoothing-spline analyzer for attenuation curves the sinusoidal / polynomial
  models don't capture; the smoothing factor rejects measurement noise (good
  for dim lasers) and it round-trips through the calibration DB via its
  knots/coefficients. Selectable as `spline` in `analysis.model_spec`, the
  Calibrate tab's model dropdown, and the probe's model experiments.
- **Reproducibility probe `model_sweep` experiment.** Calibrates with every
  candidate model at several step sizes and scores each on *fresh off-grid test
  angles* (unbiased generalization error — a spline overfits the fit RMS),
  logging `test_rms_pct` with `n_points` / `acquire_time_s` / `fit_time_s` to
  find the best model + step vs calibration cost (`--sweep-models`,
  `--sweep-steps`, `--n-test`; plotted by `plot_results.py`).
- **Reproducibility probe (`docs/diagnostics/reproducibility_probe.py`).** A
  stand-alone rig diagnostic that isolates the sources of calibrate-vs-measure
  irreproducibility — laser stability, meter dark drift, attenuator
  repeatability, backlash, homing impact, run-to-run fit/model variation, and
  end-to-end set-power deviation — each to its own timestamped CSV, with a
  cycle loop for multi-hour unattended runs. The calibration experiment can
  sweep parameter variants (`--cal-steps`, `--cal-models`) to study
  sampling-density/model impact. Results default to a timestamped directory
  under `docs/diagnostics/results/` (committable for later analysis), and
  `plot_results.py` (or `--plot`) renders a PNG per experiment. Laser-dependent
  experiments run across multiple `(laser, power)` operating points via
  `--lasers`/`--laser-powers` or `--full-protocol` (the config's whole
  line/power grid, with per-laser beam-path routing). A `setpower_breakdown`
  experiment decomposes the open-loop set-power deviation into its inverse-step,
  model-vs-reality and raw-vs-sample-plane (transmission-factor) components to
  localize where it arises. See `docs/diagnostics/README.md`.

## [0.5.0] - 2026-09-30

### Fixed
- **Model-switch robustness (code-review follow-ups).** Selecting a laser with
  no calibration compatible with the current model no longer *sticks* the whole
  instrument uncalibrated — the laser setter now re-establishes calibration from
  the database whenever a valid laser is selected. The fixed-laser/attenuator
  power paths raise a clear "recalibrate this laser" error instead of crashing
  on `min()` of an empty analyzer set, and the base `load_calibration` stays
  uncalibrated (with a warning) instead of crashing on a foreign-model row. A
  read-only Verify now restores each laser's prior on/off state instead of
  switching lit lasers off; the transmission offset-bias check compares the
  slope over the same outlier-filtered points (no spurious warning); and a
  host-built `pc` bound via `MonetWidget.set_pc` picks up the microscope name so
  "Set as default" persists.
- **Switching analysis model no longer crashes with `KeyError: 'nan'`.**
  After switching the model on an already-calibrated instrument, selecting a
  laser rebuilt analyzers from the still-loaded (now-incompatible) rows; with
  those rows skipped the power ranges were empty, so `laserpower` became `NaN`
  and later `KeyError'd`. Selecting a laser with no calibration compatible with
  the current model now falls back to uncalibrated (with a warning), and
  "Apply best model" invalidates the old calibration before recalibrating.
- **Switching analysis model no longer crashes on old calibration rows
  (`KeyError: 'p0'`).** A database can hold rows from more than one analysis
  model (e.g. sinusoidal rows written before switching to polynomial). Loading
  an old sinusoidal row into the polynomial analyzer failed on the missing
  `p0` coefficient (worsened by fragile substring key-matching that treated
  `amp`/`phi` as coefficients). `params2coef` now selects coefficient keys
  strictly (`p0,p1,…`/`i0,i1,…`) and raises a clear error on a foreign model;
  `_populate_analyzers` uses the *latest* calibration per laser power and skips
  rows incompatible with the current model (with a warning); the device-history
  plot skips such rows instead of aborting.

### Added
- **Calibrate tab: analysis-model selector.** A dropdown shows the model in use
  (Sinusoidal / Linear / Polynomial deg 3–6) and **annotates the persisted
  default** `(default)`; changing it switches the model for the session and
  invalidates the current calibration (recalibrate to apply). A **"Set as
  default"** button persists the current selection to the config. "Apply best
  model" switches, recalibrates and sets the default in one step.
- **Expert-view toggle.** A toolbar checkbox (default off) hides controls a
  regular user shouldn't need — the Set Power tab's Backlash check, Refresh
  hardware state, and the direct Attenuator / Laser-power controls — and reveals
  them in expert view. `MonetWidget.set_expert_view()` exposes it for embedders.
- **Within-sweep drift check + durable fit-quality log.** After acquiring a
  calibration sweep, `calibrate()` re-reads the highest-SNR point to measure
  source drift over the sweep (`last_drift_pct`; shown in the Calibrate log and
  added to `last_fit_quality`), and appends one row per calibration to
  `fit_quality_log.csv` (in the plot folder, or the local DB's folder) with the
  timestamp, laser, power, model, RMS/max residual, drift and point count. This
  turns a "runs got worse over the day" impression into a monitorable trend and
  separates source drift from model mismatch. Disable the extra read with
  `calibrate(drift_check=False)`.
- **Set Power tab: a readiness hint next to the Measure button.** A chip
  (and button tooltip) now says whether light is expected to reach the sensor
  — warning `⚠ laser OFF — will read ≈ 0` when the selected laser is off, or
  `⚠ no beam-path preset` when the path won't be routed to the meter, and
  `✓ light expected` otherwise. This explains the common "why did Measure
  return 0?" confusion. The hint now also checks the actual hardware state
  (last-read beam-path positions): it warns `⚠ filter cube not set for <λ> nm`
  when the filter cube in the path doesn't match the selected laser, and
  `⚠ objective in path — need meter in sample position` when the objective
  turret is in the path while the BFP powermeter position is selected (light
  then goes to the sample plane). The shutter is not called out separately
  since autoshutter opens it with the laser.

- **Calibration fit-quality diagnostic, surfaced in the GUI.** After fitting,
  `calibrate()` records the RMS and maximum *relative* residual of the model
  against the calibration data (`last_fit_quality`; per-curve `fit_qualities`
  for a protocol run) and logs it, warning when the RMS exceeds 5%. The
  Calibrate tab now prints this line in its log when a calibration finishes
  (worst curve for a multi-laser run). A large residual means the model
  doesn't describe the attenuator (use more points / a different model); a
  small residual with a large live deviation instead points at laser
  drift/warm-up between calibration and use.
- **Calibration verification (Verify button, Calibrate tab).** For each
  calibrated laser *and* laser-power level, `verify_calibration()` enables the
  laser and routes the beam to the meter (as a calibration does), re-measures a
  few attenuator angles, and compares them to the fitted model in the meter's
  own units — reporting per-point and RMS/max deviation, then switching the
  lasers off again. Unlike the fit residual this is a *fresh* cross-check, so it
  catches drift and laser-power-setting effects (e.g. a deviation that grows
  only at certain laser powers). Each point records its laser and laser power.
- **Model comparison across all curves (Compare models button).**
  `compare_models_multi` fits the sinusoidal and polynomial (deg 3–6) models to
  *every* calibration curve (all wavelengths / powers) and ranks them by the
  residual pooled across all of them — so the model is chosen from the whole
  calibration, not one curve. (`compare_models` remains for a single curve.)
- **Verify against every candidate model.** `verify_calibration` now also
  evaluates each fresh measurement against the sinusoidal and polynomial models
  (`model_summary`: per-model *fit* RMS vs *verify* RMS). This separates model
  accuracy from repeatability: if a better-fitting model verifies better it's
  the model; if all models verify similarly it's drift/repeatability — the
  Verify log states which.
- **Apply best model + recalibrate (button, Calibrate tab).** Switches the
  microscope's analysis model to the best candidate (by fresh-verify residual
  if available, else fit residual — via `analysis.model_spec`) and immediately
  recalibrates. The choice is **persisted to the config file**
  (`monet.set_config_analysis`, which backs up the previous file to
  `<path>.bak`) so it survives a restart; the model is a per-microscope
  setting, so it applies to all of that microscope's lasers.
- **Attenuator backlash check (Set Power tab).** A "Backlash check" button
  re-approaches the current attenuator angle from below and from above, reading
  the power each time; a large power spread points at rotation-mount hysteresis
  — the prime suspect for a calibrate-vs-measure deviation when both are done in
  the same plane (where the objective transmission factor cancels). Backed by
  `IlluminationControl.attenuator_hysteresis_probe()`, which restores the angle
  and clamps both approaches to the calibrated range.
- **Transmission-factor offset-bias diagnostic.** The objective transmission
  factor is stored as a mean of pointwise `P_sample/P_bfp` ratios, which biases
  by tens of percent when one plane has a large additive offset (stray light /
  un-zeroed meter). When computing the factor, monet now also derives the
  offset-immune slope of `P_sample` vs `P_bfp` and logs a warning to
  `monet.log` if the two disagree by >5%, flagging a possibly-biased factor.
  Diagnostic only — the stored factor is unchanged.

### Changed
- **Power meters are now put into power auto-range at open (default on).**
  monet never configured the meter range — and on the TLPM path `open()`
  resets the device, wiping any range set in Thorlabs' Optical Power Monitor
  software — so a fixed, too-low range could silently saturate during a
  calibration and produce the over-range readings behind the fit failure
  below. `ThorlabsPowerMeter` and `ThorlabsTLPMPowerMeter` now enable
  auto-range on connect; set `power_autorange: false` in the powermeter config
  to pin the device's own range instead. Enabling is fail-soft (a driver/API
  mismatch logs a warning and still connects).

### Fixed
- **Calibration aborted with a cryptic "model function generated NaN values"
  error (or silently produced a garbage fit).** A saturated/over-range power
  meter reports the SCPI/IEEE-488.2 sentinel `9.9e37` W, which monet converted
  to ~`1e41` mW and fed straight into the curve fit; because that value is
  *finite* it slipped past ordinary checks and either overflowed the optimizer
  (`sin(inf) → NaN`, lmfit aborts) or converged to a nonsensical model. The
  real-meter read paths (`ThorlabsPowerMeter`, `ThorlabsTLPMPowerMeter`) now
  normalize over-range/non-finite samples to `NaN`, and `calibrate()` guards the
  acquired data before fitting: by default it drops the non-finite point(s) and
  fits the remaining curve, logging the dropped control value(s) and the full
  arrays to `monet.log`. Pass `drop_nonfinite=False` to raise instead; either
  way, if too few finite points remain to fit, it raises a clear error — so a
  bad reading never reaches lmfit or silently produces a garbage calibration.

## [0.4.4] - 2026-09-30

### Fixed
- **`deploy/setup-server.sh` re-run failed with git "dubious ownership".** The
  script's `git`/`pip` steps ran as root against the `monet`-owned
  `/opt/monet/src` checkout, so on any re-run (e.g. to upgrade `GIT_REF`) git
  refused with `fatal: detected dubious ownership` and the source never
  updated. Those steps now run as the `monet` user (repo/venv owner), with an
  ownership fix-up first — so upgrading a deployed server is just
  `sudo GIT_REF=vX.Y.Z bash deploy/setup-server.sh` again.

### Added
- **Deployment: `monet` on PATH + a layout/token guide.** The setup script now
  symlinks `/usr/local/bin/monet → /opt/monet/.venv/bin/monet`, so
  `sudo -u monet monet token …` works without activating anything (the CLI was
  only inside the venv). `docs/deployment.md` gains a **"Where everything lives"**
  map (venv / source / `/etc/monet/monet.env` tokens / DB / log / unit), a
  **"Managing tokens on the deployed server"** section, and a note that the
  service does **not** use any conda env — clearing up the "`monet: command not
  found`, which install is which?" confusion.
- **Dashboard shows the running monet version.** `GET /dashboard/` injects
  `monet.__version__` under the title, so an operator can confirm which build is
  deployed (e.g. whether the dashboard-auth from 0.4.3 is actually running) —
  useful when "is the server up to date?" is the question.

## [0.4.3] - 2026-09-29

### Security
- **The web dashboard now requires a token to view and edit.** Its data routes
  (`/dashboard/api/filters`, `/timeseries`, `/transmission_objectives`) are now
  `read`-scoped, and edits already go through the `write`-scoped main API — so a
  browser needs a valid token to see any data and a `write` token to delete.
  The HTML shell (`GET /dashboard/`) stays public so a small **login prompt** can
  load; the page collects the token, keeps it in `localStorage`, sends it as
  `Authorization: Bearer` on every request, re-prompts on 401, shows the signed-in
  `label`/`scope` (via `/auth/whoami`), and greys the delete controls for a
  read-only token. On an auth-disabled loopback server nothing changes (no login).
  Previously the dashboard was unauthenticated and relied on a reverse proxy
  (ADR-001); it is now self-authenticating too.
- **Dashboard: escape DB record fields before rendering (stored-XSS fix).** The
  All-Records / Latest-Calibrations tables interpolated calibration fields
  (device name, date, parameters) into `innerHTML` unescaped, so a record
  written via `POST /calibrations` with a device named e.g.
  `<img src=x onerror=…>` would execute in another viewer's browser — and, now
  that the dashboard stores a bearer token in `localStorage`, could exfiltrate
  it. All dynamic fields are now HTML-escaped (`esc()`); chart labels already
  used `textContent`. A pre-existing sink, hardened here alongside the auth work.

### Added
- **`monet auth test` CLI + `GET /auth/whoami`.** A client-side command to
  verify a rig can authenticate to a monet server and see the `(scope, label)`
  its token maps to server-side — replacing the ad-hoc curl/probe. Reads the
  same `PAINT_MONET_TOKEN` / `PAINT_MONET_AUTH` the DB client uses, hits
  `/health` (reachability) then the new `/auth/whoami` (auth + identity), and
  prints a verdict (exit 0 = accepted or auth-off, 1 = rejected/unreachable).
  Usage: `monet auth test --url http://server:8000` or `monet auth test <Name>`
  (reads the server URL from that microscope's `database`). `GET /auth/whoami`
  is read-scoped and returns the caller's `TokenInfo`; against an older server
  without it, `auth test` falls back to a read-scoped route to still report
  accepted/rejected (label unavailable until the server is upgraded).

## [0.4.2] - 2026-09-29

### Added
- **systemd deployment template, setup script + docs.** `deploy/monet.service`
  (a unit template for running the DB-only calibration server as a managed
  service), `deploy/setup-server.sh` (one-shot dedicated-user install into
  `/opt/monet` that preserves an existing token file + DB), and
  `docs/deployment.md`. The unit sets `WorkingDirectory`/`HOME` to a writable
  service-owned dir (monet opens a relative `monet.log` at import, which fails
  under `ProtectSystem=strict` when CWD is `/`). Docs cover the dedicated service
  user, `EnvironmentFile` tokens, stop/restart, and troubleshooting for
  `217/USER` / `203/EXEC` / the read-only-`/monet.log` crash / the
  `ProtectHome`-vs-`/root` interpreter gotcha.

## [0.4.1] - 2026-09-29

### Fixed
- **`import monet` no longer crashes from an unwritable working directory.**
  `config_logger()` opened `monet.log` (a relative path) at import and raised
  `OSError` if the CWD was read-only — e.g. a systemd service with `CWD=/` under
  `ProtectSystem=strict` (`OSError: Read-only file system: '/monet.log'`). The
  log location is now configurable via `MONET_LOG_FILE` (full path) or
  `MONET_LOG_DIR` (directory), and an unwritable path falls back to stderr with a
  warning instead of taking down the CLI/GUI/server. Default is unchanged
  (`monet.log` in the CWD).

### Changed
- **Auto-home the attenuator at startup.** `IlluminationControl` now homes the
  attenuator once when the control is constructed (new `auto_home=True` flag,
  threaded through `IlluminationLaserControl`), so every surface — GUI, CLI,
  embedded `monet.qt` widget — starts from a known reference without an operator
  clicking "Home". Homing runs in the base `__init__`, before any lasers are
  loaded or enabled, so the half-wave-plate power swing happens with lasers dark;
  it is wrapped warn-and-continue so a home failure cannot block startup. A
  no-op for attenuators without a moving axis (AOTF, NI-DAQ, TestAttenuator).
  Pass `auto_home=False` to opt out. The headless `serve` power API opts out
  (`build_app_for_microscope` passes `auto_home=False`): serve must not actuate
  hardware at startup — it has no operator to intervene and homing blocks on an
  untimed wait, so a faulted mount would hang server startup. Motion happens
  only via authenticated requests. The CLI `calibrate` command drops its now
  redundant explicit `attenuator.home()` (construction already homes once).
- **`beampath.get_pycromgr` cleanup.** Collapsed the two identical
  `if pycore_config is None / else` branches (both just call `Core()`) into a
  single path, removed the commented-out `pymmcore` scaffolding, and corrected
  the docstring — the `pycore_config` argument is accepted for call-site
  compatibility but not used (the Micro-Manager config is loaded in the MM GUI).
  No behaviour change.
- **pycromanager 1.0 migration complete (B8).** monet's Micro-Manager
  integration targets the pycromanager 1.0 API exclusively — `beampath` connects
  via `Core()` and the `util` acquisition-comment / GUI-refresh helpers use
  `Studio()`; no 0.x API (`Bridge`, etc.) remains. The `>=1.0,<2` `[hardware]`
  pin from 0.4.0 is now validated against the acquisition PCs running
  Micro-Manager nightly build **260917**. (numpy 2, `numpy>=2.2.6,<3`, was
  already in place, so no numeric-stack change was needed.)

## [0.4.0] - 2026-09-28

### Changed
- **Release-prep (C40/C41/B8).** Pinned `picasso-registry[auth]` to the released
  tag **`@v0.1.0`** (was a floating git URL; resolves the C39 caveat — not on
  PyPI, so it stays a pinned git ref). Pinned the `[hardware]` `pycromanager` to
  **`>=1.0,<2`** so the extra is numpy-2-compatible under the C41 harmonization
  (the pycromanager-1.0 code migration + acq-PC validation is tracked as B8;
  monet's pycromanager use is lazy/hardware-only).

### Security
- `serve` now binds `127.0.0.1` by default (was `0.0.0.0`). The serve API
  actuates laser hardware, so it must not be network-exposed without
  authentication.
- **Service authentication (WP-12a / A9 / ADR-001).** The serve API now imports
  the shared bearer-token helper from picasso-registry (`picasso_registry.auth`,
  built in WP-3b) rather than reimplementing auth. Every data route is scoped:
  `write` on DB edits (`/calibrations`, `/factors`, `/calibrations/delete`,
  `/database/restart`) and on `POST /power/set`; `read` on the query routes and
  `GET /power`; `/health` stays public. Tokens are read from `PAINT_MONET_TOKENS`
  (a `token:scope:label` map, never committed, never in the DB); a `write` token
  also satisfies `read`.
- **Fail-closed host guard.** `monet serve` refuses to bind a non-loopback host
  unless tokens are configured, and `require_scope` refuses an unauthenticated
  non-loopback request even if the app is served directly. Loopback dev stays
  zero-config.
- **Authenticated DB client.** monet's own HTTP client (`monet.io`, used by
  `calibrate`/`set`/GUI when `database:` is a server URL) now sends
  `Authorization: Bearer <PAINT_MONET_TOKEN>` on every request, so it keeps
  working when the server enforces auth. Use a `write` token (the client reads and
  writes); unset ⇒ no header (auth-off/loopback servers unchanged). Enabling
  server auth and setting `PAINT_MONET_TOKEN` on clients must be rolled out
  together.

### Fixed
- Connecting in the GUI no longer switches a laser on: loading the calibration
  database populated the analyzers via the ``laser`` setter, which auto-enabled
  the current laser. It now populates them without enabling, so no laser starts
  until the operator switches it on (or a calibration/set-power action does so
  explicitly).
- A completed calibration no longer leaves the shared instrument reporting "no
  calibration available": `CalibrationProtocol2D.run_protocol` reloads the
  calibration database at the end (each 1D step toggles `is_calibrated` off),
  and the Set Power tab refreshes its range display when a run finishes. Power
  could not be set from the Set Power tab after calibrating until reconnecting.
- Calibrate tab: previous-run overlay lines had stopped appearing when the
  database stored the wavelength as a float (or in any form differing from the
  protocol's laser key) — history was matched by string and silently dropped.
  It is now matched by numeric wavelength.
- Database tab: three calibration runs done back-to-back merged into one entry —
  run clustering only split on a >60-min time gap. It now also starts a new run
  whenever a (wavelength, power) combination repeats (a 2D run measures each
  exactly once), so consecutive runs are separated regardless of timing.

### Added
- **`monet token` CLI** to manage server auth tokens without hand-editing files:
  `add`/`list`/`revoke`/`rotate` generate a high-entropy token, maintain the
  `PAINT_MONET_TOKENS` map in a `.env` (chmod 600), and print the value once with
  the client line to paste. `list` shows scopes + labels only, never values.
  Tokens stay plaintext at rest (the C18 model). Run it on the server box — there
  is deliberately no token-minting HTTP endpoint (the dashboard stays
  proxy-guarded per ADR-001).
- **Live token reload on SIGHUP** (Unix). `monet serve` installs a SIGHUP handler
  that re-reads the tokens from `.env` and refreshes the running auth config
  (`server.reload_auth`) — so `monet token add/revoke/rotate` applies without a
  restart via `kill -HUP <serve-pid>`. No-op on Windows (restart there).
- **`.env` for per-machine settings (deprecates `env.yaml`).** monet now loads a
  gitignored `.env` from the package root at import (via `python-dotenv`,
  `override=False`). Config/protocol path lists move to `MONET_CONFIG_PATHS` /
  `MONET_PROTOCOL_PATHS` (`os.pathsep`-separated); `env.yaml` is still read as a
  fallback but emits a `DeprecationWarning`. Auth tokens live here too
  (`PAINT_MONET_TOKEN` / `PAINT_MONET_TOKENS`). See `.env.template`.
- **Auth toggle `PAINT_MONET_AUTH`** (`off` | `on` | `auto`, default `auto`) to
  ease onboarding: `auto` = enforce iff tokens are set (backward-compatible);
  `off` = no auth on loopback and the client omits its token; `on` = require
  tokens (`serve` refuses to start without them). Honoured by the client
  (`monet.io`), the server (`create_app`), and the fail-closed host guard.
- **Target-power API (WP-12a).** `monet serve <MicroscopeName>` now exposes a
  power actuator for the recommender/PycroFlow: `POST /power/set` sets a per-laser
  target power (reusing the closed-loop PI setter `run_power_feedback` when a
  meter is attached, else open-loop from the calibration) and returns the measured
  power so target + measured can be logged to the registry; `GET /power` reads
  back the current power. With no microscope name, `serve` runs the DB only and
  the `/power` + `/laser` routes return `503`.
- **Laser enable/disable API (WP-12a).** `POST /laser/set` `{laser, enabled}`
  toggles one laser's emission (`write`); `POST /laser/off` disables **all**
  lasers **and closes any beam-path shutter** — the fail-safe the
  recommender/PycroFlow calls on end-of-run and on the abort/error path (A10/C21);
  `GET /laser` reports per-laser enabled state (`read`). Emission-off is the hard
  guarantee; shutter-close is best-effort defense-in-depth. All best-effort per
  device (a bad driver is logged, not raised, so one can't block the others).
- **Runtime safety interlock (C34).** A hard per-laser max-power ceiling clamps a
  too-high request to the limit before the laser is actuated (fail-safe, enforced
  in code, not advisory). It is enforced in the **control layer**
  (`IlluminationLaserControl.clamp_to_max_power`, applied by the `power` setter,
  `set_power_fixed_*` and `run_power_feedback`), so **every** actuation path — the
  HTTP power API, the GUI and the CLI — is bounded, not just the API route.
  Configure it via a `safety.max_power_mw` map in the microscope config until the
  versioned site descriptor (WP-FLEET) supplies it; a **malformed** ceiling
  refuses to build the instrument (fail-closed) rather than silently disabling the
  limit. `POST /power/set` reports `clamped` and the delivered `target_power_mw`.
- `monet.serviceauth` binds monet to the shared `picasso_registry.auth` helper
  (via the new `picasso-registry[auth]` dependency in the `[server]` extra) and
  pins monet's own `PAINT_MONET_TOKENS` env var so the two services never share a
  token store.
- Set Power tab: setting a power (without measuring) now records it in the
  MicroManager acquisition comment tagged ``[set]``; a subsequent Measure
  supersedes that line with a ``[measured]`` entry for the same laser
  (`util.update_mm_acquisition_comment` gained a ``kind`` argument and now keys
  the comment line on the wavelength alone).
- Database tab: "Delete run" removes every calibration belonging to the
  selected run(s) (`io.delete_calibration_run`).
- The transmission "Pair runs…" dialog now uses checkboxes to select *which*
  sample and BFP runs to use (click a run to view its curves, tick it to use
  it); every ticked sample run is paired with every ticked BFP run. The tick
  state is restored from the stored pairs, so the dialog can be reopened to
  review and change which runs are in use (`io.clear_factor_pairs`; pairs now
  record the sample/BFP dates and times).
- Larger default main-window size (1200×850).
- Calibrate tab: per-wavelength show/hide toggle buttons above the plots, so a
  wavelength with very low powers can be viewed on its own rescaled axes.
- Calibrate tab: the attenuation-curve plot now overlays the same conditions'
  previous calibrations as thin dated lines, regenerated from the stored fit
  parameters (`io.load_calibration_history`) since the raw points are not kept.
- Calibrate tab: the live "amplitude vs. laser power" plot overlays the most
  recent previous runs as thin faded reference lines (per wavelength, matched
  to the current power-meter position), regenerated from fit parameters, so
  drift is visible while a calibration builds up.
- Calibrate tab: single calibrations whose amplitude strays from the (expected
  linear) amplitude-vs-power trend are flagged in red and listed in a new panel
  where they can be ticked and **discarded** or **recalibrated in place**.
  Outlier detection uses a robust Theil–Sen fit + MAD test
  (`io.flag_amplitude_outliers`); `CalibrationProtocol2D.run_protocol` gained a
  `power_filter` for re-measuring individual points.
- Database tab: a transmission-factor plot showing every objective-transmission
  factor by date, wavelength, and laser power (`io.compute_factor_breakdown`),
  so per-input drift and outliers are visible at a glance.
- Database tab: build objective transmission factors by pairing whole
  calibration **runs** — "Pair runs…" lists the sample-plane and BFP runs
  (clustered from the database by power-meter position and time,
  `io.list_calibration_runs`); tick the runs to use and their single
  calibrations are paired automatically by wavelength and power
  (`io.compute_run_pair_factors`), graphing the ticked runs' curves. Pairs
  persist in a local JSON sidecar (`io.save_factor_pair` / `load_factor_pairs`
  / `compute_pair_factor`), drive the transmission plot, and update the factor
  used for BFP→sample power projection.
- Calibrate tab: a free-text **Comment** field (e.g. "laser status orange
  today") saved with every calibration of a run.

### Changed
- **Stack-wide dependency harmonization (decision C41, picasso is the anchor).**
  Pinned the shared numeric/GUI libs to picasso 0.11.3's shared-lib ranges so
  monet resolves to the same numpy-2 stack as PycroFlow / picasso-workflow when
  co-installed: `numpy>=1.23` → `numpy>=2.2.6,<3`, `pandas>=2.3` →
  `pandas>=2.3.3,<3`, `matplotlib>=3.10` → `matplotlib>=3.10.7,<4`,
  `pyyaml>=6.0` → `pyyaml>=6.0.3,<7`, `PyQt6>=6.5` → `PyQt6>=6.10.2,<7`. Full
  test suite green under numpy 2.
- Plot lines are now coloured by the wavelength's approximate visible-spectrum
  colour (`monet.util.wavelength_to_rgb`) instead of an arbitrary palette, with
  a luminance cap so light colours (yellow/green/cyan) stay legible on white.
- Calibrate tab: the per-wavelength show/hide toggles are drawn white with a
  coloured outline (coloured when shown, greyed when hidden) rather than the
  platform's filled/blue checked style.
- Database tab: the transmission plot now draws the **median** factor per
  wavelength connected over time (temporal evolution), with the individual
  per-date/per-power factors as faint points behind it.
- Pairing dialog / runs plot: each run now has a distinct marker as well as
  line style, and the legend uses longer handles, so solid vs. dashed lines of
  the same colour are told apart.
- Database tab: the record list now shows 2D calibration **runs** (grouped by
  power-meter position and time) instead of single-calibration rows; selecting
  one or more runs plots their amplitude-vs-laser-power curves alongside the
  table (`io.list_calibration_runs` now regenerates per-run amplitudes from the
  stored fit parameters when given the analysis config). Runs carry their
  free-text comment.
- Set Power tab: the status label moved above the power-adjustment box (it was
  between that box and the hardware-settings box).
- Calibrate tab: off-linear flagging now uses a simple 2 % relative-deviation
  threshold against the robust line (was a MAD z-score), matching how operators
  reason about it (`io.flag_amplitude_outliers`).
- Calibrate tab: discarding flagged points now only deletes their records and
  keeps them listed; re-measuring is a separate explicit "Re-measure selected"
  action (no automatic re-acquisition).
- Objective transmission factor: the pooled P_sample/P_bfp ratios now have
  robust (MAD) outliers dropped before averaging, so a single failed
  calibration no longer skews the saved factor (`io.mad_outlier_mask`).
- Calibrate tab: the "BFP powermeter" checkbox is now a "Powermeter position"
  dropdown (BFP / sample plane), matching the Set Power tab's selector.
- Database tab: the record list is now pre-filtered to the connected
  microscope on connect (other scopes remain reachable via the web dashboard
  link).
- Build/versioning aligned to the shared DNA-PAINT stack conventions (S0A-2):
  the version is now derived from the git tag via setuptools-scm (written to
  `monet/_version.py`; `monet.__version__` imports it with a fallback) instead
  of a hand-pinned `version` in `pyproject.toml`. `[tool.black]`
  (`target-version = py310`, line-length 79) and `[tool.flake8]`
  (`extend-ignore = E203,E501,W503`, so black owns line length) now live in
  `pyproject.toml`; the standalone `.flake8` was removed. Added the shared
  pre-commit config (pre-commit-hooks + black + flake8 via Flake8-pyproject) and
  a CI workflow running `black --check`, `flake8`, and `pytest`. black, flake8,
  Flake8-pyproject, and pre-commit were added to the `[dev]` extra. No behavior
  change.
