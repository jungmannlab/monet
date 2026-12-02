#!/usr/bin/env python
"""
monet/gui.py
~~~~~~~~~~~~

PyQt6 graphical interface for Monet. Provides tabs for calibration,
laser/attenuator adjustment, power setting, and database management.

:authors: Heinrich Grabmayr, 2024
:copyright: Copyright (c) 2024 Jungmann Lab, MPI of Biochemistry
"""

import logging
import sys
import time

import numpy as np

from PyQt6.QtCore import Qt, QThread, QTimer, pyqtSignal
from PyQt6.QtGui import QAction, QColor, QFont, QPainter, QPen
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QSlider,
    QSpinBox,
    QSplitter,
    QStyle,
    QStyleOptionSlider,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

import monet.analysis as analysis
import monet.io as io
from monet import hwstate
from monet import updates
from monet import (
    CONFIGS,
    DEVICE_TAG,
    LASER_TAG,
    POWER_TAG,
    POWERMETER_BFP,
    POWERMETER_SAMPLE,
    PROTOCOLS,
    set_config_analysis,
)
from monet import __version__ as _monet_version
from monet.beampath import NikonFilterWheel, NikonNosepiece
from monet.control import (
    autotune_pi_gains,
    run_power_feedback,
    suggest_pi_gains,
)
from monet.util import (
    load_class,
    update_mm_acquisition_comment,
    wavelength_to_rgb,
)

# Window-title prefix, e.g. 'Monet v0.3.3'. Falls back to plain 'Monet' when
# the package metadata is unavailable (running from an uninstalled source
# tree).
_TITLE_BASE = (
    "Monet"
    if _monet_version == "unknown"
    else "Monet v{}".format(_monet_version)
)

logger = logging.getLogger(__name__)


def app_icon():
    """The Monet window/taskbar icon, or ``None`` if it can't be loaded.

    Loads the packaged ``monet/icons/monet.ico`` (the single-line
    attenuation-curve logo). Checks both the normal install location (next to
    this module) and the PyInstaller frozen bundle root (``sys._MEIPASS``), so
    the window icon shows in the one-click Windows build too. Returns ``None``
    rather than raising when the asset is missing, so the GUI still runs from a
    partial checkout.
    """
    import os
    import sys

    from PyQt6.QtGui import QIcon

    candidates = [
        os.path.join(os.path.dirname(__file__), "icons", "monet.ico")
    ]
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.append(os.path.join(meipass, "monet", "icons", "monet.ico"))
    for path in candidates:
        if os.path.exists(path):
            icon = QIcon(path)
            if not icon.isNull():
                return icon
    return None


_LICENSE_FALLBACK = (
    "Copyright (c) 2022-2026, Heinrich Grabmayr — Jungmann Lab, MPI of "
    "Biochemistry.\n\nmonet is distributed under a BSD-style license. The full "
    "text ships as LICENSE.md with the source distribution:\n"
    "https://github.com/jungmannlab/monet/blob/master/LICENSE.md"
)


def install_excepthook():
    """Route uncaught exceptions to a dialog + the log, not a silent abort.

    PyQt6 terminates the process (``abort()``) when a Python exception
    propagates out of a slot — e.g. a signal handler run by the event loop —
    which to the user looks like the app simply closing with no message. That
    is exactly what a hardware-connect handler hitting an unexpected error on a
    rig does. Installing a ``sys.excepthook`` makes PyQt call this instead of
    aborting: it logs the full traceback (to ``monet.log``) and shows it, so
    failures are visible and the app stays up. Idempotent.
    """
    if getattr(sys.excepthook, "_monet_hook", False):
        return
    import traceback

    def _hook(exc_type, exc, tb):
        if issubclass(exc_type, KeyboardInterrupt):
            sys.__excepthook__(exc_type, exc, tb)
            return
        detail = "".join(traceback.format_exception(exc_type, exc, tb))
        logger.error("Unhandled exception:\n%s", detail)
        try:
            from PyQt6.QtWidgets import QApplication, QMessageBox

            if QApplication.instance() is not None:
                QMessageBox.critical(
                    None,
                    "Monet — unexpected error",
                    "An unexpected error occurred:\n\n{}: {}\n\nThe full "
                    "traceback was written to monet.log. You may need to "
                    "reconnect or restart.".format(exc_type.__name__, exc),
                )
        except Exception:
            logger.debug("could not show error dialog", exc_info=True)

    _hook._monet_hook = True
    sys.excepthook = _hook


def _license_text():
    """Return LICENSE.md's text, or a short fallback if it isn't on disk.

    The file sits beside the package in a normal install; a frozen build may
    not bundle it, so fall back to a pointer at the canonical copy.
    """
    import os

    pkg_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    try:
        with open(os.path.join(pkg_root, "LICENSE.md"), "r") as f:
            text = f.read().strip()
        return text or _LICENSE_FALLBACK
    except OSError:
        return _LICENSE_FALLBACK


# ---------------------------------------------------------------------------
# Background workers
# ---------------------------------------------------------------------------


class CalibrationWorker(QThread):
    """Runs CalibrationProtocol2D.run_protocol() in a background thread."""

    progress = pyqtSignal(int, int, object, object)  # step, total, laser, lpwr
    # laser, lpwr, control values, measured powers
    curve = pyqtSignal(object, object, object, object)
    # laser, lpwr, index, total, control value, measured power
    point = pyqtSignal(object, object, int, int, object, object)
    log_message = pyqtSignal(str)
    finished = pyqtSignal()
    error = pyqtSignal(str)

    def __init__(
        self,
        pc,
        laser_filter,
        wait_time=0.1,
        switch_time=10,
        powermeter_type=POWERMETER_SAMPLE,
        manage_laser_state=True,
        power_filter=None,
        comment=None,
    ):
        super().__init__()
        self._pc = pc
        self._laser_filter = laser_filter
        self._wait_time = wait_time
        self._switch_time = switch_time
        self._powermeter_type = powermeter_type
        self._manage_laser_state = manage_laser_state
        self._power_filter = power_filter
        self._comment = comment
        self._cancel_requested = False

    def request_cancel(self):
        self._cancel_requested = True

    def run(self):
        def _progress_callback(step, total, laser, lpwr):
            if self._cancel_requested:
                raise InterruptedError("Calibration cancelled by user.")
            self.progress.emit(step, total, laser, lpwr)
            self.log_message.emit(
                f"Step {step}/{total}: laser {laser} nm at {lpwr} mW done."
            )

        def _curve_callback(laser, lpwr, ctrl_vals, powers):
            self.curve.emit(laser, lpwr, ctrl_vals, powers)

        def _point_callback(laser, lpwr, index, total, ctrl_val, power):
            self.point.emit(laser, lpwr, index, total, ctrl_val, power)

        try:
            self._pc.run_protocol(
                wait_time=self._wait_time,
                switch_time=self._switch_time,
                laser_filter=self._laser_filter,
                progress_callback=_progress_callback,
                curve_callback=_curve_callback,
                point_callback=_point_callback,
                manage_laser_state=self._manage_laser_state,
                powermeter_type=self._powermeter_type,
                power_filter=self._power_filter,
                comment=self._comment,
            )
        except InterruptedError:
            self.log_message.emit("Calibration cancelled.")
        except Exception as exc:
            self.error.emit(str(exc))
            return
        self.finished.emit()


class ConnectWorker(QThread):
    """Connects to a microscope configuration in a background thread."""

    connected = pyqtSignal(object)  # calibration protocol object
    # Power meter probed after connect: (pc, available, message). See run().
    powermeter_resolved = pyqtSignal(object, bool, str)
    error = pyqtSignal(str)

    def __init__(self, name, config, protocol, old_pc=None):
        super().__init__()
        self._name = name
        self._config = config
        self._protocol = protocol
        self._old_pc = old_pc

    def run(self):
        import monet.calibrate as mca

        try:
            # Release the previous connection first so its serial ports /
            # SDK sessions are freed; otherwise re-opening the same hardware
            # (e.g. after switching on another laser) fails with the ports
            # still held by the old instance. Done here (worker thread) so
            # the potentially-blocking close does not freeze the UI.
            if self._old_pc is not None:
                try:
                    self._old_pc.disconnect()
                except Exception:
                    logging.getLogger(__name__).debug(
                        "old connection teardown failed", exc_info=True
                    )

            # Build WITHOUT opening the power meter: an absent meter makes the
            # vendor driver block on a hardware scan (seconds), and we don't
            # want that on the connect's critical path. The meter is probed
            # right after, below, so the GUI is usable immediately.
            if self._protocol:
                pc = mca.CalibrationProtocol2D(
                    self._config, self._protocol, load_powermeter=False
                )
            else:
                pc = mca.CalibrationProtocol1D(
                    self._config, load_powermeter=False
                )
            # Remember the CONFIGS key so tabs can persist config changes
            # (e.g. Apply best model) back to the right microscope entry.
            pc._microscope_name = self._name
            self.connected.emit(pc)
        except Exception as exc:
            self.error.emit(str(exc))
            return

        # Now probe the power meter (may block on a hardware scan). The GUI is
        # already up; it enables/greys the power-dependent controls when this
        # resolves. load_powermeter() swallows the expected driver failures, but
        # guard the whole probe so an *unexpected* error still resolves the
        # pending state — otherwise the UI is stuck on "checking power meter…".
        try:
            available = pc.load_powermeter()
        except Exception as exc:
            logging.getLogger(__name__).exception("power-meter probe failed")
            pc.powermeter = None
            pc.powermeter_available = False
            pc.powermeter_error = "{}: {}".format(type(exc).__name__, exc)
            available = False
        msg = ""
        if not available:
            msg = (
                "PowerMeter not available — calibration and power "
                "measurement disabled."
            )
            detail = getattr(pc, "powermeter_error", None)
            if detail:
                msg += "\n\nReason: " + detail
        self.powermeter_resolved.emit(pc, bool(available), msg)


class GenericWorker(QThread):
    """Runs any callable in a background thread.

    Emits result(object) on success, error(str) on failure.
    The function's return value is passed to result; None is emitted if the
    function returns nothing.  progress(object) is available for intermediate
    updates emitted during the run.
    """

    result = pyqtSignal(object)
    progress = pyqtSignal(object)
    error = pyqtSignal(str)

    def __init__(self, func):
        super().__init__()
        self._func = func

    def run(self):
        try:
            val = self._func()
            self.result.emit(val)
        except Exception as exc:
            self.error.emit(str(exc))


class PowerLevelSlider(QSlider):
    """Vertical laser-power slider with tick marks at the calibrated preset
    levels.

    The integer domain (0..``_RES``) maps linearly to a power range
    ``[lo, hi]``; the owner reads :meth:`power` / writes :meth:`set_power` in
    mW and applies any snap-to-preset per mode. Preset marks are painted at
    their power positions regardless of spacing (QSlider's own ticks are
    evenly spaced, which can't represent non-uniform presets).
    """

    _RES = 1000

    def __init__(self, parent=None):
        super().__init__(Qt.Orientation.Vertical, parent)
        self.setRange(0, self._RES)
        self._lo = 0.0
        self._hi = 1.0
        self._presets = []

    def configure(self, lo, hi, presets):
        self._lo = float(lo)
        self._hi = float(hi)
        self._presets = sorted(float(p) for p in presets)
        self.update()

    def _to_power(self, value):
        if self._hi <= self._lo:
            return self._lo
        return self._lo + (self._hi - self._lo) * value / self._RES

    def _to_value(self, power):
        if self._hi <= self._lo:
            return 0
        frac = (float(power) - self._lo) / (self._hi - self._lo)
        return int(round(min(max(frac, 0.0), 1.0) * self._RES))

    def power(self):
        return self._to_power(self.value())

    def set_power(self, power):
        self.blockSignals(True)
        self.setValue(self._to_value(power))
        self.blockSignals(False)
        self.update()

    def nearest_preset(self, power):
        if not self._presets:
            return power
        return min(self._presets, key=lambda p: abs(p - power))

    def paintEvent(self, event):
        super().paintEvent(event)
        if not self._presets or self._hi <= self._lo:
            return
        opt = QStyleOptionSlider()
        self.initStyleOption(opt)
        groove = self.style().subControlRect(
            QStyle.ComplexControl.CC_Slider,
            opt,
            QStyle.SubControl.SC_SliderGroove,
            self,
        )
        handle = self.style().subControlRect(
            QStyle.ComplexControl.CC_Slider,
            opt,
            QStyle.SubControl.SC_SliderHandle,
            self,
        )
        span = groove.height() - handle.height()
        top = groove.top() + handle.height() // 2
        painter = QPainter(self)
        pen = QPen(QColor("#d62728"))
        pen.setWidth(2)
        painter.setPen(pen)
        w = self.width()
        for p in self._presets:
            v = self._to_value(p)
            # vertical slider: max value at the top, min at the bottom
            y = int(top + span * (1.0 - v / self._RES))
            painter.drawLine(0, y, 5, y)
            painter.drawLine(w - 5, y, w, y)
        painter.end()


# ---------------------------------------------------------------------------
# Feedback live-plot dialog
# ---------------------------------------------------------------------------


class FeedbackPlotDialog(QDialog):
    """Non-modal dialog showing measured power and setpoint vs. iteration
    during the feedback control loop.  Updated via add_point() which is
    connected to GenericWorker.progress (queued cross-thread connection).
    """

    def __init__(self, target_pwr, max_dev_pct, mode, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Feedback — live progress")
        self.setModal(False)
        self.resize(540, 380)

        self._target = target_pwr
        self._tol = max_dev_pct
        self._mode = mode  # 'fixed_laser' or 'fixed_attenuator'
        self._iters = []
        self._measured_vals = []
        self._setpoint_vals = []

        layout = QVBoxLayout(self)

        try:
            from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg
            from matplotlib.figure import Figure

            self._fig = Figure(figsize=(5.4, 3.5), tight_layout=True)
            self._ax = self._fig.add_subplot(111)
            self._canvas = FigureCanvasQTAgg(self._fig)
            layout.addWidget(self._canvas)
            self._has_mpl = True
            self._init_plot()
        except Exception:
            self._has_mpl = False
            layout.addWidget(
                QLabel("matplotlib not available — cannot show live plot.")
            )

        btn = QPushButton("Close")
        btn.clicked.connect(self.close)
        layout.addWidget(btn)

    def _init_plot(self):
        ax = self._ax
        lo = self._target * (1.0 - self._tol / 100.0)
        hi = self._target * (1.0 + self._tol / 100.0)

        ax.axhline(
            self._target,
            color="green",
            linestyle="--",
            linewidth=1.5,
            label=f"Target ({self._target:.2f} mW)",
            zorder=2,
        )
        ax.axhspan(
            lo, hi, alpha=0.15, color="green", label=f"±{self._tol:.1f}% band"
        )

        (self._line_meas,) = ax.plot(
            [], [], "o-", color="royalblue", label="Measured", zorder=3
        )
        # Setpoint line only meaningful for attenuator mode (PI corrects
        # target)
        (self._line_set,) = ax.plot(
            [],
            [],
            "s--",
            color="darkorange",
            alpha=0.7,
            label="PI setpoint",
            visible=(self._mode == "fixed_laser"),
        )

        ax.set_xlabel("Iteration")
        ax.set_ylabel("Power (mW)")
        ax.set_title("Feedback convergence")
        ax.legend(loc="best", fontsize=8)
        self._canvas.draw()

    def add_point(self, data):
        """Slot connected to GenericWorker.progress (called on main thread)."""
        if not self._has_mpl:
            return
        iteration, setpoint, measured = data
        self._iters.append(iteration)
        self._measured_vals.append(measured)
        self._setpoint_vals.append(setpoint)

        self._line_meas.set_data(self._iters, self._measured_vals)
        self._line_set.set_data(self._iters, self._setpoint_vals)

        # Auto-scale y to data + target band
        all_y = self._measured_vals + self._setpoint_vals + [self._target]
        margin = max(abs(self._target) * 0.05, 0.01)
        self._ax.set_xlim(-0.5, max(self._iters) + 0.5)
        self._ax.set_ylim(min(all_y) - margin, max(all_y) + margin)

        self._canvas.draw_idle()


# ---------------------------------------------------------------------------
# Calibration live plots
# ---------------------------------------------------------------------------


class CalibrationPlots(QWidget):
    """Live plots shown alongside the calibration log.

    Left axes: the attenuation curve (power vs. attenuator control value) of
    the power step just measured. Right axes: the amplitude — the maximum
    measured power — of every curve of the run, against the laser power
    set-point, with one series per wavelength.

    Previous calibration runs (loaded via :meth:`set_history`) are overlaid as
    thin faded lines in *both* plots — the amplitude-vs-power trend and, for the
    conditions currently being measured, the attenuation curve — regenerated
    from the stored fit parameters (the raw points are not kept). A row of
    per-wavelength toggle buttons above the plots selects which wavelengths to
    show, so a wavelength with very low powers can be viewed on its own
    rescaled axes. Live amplitude points that stray from a robust linear fit are
    flagged in red and reported via :attr:`flagged_changed`.

    The curve grows point by point via ``add_point``; ``add_curve`` closes it
    off at the end of a power step and records its amplitude. Both are
    connected to ``CalibrationWorker`` signals and so run on the main thread.
    """

    # Emits the list of currently-flagged points as
    # [{"laser": <orig>, "lpwr": float, "residual_frac": float}, ...].
    flagged_changed = pyqtSignal(object)

    # A point is flagged when it deviates from the robust linear fit by more
    # than this fraction (see io.flag_amplitude_outliers).
    OUTLIER_REL_THRESH = 0.02

    def __init__(self, parent=None):
        super().__init__(parent)
        # {laser (original protocol key): {laser power: max measured power}}
        self._amplitudes = {}
        # {wavelength (float): [{"date": str, "powers": {power: fit params}}]}
        self._history = {}
        # {wavelength (float): [{"date": str, "amplitudes": {power: max}}]}
        self._history_amps = {}
        # {laser: set(lpwr)} flagged as outliers in the current run
        self._flagged = {}
        self._ana_config = None
        self._analyzer = None
        # {wavelength (float): checkable QPushButton}
        self._wl_toggles = {}
        # (laser, lpwr) of the curve currently being acquired, or None
        self._curve_key = None
        self._curve_line = None
        self._curve_x = []
        self._curve_y = []

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)

        # Per-wavelength show/hide toggles (populated as wavelengths appear).
        self._toggle_bar = QWidget()
        self._toggle_layout = QHBoxLayout(self._toggle_bar)
        self._toggle_layout.setContentsMargins(0, 0, 0, 0)
        self._toggle_layout.addWidget(QLabel("Show:"))
        self._toggle_layout.addStretch()
        self._toggle_bar.setVisible(False)
        root.addWidget(self._toggle_bar)

        try:
            from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg
            from matplotlib.figure import Figure
        except Exception:
            self._has_mpl = False
            root.addWidget(
                QLabel("matplotlib not available — cannot show plots.")
            )
            return

        self._has_mpl = True
        self._curve_fig = Figure(figsize=(3.4, 2.8), tight_layout=True)
        self._curve_ax = self._curve_fig.add_subplot(111)
        self._curve_canvas = FigureCanvasQTAgg(self._curve_fig)

        self._amp_fig = Figure(figsize=(3.4, 2.8), tight_layout=True)
        self._amp_ax = self._amp_fig.add_subplot(111)
        self._amp_canvas = FigureCanvasQTAgg(self._amp_fig)

        canvas_row = QHBoxLayout()
        for canvas in (self._curve_canvas, self._amp_canvas):
            canvas.setSizePolicy(
                QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding
            )
            canvas_row.addWidget(canvas)
        root.addLayout(canvas_row)

        self.clear()

    # ── wavelength helpers ────────────────────────────────────────────────
    @staticmethod
    def _canon(wl):
        """Canonical (float) wavelength key; original value if non-numeric."""
        try:
            return float(wl)
        except (TypeError, ValueError):
            return wl

    def _laser_color(self, laser):
        """Approximate visible-spectrum color for this wavelength."""
        return wavelength_to_rgb(self._canon(laser))

    def _all_wavelengths(self):
        """Sorted union of live and history wavelengths (canonical floats)."""
        keys = set()
        for k in self._amplitudes:
            c = self._canon(k)
            if isinstance(c, float):
                keys.add(c)
        keys |= set(self._history_amps) | set(self._history)
        return sorted(keys)

    def _is_visible(self, wl):
        btn = self._wl_toggles.get(self._canon(wl))
        return btn.isChecked() if btn is not None else True

    def _rebuild_toggles(self):
        wls = self._all_wavelengths()
        for wl in wls:
            if wl in self._wl_toggles:
                continue
            btn = QPushButton("{:g} nm".format(wl))
            btn.setCheckable(True)
            btn.setChecked(True)
            btn.setMaximumWidth(90)
            btn.setToolTip("Show/hide this wavelength in the plots")
            # White fill with a coloured outline when shown; greyed out when
            # hidden — never the platform's default filled/blue checked look.
            color = self._laser_color(wl)
            btn.setStyleSheet(
                "QPushButton {{"
                " background-color: white; color: #999;"
                " border: 1px solid #ccc; border-radius: 4px;"
                " padding: 2px 8px;"
                " }}"
                "QPushButton:checked {{"
                " background-color: white; color: {c};"
                " border: 2px solid {c};"
                " }}".format(c=color)
            )
            btn.toggled.connect(self._on_toggle_changed)
            self._toggle_layout.insertWidget(
                self._toggle_layout.count() - 1, btn
            )
            self._wl_toggles[wl] = btn
        for wl in list(self._wl_toggles):
            if wl not in wls:
                btn = self._wl_toggles.pop(wl)
                self._toggle_layout.removeWidget(btn)
                btn.deleteLater()
        self._toggle_bar.setVisible(bool(self._wl_toggles))

    def _on_toggle_changed(self, _checked=False):
        self._redraw_amplitudes()
        # Redraw the current attenuation curve so its overlays follow the
        # toggle as well.
        if self._curve_key is not None:
            laser, lpwr = self._curve_key
            self._draw_curve(laser, lpwr, self._curve_x, self._curve_y)

    # ── history model regeneration ────────────────────────────────────────
    def _get_analyzer(self):
        if self._analyzer is None and self._ana_config is not None:
            try:
                from monet.util import load_class

                self._analyzer = load_class(
                    self._ana_config["classpath"],
                    self._ana_config["init_kwargs"],
                )
            except Exception:
                self._analyzer = None
        return self._analyzer

    def _grid(self):
        init = (self._ana_config or {}).get("init_kwargs", {})
        lo = init.get("min", 0)
        hi = init.get("max", 180)
        try:
            if lo is None or np.isnan(lo):
                lo = 0
        except (TypeError, ValueError):
            lo = 0
        return np.linspace(lo, hi, 200)

    def _compute_history_amps(self):
        """Regenerate {wl: [{date, amplitudes}]} from stored fit parameters."""
        out = {}
        analyzer = self._get_analyzer()
        if analyzer is None:
            return out
        for wl, runs in self._history.items():
            rlist = []
            for run in runs:
                amps = {}
                for power, pars in run.get("powers", {}).items():
                    try:
                        analyzer.load_model(pars)
                        amps[float(power)] = float(
                            np.real(analyzer.output_range()[1])
                        )
                    except Exception:
                        continue
                if amps:
                    rlist.append(
                        {"date": run.get("date", ""), "amplitudes": amps}
                    )
            if rlist:
                out[float(wl)] = rlist
        return out

    def _history_curves(self, laser, lpwr):
        """Regenerated (grid, powers, date) curves for these conditions."""
        analyzer = self._get_analyzer()
        if analyzer is None:
            return []
        wl = self._canon(laser)
        grid = self._grid()
        out = []
        for run in self._history.get(wl, []):
            pars = None
            for p, pr in run.get("powers", {}).items():
                if float(p) == float(lpwr):
                    pars = pr
                    break
            if pars is None:
                continue
            try:
                analyzer.load_model(pars)
                yvals = np.array(
                    [np.real(analyzer.estimate_power(g)) for g in grid]
                )
            except Exception:
                continue
            out.append((grid, yvals, run.get("date", "")))
        return out

    # ── public API ────────────────────────────────────────────────────────
    def clear(self):
        """Drop the current run's data and reset both axes.

        Loaded history (see :meth:`set_history`) is preserved so it can be
        drawn behind the next run; use :meth:`set_history` with an empty dict
        to drop it too.
        """
        self._amplitudes = {}
        self._flagged = {}
        self._curve_key = None
        self._curve_line = None
        self._curve_x = []
        self._curve_y = []
        self.flagged_changed.emit([])
        if not self._has_mpl:
            return
        self._curve_ax.clear()
        self._style_curve_axes("current attenuation curve")
        self._curve_canvas.draw_idle()
        self._redraw_amplitudes()

    def set_history(self, history, ana_config=None):
        """Overlay previous calibration runs, regenerated from fit parameters.

        Parameters
        ----------
        history : dict
            As returned by :func:`monet.io.load_calibration_history`:
            ``{wavelength (float): [{"date": str, "powers": {power: params}}]}``.
        ana_config : dict or None
            Analysis ``classpath`` / ``init_kwargs`` used to rebuild the models
            the overlays are regenerated from. Remembered across calls.
        """
        self._history = history or {}
        if ana_config is not None:
            self._ana_config = ana_config
            self._analyzer = None
        self._history_amps = self._compute_history_amps()
        self._rebuild_toggles()
        self._redraw_amplitudes()
        if self._curve_key is not None:
            laser, lpwr = self._curve_key
            self._draw_curve(laser, lpwr, self._curve_x, self._curve_y)

    def flagged_points(self):
        """Return the currently-flagged points as ``[(laser, lpwr), ...]``."""
        return [
            (laser, lpwr)
            for laser, lpwrs in self._flagged.items()
            for lpwr in lpwrs
        ]

    def _style_curve_axes(self, title):
        ax = self._curve_ax
        ax.set_xlabel("attenuator control value", fontsize=8)
        ax.set_ylabel("power [mW]", fontsize=8)
        ax.set_title(title, fontsize=9)
        ax.tick_params(labelsize=7)
        ax.grid(True, alpha=0.3)

    def _detect_outliers(self, lpwrs, amps):
        """Indices of live points that stray from the linear trend.

        Delegates to :func:`monet.io.flag_amplitude_outliers` (robust
        Theil–Sen line + 2 % relative-deviation test) so the logic is
        unit-tested independently of the GUI. Returns ``{index: residual_frac}``
        for the flagged points.
        """
        return io.flag_amplitude_outliers(
            lpwrs, amps, rel_thresh=self.OUTLIER_REL_THRESH
        )

    def _redraw_amplitudes(self):
        if not self._has_mpl:
            return
        ax = self._amp_ax
        ax.clear()
        self._flagged = {}

        # Previous runs — thin, faded, behind the live series; annotated with
        # their acquisition date. Only for toggled-on wavelengths.
        for wl, runs in self._history_amps.items():
            if not self._is_visible(wl):
                continue
            color = self._laser_color(wl)
            for run in runs:
                amps = run.get("amplitudes", {})
                if not amps:
                    continue
                lpwrs = sorted(amps, key=float)
                ax.plot(
                    lpwrs,
                    [amps[lp] for lp in lpwrs],
                    color=color,
                    linewidth=0.6,
                    alpha=0.4,
                    zorder=1,
                )
                date = run.get("date", "")
                if date:
                    ax.annotate(
                        date,
                        xy=(lpwrs[-1], amps[lpwrs[-1]]),
                        xytext=(2, 0),
                        textcoords="offset points",
                        fontsize=6,
                        color=color,
                        alpha=0.7,
                        va="center",
                        ha="left",
                    )

        # Live run — bold, one series per wavelength, outliers ringed in red.
        # Flags are computed for every wavelength (so the flagged panel is
        # complete) but only drawn for toggled-on ones.
        flagged_report = []
        for laser in sorted(self._amplitudes, key=self._canon):
            points = self._amplitudes[laser]
            lpwrs = sorted(points, key=float)
            amps = [points[lp] for lp in lpwrs]
            outliers = self._detect_outliers(lpwrs, amps)
            if outliers:
                self._flagged[laser] = {lpwrs[i] for i in outliers}
                for i, frac in outliers.items():
                    flagged_report.append(
                        {
                            "laser": laser,
                            "lpwr": float(lpwrs[i]),
                            "residual_frac": frac,
                        }
                    )
            if not self._is_visible(laser):
                continue
            color = self._laser_color(laser)
            ax.plot(
                lpwrs,
                amps,
                marker="o",
                color=color,
                linewidth=1.6,
                zorder=3,
                label="{:g} nm".format(self._canon(laser)),
            )
            if outliers:
                ax.plot(
                    [lpwrs[i] for i in outliers],
                    [amps[i] for i in outliers],
                    marker="o",
                    markersize=11,
                    markerfacecolor="none",
                    markeredgecolor="red",
                    markeredgewidth=1.8,
                    linestyle="none",
                    zorder=4,
                )

        ax.set_xlabel("laser power set-point [mW]", fontsize=8)
        ax.set_ylabel("max measured power [mW]", fontsize=8)
        ax.set_title("measured power amplitudes", fontsize=9)
        ax.tick_params(labelsize=7)
        ax.grid(True, alpha=0.3)
        handles, labels = ax.get_legend_handles_labels()
        if labels:
            ax.legend(fontsize=7)
        self._amp_canvas.draw_idle()
        self.flagged_changed.emit(flagged_report)

    def _draw_curve(self, laser, lpwr, x, y):
        """Draw the attenuation curve with regenerated history overlays."""
        if not self._has_mpl:
            return
        ax = self._curve_ax
        ax.clear()
        color = self._laser_color(laser)

        # Previous calibrations for the same conditions, regenerated from fit
        # parameters (raw points are not stored), drawn thin behind the live
        # curve and annotated with the acquisition date.
        if self._is_visible(laser):
            for grid, yvals, date in self._history_curves(laser, lpwr):
                ax.plot(
                    grid,
                    yvals,
                    color=color,
                    linewidth=0.6,
                    alpha=0.4,
                    zorder=1,
                )
                if date and len(grid):
                    ax.annotate(
                        date,
                        xy=(grid[-1], yvals[-1]),
                        xytext=(2, 0),
                        textcoords="offset points",
                        fontsize=6,
                        color=color,
                        alpha=0.7,
                        va="center",
                        ha="left",
                    )

        (self._curve_line,) = ax.plot(x, y, marker="x", color=color, zorder=3)
        self._style_curve_axes(
            "current curve — {} nm, {} mW".format(laser, lpwr)
        )
        ax.relim()
        ax.autoscale_view()
        self._curve_canvas.draw_idle()

    def add_point(self, laser, lpwr, index, total, ctrl_val, power):
        """Extend the current curve by one freshly measured point.

        Starts a new curve whenever the power step changes.
        """
        if not self._has_mpl:
            return

        if index == 0 or self._curve_key != (laser, lpwr):
            self._curve_key = (laser, lpwr)
            self._curve_x = []
            self._curve_y = []
            # Draw the history overlays once for this new curve; the live line
            # is then extended in place below.
            self._draw_curve(laser, lpwr, [], [])

        self._curve_x.append(ctrl_val)
        self._curve_y.append(power)
        if self._curve_line is not None:
            self._curve_line.set_data(self._curve_x, self._curve_y)
            self._curve_ax.relim()
            self._curve_ax.autoscale_view()
            self._curve_canvas.draw_idle()

    def add_curve(self, laser, lpwr, ctrl_vals, powers):
        """Close off a completed attenuation curve and record its amplitude.

        Redraws the curve from the values the protocol actually kept, so the
        plot is right even if no live points arrived (e.g. the 1D protocol).
        Keeps ``_curve_key`` set so wavelength toggles can refresh this curve
        until the next power step begins.
        """
        if not self._has_mpl:
            return

        self._curve_key = (laser, lpwr)
        self._curve_x = list(ctrl_vals)
        self._curve_y = list(powers)
        self._draw_curve(laser, lpwr, ctrl_vals, powers)

        try:
            amplitude = float(max(powers))
        except (TypeError, ValueError):
            return
        self._amplitudes.setdefault(laser, {})[lpwr] = amplitude
        self._rebuild_toggles()
        self._redraw_amplitudes()


# ---------------------------------------------------------------------------
# Tab base class
# ---------------------------------------------------------------------------


class _MonetTab(QWidget):
    """Base for the tabs embedded in :class:`MonetWidget`.

    ``MonetWidget`` calls ``set_pc(pc)`` on *every* tab when a microscope
    connects, so a tab that ignores the live connection (e.g. the Doctor tab)
    must still provide the method — otherwise the connect slot raises and PyQt6
    aborts the process. The default is a no-op; tabs that use the connection
    override it. This makes the tab/connection contract structural rather than
    a per-class convention.
    """

    def set_pc(self, pc):
        """Bind (or re-bind) the calibration-protocol object; no-op default."""


# ---------------------------------------------------------------------------
# Tab 1 — Calibrate
# ---------------------------------------------------------------------------


class CalibrateTab(_MonetTab):
    """Tab for running calibration protocols."""

    # Status messages are emitted via the `status` signal so the tab can be
    # embedded anywhere — the host connects it to its own status bar.
    status = pyqtSignal(str, int)
    calibration_started = pyqtSignal()
    calibration_finished = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._pc = None
        self._worker = None
        self._discard_worker = None  # keep alive to prevent GC
        self._history_worker = None  # keep alive to prevent GC
        self._verify_worker = None  # keep alive to prevent GC
        self._regen_worker = None  # keep alive to prevent GC
        self._pm_available = True
        self._last_model_summary = None  # per-model verify residuals
        self._checkboxes = {}
        # Latest outlier report from CalibrationPlots (list of dicts).
        self._flagged_report = []
        self._build_ui()

    def _emit_status(self, msg, timeout_ms=0):
        """Emit a status message; ``timeout_ms=0`` means persistent."""
        self.status.emit(msg, timeout_ms)

    _MODEL_CHOICES = [
        ("Sinusoidal", "sinus"),
        ("Linear", "linear"),
        ("Polynomial (deg 3)", "poly deg 3"),
        ("Polynomial (deg 4)", "poly deg 4"),
        ("Polynomial (deg 5)", "poly deg 5"),
        ("Polynomial (deg 6)", "poly deg 6"),
        ("Spline (smoothing)", "spline"),
    ]

    def _build_ui(self):
        layout = QVBoxLayout(self)

        # Analysis model — shows the model in use and lets it be changed.
        model_row = QHBoxLayout()
        model_row.addWidget(QLabel("Analysis model:"))
        self._model_combo = QComboBox()
        for label, key in self._MODEL_CHOICES:
            self._model_combo.addItem(label, key)
        self._model_combo.setToolTip(
            "The attenuation-curve model fit during calibration. Changing it "
            "invalidates the current calibration (all lasers); recalibrate to "
            "apply. Persisted to the microscope's config."
        )
        self._model_combo.currentIndexChanged.connect(
            self._on_model_combo_changed
        )
        model_row.addWidget(self._model_combo)
        self._btn_set_default = QPushButton("Set as default")
        self._btn_set_default.setEnabled(False)
        self._btn_set_default.setToolTip(
            "Persist the selected model as this microscope's default (written "
            "to the config file, loaded on the next start)."
        )
        self._btn_set_default.clicked.connect(self._on_set_default_model)
        model_row.addWidget(self._btn_set_default)
        model_row.addStretch()
        layout.addLayout(model_row)

        # Wavelength selection group
        self._wl_group = QGroupBox("Wavelengths to calibrate")
        self._wl_layout = QVBoxLayout()
        self._wl_group.setLayout(self._wl_layout)

        btn_row = QHBoxLayout()
        btn_select_all = QPushButton("Select all")
        btn_deselect_all = QPushButton("Deselect all")
        btn_select_all.clicked.connect(self._select_all)
        btn_deselect_all.clicked.connect(self._deselect_all)
        btn_row.addWidget(btn_select_all)
        btn_row.addWidget(btn_deselect_all)
        btn_row.addStretch()
        self._wl_layout.addLayout(btn_row)

        layout.addWidget(self._wl_group)

        # Multi-laser checkbox
        self._multi_cb = QCheckBox(
            "Multi-laser mode (keep other lasers on during calibration)"
        )
        self._multi_cb.setChecked(False)
        self._multi_cb.setToolTip(
            "When unchecked, all lasers are switched off before the run and "
            "each laser is switched off again once its calibration is done, "
            "so only the laser being calibrated is ever on."
        )
        layout.addWidget(self._multi_cb)

        # Power-meter position — mirrors the Set Power tab's dropdown so the
        # two surfaces present the same control (see SetPowerTab._pm_pos_combo).
        pm_row = QHBoxLayout()
        pm_row.addWidget(QLabel("Powermeter position:"))
        self._pm_pos_combo = QComboBox()
        self._pm_pos_combo.addItem("Back focal plane (BFP)", POWERMETER_BFP)
        self._pm_pos_combo.addItem("Sample plane", POWERMETER_SAMPLE)
        self._pm_pos_combo.setToolTip(
            "Where the power meter is physically positioned for this "
            "calibration run. For the back focal plane (BFP) the beampath is "
            "moved to the BFP powermeter position; an objective transmission "
            "factor is computed if both sample-plane and BFP calibrations "
            "exist for the same day."
        )
        pm_row.addWidget(self._pm_pos_combo)
        pm_row.addStretch()
        layout.addLayout(pm_row)

        # Free-text comment stored with every calibration of this run.
        comment_row = QHBoxLayout()
        comment_row.addWidget(QLabel("Comment:"))
        self._comment_edit = QLineEdit()
        self._comment_edit.setPlaceholderText(
            "optional note for this run, e.g. 'laser status orange today'"
        )
        self._comment_edit.setToolTip(
            "Free-text note saved alongside every calibration written in this "
            "run (visible in the Database tab)."
        )
        comment_row.addWidget(self._comment_edit)
        layout.addLayout(comment_row)

        # Progress bar
        self._progress = QProgressBar()
        self._progress.setFormat("Waiting…")
        self._progress.setValue(0)
        layout.addWidget(self._progress)

        # Lower half — log on the left, live plots on the right
        self._log = QTextEdit()
        self._log.setReadOnly(True)
        self._log.setFont(QFont("Courier", 9))
        # The two side-by-side canvases have wide size hints; without a floor
        # the splitter would squeeze the log down to an unreadable column.
        self._log.setMinimumWidth(240)
        self._plots = CalibrationPlots()
        self._plots.flagged_changed.connect(self._on_flagged_changed)

        lower = QSplitter(Qt.Orientation.Horizontal)
        lower.addWidget(self._log)
        lower.addWidget(self._plots)
        lower.setStretchFactor(0, 1)
        lower.setStretchFactor(1, 2)
        lower.setSizes([320, 640])
        lower.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding
        )
        layout.addWidget(lower, 1)

        # Flagged-points panel — populated when the amplitude vs. laser-power
        # trend has outliers (single failed calibrations). Hidden otherwise.
        self._flagged_group = QGroupBox(
            "Flagged calibrations (off the linear amplitude trend)"
        )
        self._flagged_group.setToolTip(
            "Points whose measured amplitude strays from the expected linear "
            "relationship with laser power — usually a failed single "
            "calibration. Tick the ones to act on, then discard them or "
            "re-measure them in place."
        )
        fl_layout = QVBoxLayout()
        self._flagged_list = QListWidget()
        self._flagged_list.setMaximumHeight(110)
        fl_layout.addWidget(self._flagged_list)
        fl_btn_row = QHBoxLayout()
        self._btn_discard_flagged = QPushButton("Discard selected")
        self._btn_discard_flagged.setToolTip(
            "Delete the ticked calibration records from the database. The "
            "points stay listed so you can then re-measure them."
        )
        self._btn_discard_flagged.clicked.connect(self._on_discard_flagged)
        self._btn_recal_flagged = QPushButton("Re-measure selected")
        self._btn_recal_flagged.setToolTip(
            "Re-measure exactly the ticked wavelength / power points "
            "(replacing any existing records for them)."
        )
        self._btn_recal_flagged.clicked.connect(self._on_recalibrate_flagged)
        fl_btn_row.addWidget(self._btn_discard_flagged)
        fl_btn_row.addWidget(self._btn_recal_flagged)
        fl_btn_row.addStretch()
        fl_layout.addLayout(fl_btn_row)
        self._flagged_group.setLayout(fl_layout)
        self._flagged_group.setVisible(False)
        layout.addWidget(self._flagged_group)

        # Start / Cancel / Discard buttons
        btn_row2 = QHBoxLayout()
        self._btn_start = QPushButton("Start")
        self._btn_cancel = QPushButton("Cancel")
        self._btn_cancel.setEnabled(False)
        self._btn_discard = QPushButton("Discard")
        self._btn_discard.setEnabled(False)
        self._btn_discard.setToolTip(
            "Delete the calibration records written by the last run from "
            "the database."
        )
        self._btn_verify = QPushButton("Verify")
        self._btn_verify.setEnabled(False)
        self._btn_verify.setToolTip(
            "Re-measure a few attenuator angles at each calibrated laser "
            "power and compare to the fitted model. A fresh cross-check that "
            "catches drift and laser-power-setting effects the fit residual "
            "cannot."
        )
        self._btn_compare = QPushButton("Compare models")
        self._btn_compare.setEnabled(False)
        self._btn_compare.setToolTip(
            "Fit the sinusoidal and polynomial (deg 3–6) models to the worst "
            "calibration curve and report each one's residual, so you can pick "
            "the model that best describes this attenuator."
        )
        self._btn_apply_model = QPushButton("Apply best model + recal")
        self._btn_apply_model.setEnabled(False)
        self._btn_apply_model.setToolTip(
            "Switch this microscope's analysis model to the best one (by fresh "
            "verify residual if available, else fit residual) and recalibrate."
        )
        self._btn_regenerate = QPushButton("Regenerate plots")
        self._btn_regenerate.setToolTip(
            "Re-save the calibration plots and power-measurement tables from "
            "the latest stored calibrations (no hardware, no re-measuring), "
            "into the per-view subfolders of the calibration-plot folder."
        )
        self._btn_start.clicked.connect(self._on_start)
        self._btn_cancel.clicked.connect(self._on_cancel)
        self._btn_discard.clicked.connect(self._on_discard)
        self._btn_verify.clicked.connect(self._on_verify)
        self._btn_compare.clicked.connect(self._on_compare_models)
        self._btn_apply_model.clicked.connect(self._on_apply_best_model)
        self._btn_regenerate.clicked.connect(self._on_regenerate_plots)
        btn_row2.addWidget(self._btn_start)
        btn_row2.addWidget(self._btn_cancel)
        btn_row2.addWidget(self._btn_discard)
        btn_row2.addWidget(self._btn_verify)
        btn_row2.addWidget(self._btn_compare)
        btn_row2.addWidget(self._btn_apply_model)
        btn_row2.addWidget(self._btn_regenerate)
        btn_row2.addStretch()
        layout.addLayout(btn_row2)

    @staticmethod
    def _fit_quality_text(q, prefix="Fit quality"):
        """One-line summary of a _fit_quality dict for the calibration log."""
        txt = "{}: RMS {:.1f}%, max {:.1f}% at {:.2f}".format(
            prefix, q["rms_pct"], q["max_pct"], q["max_at"]
        )
        drift = q.get("drift_pct")
        if isinstance(drift, (int, float)) and drift == drift:
            txt += ", drift {:+.1f}%".format(drift)
        if q["rms_pct"] > 5.0:
            txt += "  ⚠ model may not fit well — a set power can deviate by a"
            txt += " similar amount"
        return txt

    def set_pc(self, pc):
        self._pc = pc
        self._rebuild_checkboxes()
        self._plots.clear()
        # Drop history overlaid from any previous connection.
        self._plots.set_history({})
        self._update_discard_enabled()
        if pc is not None:
            self._sync_model_combo()
        has_beampath = (
            pc is not None
            and hasattr(pc, "instrument")
            and hasattr(pc.instrument, "use_beampath")
            and pc.instrument.use_beampath
        )
        # Without a beam path the BFP position cannot be reached, so pin the
        # selector to the sample plane and disable it.
        self._pm_pos_combo.setEnabled(has_beampath)
        if not has_beampath:
            idx = self._pm_pos_combo.findData(POWERMETER_SAMPLE)
            if idx >= 0:
                self._pm_pos_combo.setCurrentIndex(idx)
        self._update_verify_enabled()

    def _rebuild_checkboxes(self):
        # Remove old checkboxes (keep the button row at index 0)
        while self._wl_layout.count() > 1:
            item = self._wl_layout.takeAt(1)
            if item.widget():
                item.widget().deleteLater()

        self._checkboxes.clear()

        if self._pc is None:
            return

        if hasattr(self._pc, "protocol") and self._pc.protocol:
            for laser in self._pc.protocol["laser_sequence"]:
                try:
                    enabled = self._pc.instrument.lasers[laser].enabled
                    state_str = "ON" if enabled else "off"
                except Exception:
                    state_str = "?"
                cb = QCheckBox(f"{laser} nm  [{state_str}]")
                cb.setChecked(True)
                self._checkboxes[laser] = cb
                self._wl_layout.addWidget(cb)
        else:
            # 1D microscope — single disabled placeholder
            try:
                wl = self._pc.instrument.config["index"].get(
                    "wavelength [nm]", "?"
                )
            except Exception:
                wl = "?"
            cb = QCheckBox(f"{wl} nm  (single-wavelength mode)")
            cb.setChecked(True)
            cb.setEnabled(False)
            self._wl_layout.addWidget(cb)

    def _select_all(self):
        for cb in self._checkboxes.values():
            cb.setChecked(True)

    def _deselect_all(self):
        for cb in self._checkboxes.values():
            cb.setChecked(False)

    def _selected_lasers(self):
        return [
            laser for laser, cb in self._checkboxes.items() if cb.isChecked()
        ]

    def _on_start(self):
        if self._pc is None:
            QMessageBox.warning(
                self, "Not connected", "Connect to a microscope first."
            )
            return

        comment = self._comment_edit.text().strip() or None

        # 1D mode
        if not (hasattr(self._pc, "protocol") and self._pc.protocol):
            self._log.append("Starting 1D calibration…")
            self._emit_status("Running 1D calibration…")
            self._btn_discard.setEnabled(False)
            self._plots.clear()
            self._pc.reset_saved_calibrations()
            try:
                ctrl_vals, powers = self._pc.calibrate(comment=comment)
                laser = self._pc.instrument.config["index"].get(
                    "wavelength [nm]", ""
                )
                lpwr = self._pc.instrument.config["index"].get(
                    "laser_power [mW]", ""
                )
                self._plots.add_curve(laser, lpwr, ctrl_vals, powers)
                self._log.append("Done.")
                q = getattr(self._pc, "last_fit_quality", None)
                if q:
                    self._log.append(self._fit_quality_text(q))
                self._emit_status("Calibration complete.", 5000)
            except Exception as exc:
                QMessageBox.critical(self, "Error", str(exc))
                self._emit_status("Calibration failed.", 5000)
            self._btn_discard.setEnabled(bool(self._pc.saved_calibrations))
            self._update_verify_enabled()
            return

        selected = self._selected_lasers()
        if not selected:
            QMessageBox.warning(
                self, "No wavelengths", "Select at least one wavelength."
            )
            return

        self._log.clear()
        self._plots.clear()
        self._log.append(f"Starting calibration for lasers: {selected}")
        self._progress.setValue(0)
        self._progress.setFormat("Starting…")
        self._btn_start.setEnabled(False)
        self._btn_cancel.setEnabled(True)
        self._btn_discard.setEnabled(False)
        self._btn_regenerate.setEnabled(False)
        self._emit_status("Calibration running…")

        self.calibration_started.emit()
        self._launch_calibration(selected)

    def _launch_calibration(self, selected, power_filter=None):
        """Start a calibration worker for ``selected`` lasers.

        ``power_filter`` ({laser: [powers]}) restricts the run to specific
        power points — used when re-measuring flagged calibrations.
        """
        powermeter_type = self._pm_pos_combo.currentData() or POWERMETER_SAMPLE
        comment = self._comment_edit.text().strip() or None
        # Overlay previous runs so the operator can watch for drift.
        self._load_history_async(selected, powermeter_type)
        self._worker = CalibrationWorker(
            self._pc,
            laser_filter=selected,
            powermeter_type=powermeter_type,
            manage_laser_state=not self._multi_cb.isChecked(),
            power_filter=power_filter,
            comment=comment,
        )
        self._worker.progress.connect(self._on_progress)
        self._worker.point.connect(self._plots.add_point)
        self._worker.curve.connect(self._plots.add_curve)
        self._worker.log_message.connect(self._log.append)
        self._worker.finished.connect(self._on_finished)
        self._worker.error.connect(self._on_error)
        self._worker.start()
        # Now that a run is in progress, the flag actions are disabled.
        self._update_flagged_buttons()

    def _load_history_async(self, lasers, powermeter_type):
        """Load recent runs' amplitude curves and overlay them (background)."""
        if self._pc is None:
            return
        try:
            cfg = self._pc.instrument.config
            device = cfg["index"].get("name")
            ana_cfg = cfg["analysis"]
            db_fname = cfg["database"]
        except Exception:
            return
        if not device:
            return
        # Match the selected lasers by numeric wavelength — the database may
        # store the wavelength as int or float, so a string compare would miss.
        keep = set()
        for las in lasers:
            try:
                keep.add(float(las))
            except (TypeError, ValueError):
                pass

        def _do():
            all_hist = io.load_calibration_history(
                db_fname, device, powermeter_type=powermeter_type
            )
            if keep:
                return {
                    wl: runs for wl, runs in all_hist.items() if wl in keep
                }
            return all_hist

        def _on_result(history):
            self._plots.set_history(history or {}, ana_cfg)
            self._history_worker = None

        def _on_hist_error(msg):
            logger.debug("amplitude history load failed: %s", msg)
            self._history_worker = None

        worker = GenericWorker(_do)
        worker.result.connect(_on_result)
        worker.error.connect(_on_hist_error)
        self._history_worker = worker
        worker.start()

    def _on_cancel(self):
        if self._worker:
            self._worker.request_cancel()
            self._btn_cancel.setEnabled(False)
            self._emit_status("Cancelling calibration…")

    def _on_progress(self, step, total, laser, lpwr):
        self._progress.setMaximum(total)
        self._progress.setValue(step)
        self._progress.setFormat(f"{laser} nm / {lpwr} mW  ({step}/{total})")
        self._emit_status(
            f"Calibrating: laser {laser} nm at {lpwr} mW  ({step}/{total})"
        )

    def _on_finished(self):
        self._log.append("Calibration complete.")
        fqs = getattr(self._pc, "fit_qualities", None) or {}
        if fqs:
            (laser, lpwr), q = max(
                fqs.items(), key=lambda kv: kv[1]["rms_pct"]
            )
            self._log.append(
                self._fit_quality_text(
                    q,
                    prefix="Fit quality (worst: {} nm @ {} mW)".format(
                        laser, lpwr
                    ),
                )
            )
        self._progress.setFormat("Done")
        self._btn_start.setEnabled(True)
        self._btn_cancel.setEnabled(False)
        self._btn_regenerate.setEnabled(True)
        self._update_discard_enabled()
        self._worker = None
        self._update_flagged_buttons()
        self._update_verify_enabled()
        self._emit_status("Calibration complete.", 5000)
        self.calibration_finished.emit()

    def _on_error(self, msg):
        self._log.append(f"ERROR: {msg}")
        QMessageBox.critical(self, "Calibration error", msg)
        self._btn_start.setEnabled(True)
        self._btn_cancel.setEnabled(False)
        self._btn_regenerate.setEnabled(True)
        # A run that failed part-way may still have written records; let the
        # user discard those.
        self._update_discard_enabled()
        self._worker = None
        self._update_flagged_buttons()
        self._emit_status(f"Calibration error: {msg}", 5000)
        self.calibration_finished.emit()

    def _update_discard_enabled(self):
        saved = getattr(self._pc, "saved_calibrations", None)
        self._btn_discard.setEnabled(bool(saved))

    # ── Flagged (outlier) calibration points ──────────────────────────────
    def _on_flagged_changed(self, report):
        """Rebuild the flagged-points list from the plot's outlier report."""
        self._flagged_report = list(report or [])
        self._flagged_list.clear()
        for entry in self._flagged_report:
            laser = entry["laser"]
            lpwr = entry["lpwr"]
            pct = entry.get("residual_frac", 0.0) * 100.0
            item = QListWidgetItem(
                "{} nm @ {:g} mW  ({:.0f}% off trend)".format(laser, lpwr, pct)
            )
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked)
            item.setData(Qt.ItemDataRole.UserRole, (laser, lpwr))
            self._flagged_list.addItem(item)
        self._flagged_group.setVisible(bool(self._flagged_report))
        self._update_flagged_buttons()

    def _update_flagged_buttons(self):
        # Only actionable when idle (no run in progress) and something is
        # flagged.
        enabled = self._worker is None and bool(self._flagged_report)
        self._btn_discard_flagged.setEnabled(enabled)
        self._btn_recal_flagged.setEnabled(enabled)

    def _checked_flagged(self):
        """Return the ticked flagged points as ``[(laser, lpwr), ...]``."""
        out = []
        for i in range(self._flagged_list.count()):
            item = self._flagged_list.item(i)
            if item.checkState() == Qt.CheckState.Checked:
                out.append(item.data(Qt.ItemDataRole.UserRole))
        return out

    def _flagged_to_records(self, targets):
        """Map ``(laser, lpwr)`` targets to this run's DB index records."""

        def _fnum(v):
            try:
                return float(v)
            except (TypeError, ValueError):
                return None

        want = {(str(las), _fnum(lpwr)) for las, lpwr in targets}
        saved = list(getattr(self._pc, "saved_calibrations", None) or [])
        matched = []
        for rec in saved:
            key = (str(rec.get(LASER_TAG)), _fnum(rec.get(POWER_TAG)))
            if key in want:
                matched.append(rec)
        return matched

    def _on_discard_flagged(self):
        targets = self._checked_flagged()
        if not targets:
            QMessageBox.information(
                self, "Nothing ticked", "Tick the point(s) to discard."
            )
            return
        records = self._flagged_to_records(targets)
        if not records:
            QMessageBox.information(
                self,
                "No records",
                "Could not match the flagged points to records from the "
                "last run. They may already have been removed.",
            )
            return
        reply = QMessageBox.question(
            self,
            "Discard flagged",
            f"Delete {len(records)} flagged calibration record(s) from the "
            "database?\nThis cannot be undone.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        self._delete_records_async(records, then_recalibrate=None)

    def _on_recalibrate_flagged(self):
        targets = self._checked_flagged()
        if not targets:
            QMessageBox.information(
                self, "Nothing ticked", "Tick the point(s) to re-measure."
            )
            return
        # Any still-present records for these points are deleted first so the
        # re-measurement does not leave a stale duplicate; if they were already
        # discarded this is simply a no-op.
        records = self._flagged_to_records(targets)
        reply = QMessageBox.question(
            self,
            "Re-measure flagged",
            "Re-measure {} flagged point(s) now?".format(len(targets)),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        self._delete_records_async(records, then_recalibrate=targets)

    def _delete_records_async(self, records, then_recalibrate=None):
        """Delete ``records`` in the background, optionally recalibrating."""
        db_fname = self._pc.instrument.config["database"]

        def _do():
            deleted = 0
            for index in records:
                deleted += io.delete_calibration(db_fname, index) or 0
            return deleted

        def _on_result(deleted):
            self._log.append(f"Discarded {deleted} flagged record(s).")
            self._emit_status(f"Discarded {deleted} flagged record(s).", 5000)
            # Drop the deleted records from this run's undo list.
            remaining = [
                r
                for r in (self._pc.saved_calibrations or [])
                if r not in records
            ]
            self._pc.saved_calibrations = remaining

        def _on_err(msg):
            self._log.append(f"ERROR discarding flagged: {msg}")
            QMessageBox.critical(self, "Discard error", msg)

        def _on_done():
            self._discard_worker = None
            self._update_discard_enabled()
            if then_recalibrate:
                self._recalibrate_points(then_recalibrate)
            else:
                # Keep the discarded points on the plot / in the flagged list
                # so they stay selectable — the user can then click
                # "Re-measure selected" to re-acquire them. (They are only
                # removed from the plot once they are actually re-measured on
                # the linear trend.)
                self._btn_start.setEnabled(True)
                self._update_flagged_buttons()

        self._btn_start.setEnabled(False)
        self._btn_discard_flagged.setEnabled(False)
        self._btn_recal_flagged.setEnabled(False)

        worker = GenericWorker(_do)
        worker.result.connect(_on_result)
        worker.error.connect(_on_err)
        worker.finished.connect(_on_done)
        self._discard_worker = worker
        worker.start()

    def _recalibrate_points(self, targets):
        """Re-measure the given ``(laser, lpwr)`` points in place."""
        power_filter = {}
        for laser, lpwr in targets:
            power_filter.setdefault(laser, []).append(lpwr)
        lasers = list(power_filter.keys())
        self._log.append(
            "Recalibrating: "
            + ", ".join(
                "{} nm @ {} mW".format(las, ", ".join(str(p) for p in ps))
                for las, ps in power_filter.items()
            )
        )
        self._progress.setValue(0)
        self._progress.setFormat("Recalibrating…")
        self._btn_start.setEnabled(False)
        self._btn_cancel.setEnabled(True)
        self._btn_discard.setEnabled(False)
        self._emit_status("Recalibrating flagged points…")
        self.calibration_started.emit()
        self._launch_calibration(lasers, power_filter=power_filter)

    def _on_discard(self):
        """Delete the records written by the last calibration run."""
        records = list(getattr(self._pc, "saved_calibrations", None) or [])
        if not records:
            self._btn_discard.setEnabled(False)
            return

        reply = QMessageBox.question(
            self,
            "Discard calibration",
            f"Delete the {len(records)} calibration record(s) written by the "
            "last run from the database?\nThis cannot be undone.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return

        db_fname = self._pc.instrument.config["database"]

        def _do():
            deleted = 0
            for index in records:
                deleted += io.delete_calibration(db_fname, index) or 0
            return deleted

        def _on_result(deleted):
            self._pc.reset_saved_calibrations()
            self._log.append(f"Discarded {deleted} calibration record(s).")
            self._emit_status(
                f"Discarded {deleted} calibration record(s).", 5000
            )

        def _on_error(msg):
            self._log.append(f"ERROR discarding calibration: {msg}")
            QMessageBox.critical(self, "Discard error", msg)
            self._emit_status(f"Discard failed: {msg}", 5000)

        def _on_finished():
            self._btn_start.setEnabled(True)
            self._update_discard_enabled()
            self._discard_worker = None

        self._btn_start.setEnabled(False)
        self._btn_discard.setEnabled(False)
        self._emit_status("Discarding calibration…")

        worker = GenericWorker(_do)
        worker.result.connect(_on_result)
        worker.error.connect(_on_error)
        worker.finished.connect(_on_finished)
        self._discard_worker = worker
        worker.start()

    def set_powermeter_available(self, available):
        """Enable or disable calibration controls per powermeter state.

        ``available`` is tri-state: ``True`` / ``False`` / ``None`` (not yet
        probed). Controls are disabled for both ``None`` and ``False``, but the
        log warning is only emitted for a *confirmed* ``False`` — logging it
        during the pending ``None`` window would leave a spurious warning on
        every successful connect (the probe usually resolves to available)."""
        enabled = bool(available)
        self._pm_available = enabled
        self._btn_start.setEnabled(enabled)
        self._update_verify_enabled()
        if available is False:
            self._log.append(
                "WARNING: PowerMeter not available. Calibration is disabled."
            )

    def _update_verify_enabled(self):
        """Enable Verify only when calibrated and the meter is available."""
        calibrated = bool(
            self._pc is not None
            and getattr(self._pc, "instrument", None) is not None
            and getattr(self._pc.instrument, "is_calibrated", False)
        )
        self._btn_verify.setEnabled(calibrated and self._pm_available)
        has_curves = bool(
            self._pc is not None
            and (
                getattr(self._pc, "last_curves", None)
                or getattr(self._pc, "last_curve", None) is not None
            )
        )
        self._btn_compare.setEnabled(has_curves)
        self._btn_apply_model.setEnabled(has_curves)

    def _on_regenerate_plots(self):
        """Re-save plots/tables from the latest stored calibrations.

        Reads the database only (no hardware, no re-measuring) and writes the
        per-view subfolder outputs, so plots stay in sync with the stored
        calibrations without needing a fresh run.
        """
        if self._pc is None:
            return
        self._btn_regenerate.setEnabled(False)
        self._log.append(
            "Regenerating plots from the latest stored calibrations…"
        )
        self._emit_status("Regenerating calibration plots…")

        def _do():
            return self._pc.regenerate_plots()

        def _on_result(lasers):
            if lasers:
                self._log.append(
                    "Regenerated plots for: "
                    + ", ".join("{:d} nm".format(int(w)) for w in lasers)
                )
            else:
                self._log.append("No stored calibrations found to regenerate.")

        def _on_err(msg):
            self._log.append("ERROR: regenerate failed: " + msg)
            QMessageBox.critical(self, "Error", msg)

        def _on_done():
            self._btn_regenerate.setEnabled(True)
            self._regen_worker = None
            self._emit_status("Calibration plots regenerated.", 4000)

        worker = GenericWorker(_do)
        worker.result.connect(_on_result)
        worker.error.connect(_on_err)
        worker.finished.connect(_on_done)
        self._regen_worker = worker
        worker.start()

    def _on_verify(self):
        """Re-measure a few angles per laser power and compare to the model."""
        if self._pc is None:
            return

        pm_type = self._pm_pos_combo.currentData() or POWERMETER_SAMPLE

        def _do():
            return self._pc.verify_calibration(powermeter_type=pm_type)

        def _on_result(res):
            for p in res["points"]:
                lp = p["laser_power"]
                laser = p.get("laser")
                who = "{} nm ".format(laser) if laser is not None else ""
                who += "{} mW".format(lp) if lp is not None else "current"
                self._log.append(
                    "  verify {}: angle {:.2f} → measured {:.3f}, "
                    "predicted {:.3f}  ({:+.1f}%)".format(
                        who,
                        p["angle"],
                        p["measured"],
                        p["predicted"],
                        p["dev_pct"],
                    )
                )
            self._log.append(
                "Verification: RMS {:.1f}%, max |dev| {:.1f}% over {} "
                "point(s).".format(
                    res["rms_pct"], res["max_pct"], len(res["points"])
                )
            )
            ms = res.get("model_summary") or {}
            self._last_model_summary = ms or None
            if ms:
                self._log.append("Per-model (fit RMS vs fresh-verify RMS):")
                for name, s in sorted(
                    ms.items(), key=lambda kv: kv[1]["verify_rms_pct"]
                ):
                    self._log.append(
                        "  {:<12s} fit {:.1f}%  →  verify {:.1f}%".format(
                            name, s["fit_rms_pct"], s["verify_rms_pct"]
                        )
                    )
                vr = [
                    s["verify_rms_pct"]
                    for s in ms.values()
                    if s["verify_rms_pct"] == s["verify_rms_pct"]
                ]
                if len(vr) >= 2:
                    spread = max(vr) - min(vr)
                    best = min(
                        ms.items(), key=lambda kv: kv[1]["verify_rms_pct"]
                    )
                    if spread < 2.0:
                        self._log.append(
                            "→ All models verify within {:.1f}% — points at "
                            "repeatability/drift, not the model.".format(
                                spread
                            )
                        )
                    else:
                        self._log.append(
                            "→ '{}' verifies best ({:.1f}%) — a better model "
                            "would help (model accuracy).".format(
                                best[0], best[1]["verify_rms_pct"]
                            )
                        )
            self._update_verify_enabled()
            self._emit_status(
                "Verification: RMS {:.1f}%, max {:.1f}%".format(
                    res["rms_pct"], res["max_pct"]
                ),
                8000,
            )

        def _on_error(msg):
            self._log.append(f"ERROR verifying calibration: {msg}")
            QMessageBox.critical(self, "Verify error", msg)
            self._emit_status(f"Verify failed: {msg}", 5000)

        def _on_finished():
            self._btn_start.setEnabled(self._pm_available)
            self._update_verify_enabled()
            self._verify_worker = None

        self._btn_start.setEnabled(False)
        self._btn_verify.setEnabled(False)
        self._log.append("Verifying calibration (re-measuring angles)…")
        self._emit_status("Verifying calibration…")

        worker = GenericWorker(_do)
        worker.result.connect(_on_result)
        worker.error.connect(_on_error)
        worker.finished.connect(_on_finished)
        self._verify_worker = worker
        worker.start()

    def _all_curves(self):
        """Every raw calibration curve from this session as ``[(x, y), ...]``.

        All (wavelength, power) curves for a protocol run, or the single 1D
        curve; empty if none are available.
        """
        curves = getattr(self._pc, "last_curves", None)
        if curves:
            return list(curves.values())
        cur = getattr(self._pc, "last_curve", None)
        return [cur] if cur is not None else []

    def _on_compare_models(self):
        """Rank models pooled across all calibration curves (all λ / powers)."""
        if self._pc is None:
            return
        curves = self._all_curves()
        if not curves:
            self._log.append("No calibration curve available to compare.")
            return
        ana_cfg = self._pc.instrument.config["analysis"]["init_kwargs"]
        try:
            ranking = analysis.compare_models_multi(curves, ana_cfg)
        except Exception as exc:
            self._log.append("Compare models failed: {}".format(exc))
            return
        self._log.append(
            "Model comparison across {} curve(s):".format(len(curves))
        )
        for r in ranking:
            self._log.append(
                "  {:<12s} RMS {:.1f}%, max {:.1f}%".format(
                    r["model"], r["rms_pct"], r["max_pct"]
                )
            )
        if ranking:
            best = ranking[0]
            self._log.append(
                "Best fit: {} (RMS {:.1f}%). Use 'Apply best model + recal' "
                "to switch to it.".format(best["model"], best["rms_pct"])
            )

    def _on_apply_best_model(self):
        """Switch the analysis model to the best one and recalibrate."""
        if self._pc is None:
            return
        # Prefer the fresh-verify winner; else best fit pooled over all curves.
        best_name = None
        ms = self._last_model_summary
        if ms:
            best_name = min(ms, key=lambda k: ms[k]["verify_rms_pct"])
            basis = "verify"
        else:
            curves = self._all_curves()
            if not curves:
                self._log.append("No calibration curve available.")
                return
            ana_cfg = self._pc.instrument.config["analysis"]["init_kwargs"]
            try:
                ranking = analysis.compare_models_multi(curves, ana_cfg)
            except Exception as exc:
                self._log.append("Compare models failed: {}".format(exc))
                return
            if ranking:
                best_name = ranking[0]["model"]
            basis = "fit"
        if best_name is None:
            self._log.append("Could not determine a best model.")
            return

        reply = QMessageBox.question(
            self,
            "Apply model & recalibrate",
            "Switch this microscope's analysis model to '{}' (best by {} "
            "residual) and recalibrate?\nThis changes the model for all "
            "lasers and sets it as the default.".format(best_name, basis),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        self._apply_analysis_model(best_name, recalibrate=True, persist=True)

    def _apply_analysis_model(self, name, recalibrate=False, persist=False):
        """Switch the analysis model for this session, invalidating the old
        (different-model) calibration. Persists to config only if ``persist``;
        optionally recalibrates."""
        if self._pc is None:
            return False
        classpath, extra = analysis.model_spec(name)
        ana = self._pc.instrument.config["analysis"]
        new_kwargs = dict(ana.get("init_kwargs", {}))
        new_kwargs.pop("polydegree", None)
        new_kwargs.update(extra)
        ana["classpath"] = classpath
        ana["init_kwargs"] = new_kwargs
        try:
            self._pc.instrument.analyzer = load_class(classpath, new_kwargs)
        except Exception as exc:
            self._log.append(
                "Could not build model '{}': {}".format(name, exc)
            )
            return False
        # The old calibration was fit with a different model; invalidate it.
        self._pc.instrument.is_calibrated = False
        if persist:
            self._persist_default_model()
        self._sync_model_combo()
        if recalibrate:
            self._log.append("Applied model '{}'. Recalibrating…".format(name))
            self._on_start()
        else:
            self._log.append(
                "Model set to '{}' for this session. 'Set as default' to "
                "persist; recalibrate to apply.".format(name)
            )
        return True

    def _persist_default_model(self):
        """Write the current session analysis model to the config file."""
        scope = getattr(self._pc, "_microscope_name", None)
        ana = self._pc.instrument.config.get("analysis", {})
        try:
            written = set_config_analysis(scope, {**ana}) if scope else None
        except Exception as exc:
            written = None
            self._log.append(
                "Could not persist model to config: {}".format(exc)
            )
        if written:
            self._log.append(
                "Saved as default in config ({}).".format(written)
            )
        else:
            self._log.append(
                "Could not persist as default (no writable config)."
            )
        return written

    def _on_set_default_model(self):
        self._persist_default_model()
        self._annotate_model_combo()

    def _default_model_name(self):
        """The persisted-default model name for this microscope, or None."""
        scope = getattr(self._pc, "_microscope_name", None)
        if scope and scope in CONFIGS:
            ana = CONFIGS[scope].get("analysis", {})
            return analysis.model_name_from_config(
                ana.get("classpath"), ana.get("init_kwargs")
            )
        return None

    def _annotate_model_combo(self):
        """Mark the persisted-default option with '(default)'."""
        labels = {k: lbl for lbl, k in self._MODEL_CHOICES}
        default = self._default_model_name()
        for i in range(self._model_combo.count()):
            key = self._model_combo.itemData(i)
            base = labels.get(key, str(key))
            self._model_combo.setItemText(
                i, base + (" (default)" if key == default else "")
            )

    def _sync_model_combo(self):
        """Reflect the instrument's current analysis model in the combo."""
        if self._pc is None:
            return
        ana = self._pc.instrument.config.get("analysis", {})
        cur = analysis.model_name_from_config(
            ana.get("classpath"), ana.get("init_kwargs")
        )
        self._model_combo.blockSignals(True)
        idx = self._model_combo.findData(cur)
        if idx < 0:
            # Unrecognized model: show it as a read-only entry.
            self._model_combo.insertItem(0, cur, cur)
            idx = 0
        self._model_combo.setCurrentIndex(idx)
        self._model_combo.blockSignals(False)
        self._annotate_model_combo()
        self._btn_set_default.setEnabled(True)

    def _on_model_combo_changed(self, _idx):
        if self._pc is None:
            return
        name = self._model_combo.currentData()
        cur = analysis.model_name_from_config(
            self._pc.instrument.config.get("analysis", {}).get("classpath"),
            self._pc.instrument.config.get("analysis", {}).get("init_kwargs"),
        )
        if name == cur:
            return
        reply = QMessageBox.question(
            self,
            "Change analysis model",
            "Switch this microscope's analysis model to '{}' for this "
            "session?\nThis invalidates the current calibration (all "
            "lasers); recalibrate to apply. Use 'Set as default' to keep it "
            "after a restart.".format(name),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            self._sync_model_combo()  # revert selection
            return
        self._apply_analysis_model(name, recalibrate=False, persist=False)

    def cancel_worker_and_wait(self):
        if self._worker and self._worker.isRunning():
            self._worker.request_cancel()
            self._worker.wait(5000)


# ---------------------------------------------------------------------------
# Tab 2 — Adjust
# ---------------------------------------------------------------------------


class AdjustTab(_MonetTab):
    """Tab for direct attenuator and laser power adjustment.

    No laser selector — operations act on whichever laser is currently
    active in the instrument (``instrument.curr_laser``).
    """

    status = pyqtSignal(str, int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._pc = None
        self._active_worker = None  # keep alive to prevent GC
        self._build_ui()

    def _emit_status(self, msg, timeout_ms=0):
        self.status.emit(msg, timeout_ms)

    def _build_ui(self):
        layout = QVBoxLayout(self)

        # Refresh row
        refresh_row = QHBoxLayout()
        self._btn_refresh = QPushButton("Refresh")
        self._btn_refresh.setToolTip(
            "Re-read attenuator position and laser power from hardware"
        )
        self._btn_refresh.clicked.connect(self._on_refresh)
        refresh_row.addWidget(self._btn_refresh)
        refresh_row.addStretch()
        layout.addLayout(refresh_row)

        # Attenuator group
        att_group = QGroupBox("Attenuator")
        att_layout = QHBoxLayout()
        att_layout.addWidget(QLabel("Position:"))
        self._att_spin = QDoubleSpinBox()
        self._att_spin.setRange(-1e6, 1e6)
        self._att_spin.setDecimals(3)
        att_layout.addWidget(self._att_spin)
        self._btn_att_set = QPushButton("Set")
        self._btn_att_set.clicked.connect(self._on_att_set)
        self._btn_att_home = QPushButton("Home")
        self._btn_att_home.clicked.connect(self._on_att_home)
        att_layout.addWidget(self._btn_att_set)
        att_layout.addWidget(self._btn_att_home)
        att_layout.addStretch()
        att_group.setLayout(att_layout)
        layout.addWidget(att_group)

        # Laser power output group
        pwr_group = QGroupBox("Laser power output")
        pwr_layout = QHBoxLayout()
        pwr_layout.addWidget(QLabel("Power (mW):"))
        self._pwr_spin = QDoubleSpinBox()
        self._pwr_spin.setRange(0, 10000)
        self._pwr_spin.setDecimals(1)
        pwr_layout.addWidget(self._pwr_spin)
        self._btn_pwr_set = QPushButton("Set")
        self._btn_pwr_set.clicked.connect(self._on_pwr_set)
        pwr_layout.addWidget(self._btn_pwr_set)
        pwr_layout.addStretch()
        pwr_group.setLayout(pwr_layout)
        layout.addWidget(pwr_group)

        # Beampath controls
        bp_row = QHBoxLayout()
        self._btn_bp_open = QPushButton("Open beampath")
        self._btn_bp_close = QPushButton("Close beampath")
        self._btn_bp_open.clicked.connect(self._on_bp_open)
        self._btn_bp_close.clicked.connect(self._on_bp_close)
        bp_row.addWidget(self._btn_bp_open)
        bp_row.addWidget(self._btn_bp_close)
        bp_row.addStretch()
        layout.addLayout(bp_row)

        # Second attenuator (e.g. FW102C filter wheel). Hidden unless the
        # instrument has one configured (set_pc populates and reveals it).
        self._fw_group = QGroupBox("Second attenuator (filter wheel)")
        fw_layout = QHBoxLayout()
        fw_layout.addWidget(QLabel("Position:"))
        self._fw_combo = QComboBox()
        fw_layout.addWidget(self._fw_combo)
        self._btn_fw_set = QPushButton("Switch")
        self._btn_fw_set.clicked.connect(self._on_filter_set)
        fw_layout.addWidget(self._btn_fw_set)
        fw_layout.addStretch()
        self._fw_group.setLayout(fw_layout)
        self._fw_group.setVisible(False)
        layout.addWidget(self._fw_group)

        # Status
        self._status = QLabel("")
        layout.addWidget(self._status)
        layout.addStretch()

    def set_pc(self, pc):
        self._pc = pc
        if pc is None:
            return
        # Populate initial hardware values
        try:
            pos = pc.instrument.attenuator.curr_pos()
            if pos is not None:
                self._att_spin.setValue(float(pos))
        except Exception:
            pass
        self._populate_filter_positions(pc)
        try:
            laser = pc.instrument.curr_laser
            pwr = pc.instrument.lasers[laser].power
            if pwr is not None:
                self._pwr_spin.setValue(float(pwr))
        except Exception:
            pass
        # Overlay the last persisted settings for the current laser so the
        # user can restore them after a restart with a single Set. Populate
        # only — nothing is sent to the hardware here.
        try:
            saved = pc.instrument.saved_state(pc.instrument.curr_laser)
        except Exception:
            saved = None
        if saved:
            if saved.get("laser_power") is not None:
                self._pwr_spin.setValue(float(saved["laser_power"]))
            if saved.get("attenuator") is not None:
                self._att_spin.setValue(float(saved["attenuator"]))

    def _on_refresh(self):
        """Read attenuator position and laser power from hardware."""
        if self._pc is None:
            return

        def _do():
            result = {}
            try:
                pos = self._pc.instrument.attenuator.curr_pos()
                if pos is not None:
                    result["att_pos"] = float(pos)
            except Exception:
                pass
            try:
                laser = self._pc.instrument.curr_laser
                pwr = self._pc.instrument.lasers[laser].power
                if pwr is not None:
                    result["laser_pwr"] = float(pwr)
            except Exception:
                pass
            return result

        def _on_result(result):
            if "att_pos" in result:
                self._att_spin.setValue(result["att_pos"])
            if "laser_pwr" in result:
                self._pwr_spin.setValue(result["laser_pwr"])
            self._status.setText("Values refreshed.")
            self._emit_status("Ready", 2000)

        self._run_hw(_do, "Refreshing device values…", on_result=_on_result)

    # --- helpers for async hardware ops ---

    def _hw_buttons(self, enabled):
        for btn in (
            self._btn_att_set,
            self._btn_att_home,
            self._btn_pwr_set,
            self._btn_bp_open,
            self._btn_bp_close,
            self._btn_refresh,
        ):
            btn.setEnabled(enabled)

    def _run_hw(self, func, status_msg, on_done=None, on_result=None):
        """Run a hardware callable in a GenericWorker, updating status bar."""
        self._hw_buttons(False)
        self._emit_status(status_msg)

        worker = GenericWorker(func)

        def _on_success(val):
            if on_result:
                on_result(val)
            if on_done:
                on_done()

        def _on_error(msg):
            self._status.setText(f"Error: {msg}")
            self._emit_status(f"Error: {msg}", 5000)
            QMessageBox.critical(self, "Error", msg)

        def _on_finished():
            self._hw_buttons(True)
            self._active_worker = None

        worker.result.connect(_on_success)
        worker.error.connect(_on_error)
        worker.finished.connect(_on_finished)
        self._active_worker = worker
        worker.start()

    def _on_att_set(self):
        if self._pc is None:
            return
        pos = self._att_spin.value()

        def _do():
            self._pc.instrument.attenuator.set(pos)
            self._pc.instrument.record_state()

        def _done():
            self._status.setText(f"Attenuator set to {pos}.")
            self._emit_status("Ready", 2000)

        self._run_hw(_do, f"Setting attenuator to {pos}…", on_done=_done)

    def _on_att_home(self):
        if self._pc is None:
            return

        def _do():
            self._pc.instrument.attenuator.home()
            self._pc.instrument.record_state()

        def _done():
            self._status.setText("Attenuator homed.")
            self._emit_status("Ready", 2000)
            # Read back new position after homing
            try:
                pos = self._pc.instrument.attenuator.curr_pos()
                if pos is not None:
                    self._att_spin.setValue(float(pos))
            except Exception:
                pass

        self._run_hw(_do, "Homing attenuator…", on_done=_done)

    def _on_pwr_set(self):
        if self._pc is None:
            return
        pwr = self._pwr_spin.value()

        def _do():
            self._pc.instrument.laserpower = pwr
            self._pc.instrument.record_state()
            return self._pc.instrument.is_calibrated

        def _on_result(calibrated):
            if calibrated:
                self._status.setText(f"Laser power set to {pwr} mW.")
                self._emit_status("Ready", 2000)
            else:
                msg = (
                    f"Laser power set to {pwr} mW, but no calibration "
                    "exists for this power. The instrument is uncalibrated "
                    "until a calibrated power is selected or this power is "
                    "calibrated."
                )
                self._status.setText(msg)
                self._emit_status(msg, 5000)
                QMessageBox.warning(self, "Uncalibrated laser power", msg)

        self._run_hw(
            _do, f"Setting laser power to {pwr} mW…", on_result=_on_result
        )

    def _on_bp_open(self):
        if self._pc is None:
            return
        try:
            laser = self._pc.instrument.curr_laser
        except Exception:
            laser = None
        protocol = getattr(self._pc, "protocol", None) or {}
        bp_positions = (protocol.get("beampath") or {}).get(laser)
        if bp_positions is None:
            self._status.setText("No beampath config for current laser.")
            return

        def _do():
            self._pc.instrument.beampath.positions = bp_positions

        def _done():
            self._status.setText("Beampath opened.")
            self._emit_status("Ready", 2000)

        self._run_hw(_do, "Opening beampath…", on_done=_done)

    def _on_bp_close(self):
        if self._pc is None:
            return
        protocol = getattr(self._pc, "protocol", None) or {}
        end_pos = (protocol.get("beampath") or {}).get("end")
        if end_pos is None:
            self._status.setText("No beampath end position configured.")
            return

        def _do():
            self._pc.instrument.beampath.positions = end_pos

        def _done():
            self._status.setText("Beampath closed.")
            self._emit_status("Ready", 2000)

        self._run_hw(_do, "Closing beampath…", on_done=_done)

    def _populate_filter_positions(self, pc):
        """Reveal and fill the filter-wheel selector if one is configured."""
        inst = getattr(pc, "instrument", None)
        if inst is None or not getattr(inst, "has_secondary", False):
            self._fw_group.setVisible(False)
            return
        switchable = getattr(inst, "_secondary_mode", "fixed") == "switchable"
        positions = (
            list(getattr(inst, "_secondary_positions", []))
            if switchable
            else [getattr(inst, "_secondary_default", None)]
        )
        positions = [p for p in positions if p is not None]
        self._fw_combo.clear()
        for p in positions:
            self._fw_combo.addItem(str(p), p)
        current = getattr(inst, "_secondary_position", None)
        if current is not None:
            idx = self._fw_combo.findData(current)
            if idx >= 0:
                self._fw_combo.setCurrentIndex(idx)
        # In fixed mode there is nothing to switch between.
        self._btn_fw_set.setEnabled(switchable and len(positions) > 1)
        self._fw_group.setVisible(True)

    def _on_filter_set(self):
        if self._pc is None:
            return
        pos = self._fw_combo.currentData()
        if pos is None:
            return

        def _do():
            self._pc.instrument.switch_filter_position(int(pos))

        def _done():
            self._status.setText("Filter wheel at position {}.".format(pos))
            self._emit_status("Ready", 2000)

        self._run_hw(_do, "Switching filter wheel…", on_done=_done)


# ---------------------------------------------------------------------------
# Tab 3 — Set Power
# ---------------------------------------------------------------------------


class SetPowerTab(_MonetTab):
    """Tab for setting output power using calibration data."""

    status = pyqtSignal(str, int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._pc = None
        self._active_worker = None  # keep alive to prevent GC
        # All in-flight _run_hw workers, so a second action (e.g. the auto-off
        # timer firing mid-operation) can't drop the only reference to a still-
        # running QThread and trigger "QThread destroyed while running".
        self._hw_workers = set()
        self._cancel_feedback = False
        self._laser_state: dict = {}  # {laser: (pwr_value, mode_data)}
        self._last_bp_positions = None  # last-read beam-path positions
        self._expert = False
        self._build_ui()
        self.set_expert_view(self._expert)

    def _emit_status(self, msg, timeout_ms=0):
        self.status.emit(msg, timeout_ms)

    def set_expert_view(self, expert):
        """Show/hide advanced controls not meant for a regular user.

        Hidden in the normal view: the Pin-calibration and Backlash buttons,
        Refresh hardware state, and the direct Attenuator / Laser-power
        controls.
        """
        self._expert = bool(expert)
        for w in (
            self._btn_pin,
            self._btn_backlash,
            self._btn_hw_refresh,
            self._hw_att_group,
            self._hw_pwr_group,
            self._hw_sep,
        ):
            w.setVisible(self._expert)
        self._update_autooff_visibility()

    def _update_autooff_visibility(self):
        # Expert-only to arm, but stay visible while armed so the countdown and
        # Cancel button remain reachable even after leaving expert view.
        self._autooff_group.setVisible(
            self._expert or self._btn_autooff.isChecked()
        )

    def _build_ui(self):
        layout = QVBoxLayout(self)

        # Laser selector + on/off
        laser_row = QHBoxLayout()
        laser_row.addWidget(QLabel("Laser:"))
        self._laser_combo = QComboBox()
        self._laser_combo.currentIndexChanged.connect(self._on_laser_changed)
        laser_row.addWidget(self._laser_combo)
        self._btn_onoff = QPushButton("switch ON")
        self._btn_onoff.setCheckable(True)
        self._btn_onoff.clicked.connect(self._on_toggle_laser)
        laser_row.addWidget(self._btn_onoff)
        self._btn_allon = QPushButton("All lasers ON")
        self._btn_allon.clicked.connect(self._on_all_on)
        laser_row.addWidget(self._btn_allon)
        self._btn_alloff = QPushButton("All lasers OFF")
        self._btn_alloff.clicked.connect(self._on_all_off)
        laser_row.addWidget(self._btn_alloff)
        laser_row.addStretch()

        # Safety auto-off (expert-only): switch all lasers off after a set time
        # so they aren't left on overnight. Grouped and added at the right edge
        # of the laser row (after the stretch), right-aligned with the window.
        self._autooff_group = QWidget()
        ao = QHBoxLayout(self._autooff_group)
        ao.setContentsMargins(0, 0, 0, 0)
        ao.addWidget(QLabel("Auto-off after:"))
        self._autooff_hours = QDoubleSpinBox()
        self._autooff_hours.setRange(0.1, 24.0)
        self._autooff_hours.setSingleStep(0.5)
        self._autooff_hours.setDecimals(1)
        self._autooff_hours.setValue(8.0)
        self._autooff_hours.setSuffix(" h")
        ao.addWidget(self._autooff_hours)
        self._btn_autooff = QPushButton("Arm")
        self._btn_autooff.setCheckable(True)
        self._btn_autooff.setToolTip(
            "Switch every laser off automatically after this time (a safety "
            "cut-off). Re-arming resets the countdown."
        )
        self._btn_autooff.toggled.connect(self._on_autooff_toggled)
        ao.addWidget(self._btn_autooff)
        self._autooff_label = QLabel("")
        ao.addWidget(self._autooff_label)
        laser_row.addWidget(self._autooff_group)
        layout.addLayout(laser_row)
        self._autooff_deadline = None
        self._autooff_timer = QTimer(self)
        self._autooff_timer.setInterval(1000)
        self._autooff_timer.timeout.connect(self._autooff_tick)

        # Multi-laser checkbox
        self._multi_cb = QCheckBox(
            "Multi-laser mode (keep other lasers on when switching)"
        )
        self._multi_cb.setChecked(True)
        layout.addWidget(self._multi_cb)

        # ── Adjustment group box ──────────────────────────────────────────
        adj_group = QGroupBox("Power adjustment")
        adj_layout = QVBoxLayout()
        adj_group.setLayout(adj_layout)

        # Mode selector
        mode_row = QHBoxLayout()
        mode_row.addWidget(QLabel("Mode:"))
        self._mode_combo = QComboBox()
        self._mode_combo.addItem(
            "Combined: laser power + attenuator", "combined"
        )
        self._mode_combo.addItem(
            "Fixed laser power: adjust attenuator only", "fixed_laser"
        )
        self._mode_combo.addItem(
            "Fixed attenuator: adjust laser power only", "fixed_attenuator"
        )
        self._mode_combo.currentIndexChanged.connect(self._on_mode_changed)
        mode_row.addWidget(self._mode_combo)
        mode_row.addStretch()
        adj_layout.addLayout(mode_row)

        # Feedback control
        feedback_row = QHBoxLayout()
        self._feedback_cb = QCheckBox("Feedback control")
        feedback_row.addWidget(self._feedback_cb)
        feedback_row.addWidget(QLabel("  Max deviation:"))
        self._feedback_tol_spin = QDoubleSpinBox()
        self._feedback_tol_spin.setRange(0.1, 50.0)
        self._feedback_tol_spin.setDecimals(1)
        self._feedback_tol_spin.setValue(1.0)
        self._feedback_tol_spin.setSuffix(" %")
        feedback_row.addWidget(self._feedback_tol_spin)
        self._btn_pi_params = QPushButton("▶ PI parameters")
        self._btn_pi_params.setFlat(True)
        self._btn_pi_params.clicked.connect(self._toggle_pi_params)
        feedback_row.addWidget(self._btn_pi_params)
        feedback_row.addStretch()
        adj_layout.addLayout(feedback_row)

        # PI parameters panel (hidden by default)
        self._pi_panel = QWidget()
        pi_layout = QHBoxLayout(self._pi_panel)
        pi_layout.setContentsMargins(16, 0, 0, 0)
        pi_layout.addWidget(QLabel("Kp:"))
        self._kp_spin = QDoubleSpinBox()
        self._kp_spin.setRange(0.01, 5.0)
        self._kp_spin.setDecimals(2)
        self._kp_spin.setSingleStep(0.05)
        self._kp_spin.setValue(0.85)
        self._kp_spin.setToolTip(
            "Proportional gain — fraction of current error applied per step.\n"
            "Lower values converge more slowly but without overshoot."
        )
        pi_layout.addWidget(self._kp_spin)
        pi_layout.addWidget(QLabel("  Ki:"))
        self._ki_spin = QDoubleSpinBox()
        self._ki_spin.setRange(0.0, 2.0)
        self._ki_spin.setDecimals(3)
        self._ki_spin.setSingleStep(0.01)
        self._ki_spin.setValue(0.15)
        self._ki_spin.setToolTip(
            "Integral gain — accumulates past error to eliminate "
            "steady-state offset.\n"
            "Set to 0 to disable integral action."
        )
        pi_layout.addWidget(self._ki_spin)
        pi_layout.addWidget(QLabel("  Max iter:"))
        self._maxiter_spin = QSpinBox()
        self._maxiter_spin.setRange(3, 100)
        self._maxiter_spin.setValue(20)
        self._maxiter_spin.setToolTip(
            "Maximum correction iterations before the loop gives up. Raise it "
            "if the run stops before reaching the target."
        )
        pi_layout.addWidget(self._maxiter_spin)
        self._btn_suggest_pi = QPushButton("Suggest from last run")
        self._btn_suggest_pi.setEnabled(False)
        self._btn_suggest_pi.setToolTip(
            "Analyse the last feedback run and propose improved Kp / Ki / "
            "max-iterations."
        )
        self._btn_suggest_pi.clicked.connect(self._on_suggest_pi)
        pi_layout.addWidget(self._btn_suggest_pi)
        self._btn_autotune_pi = QPushButton("Auto-tune")
        self._btn_autotune_pi.setToolTip(
            "Actively probe the plant (a short open-loop step test around the "
            "target) to measure its gain and derive Kp / Ki directly, then "
            "confirm with a feedback run. Needs a power meter and fixed-laser "
            "mode. Unlike 'Suggest from last run', this does not rely on a "
            "previous run."
        )
        self._btn_autotune_pi.clicked.connect(self._on_autotune_pi)
        pi_layout.addWidget(self._btn_autotune_pi)
        pi_layout.addStretch()
        self._pi_panel.setVisible(False)
        adj_layout.addWidget(self._pi_panel)
        # Persist the PI gains across sessions: save on any edit (the load, in
        # set_pc, sets the spin boxes with signals blocked so loading does not
        # trigger a redundant save).
        self._kp_spin.valueChanged.connect(self._save_feedback_gains)
        self._ki_spin.valueChanged.connect(self._save_feedback_gains)
        self._maxiter_spin.valueChanged.connect(self._save_feedback_gains)
        # Trajectory + settings of the last feedback run, for _on_suggest_pi.
        self._last_feedback = None

        # Power range label
        self._range_label = QLabel("Range: N/A")
        adj_layout.addWidget(self._range_label)

        # Modeled power vs. attenuator angle (current laser / laser power),
        # with the current operating point marked. Built here but placed to the
        # right of the adjustment box (see below). Hover reads off the model;
        # a left-click sets that power.
        self._power_canvas = None
        self._plot_grid = None  # attenuator angles
        self._plot_power = None  # modeled sample-plane power (pin applied)
        self._hover_annot = None
        try:
            from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg
            from matplotlib.figure import Figure

            self._power_fig = Figure(figsize=(4.2, 3.0), tight_layout=True)
            self._power_ax = self._power_fig.add_subplot(111)
            self._power_canvas = FigureCanvasQTAgg(self._power_fig)
            self._power_canvas.setSizePolicy(
                QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding
            )
            self._power_canvas.setMinimumHeight(220)
            self._power_canvas.mpl_connect(
                "motion_notify_event", self._on_plot_hover
            )
            self._power_canvas.mpl_connect(
                "button_press_event", self._on_plot_click
            )
        except Exception:
            # Keep the three in lockstep: _update_power_plot() guards on
            # _power_canvas, so leaving it set while _power_ax is None would
            # crash on ax.clear().
            self._power_fig = self._power_ax = self._power_canvas = None

        # Laser-power slider (ticks at the calibrated preset levels), shown
        # between the controls and the plot. Drag previews the plot; the laser
        # power is set on the hardware only on release. Snaps to presets in
        # combined / fixed-laser mode, continuous in fixed-attenuator mode.
        self._power_slider_col = QVBoxLayout()
        self._power_slider_col.addWidget(
            QLabel("Laser\npower"), 0, Qt.AlignmentFlag.AlignHCenter
        )
        self._power_slider = PowerLevelSlider()
        self._power_slider.setEnabled(False)
        self._power_slider.setToolTip(
            "Laser power. Ticks mark the calibrated power levels. Snaps to a "
            "level in combined / fixed-laser mode; continuous in "
            "fixed-attenuator mode. Set on release."
        )
        self._power_slider.sliderMoved.connect(self._on_power_slider_moved)
        self._power_slider.sliderReleased.connect(
            self._on_power_slider_released
        )
        self._power_slider_col.addWidget(
            self._power_slider, 1, Qt.AlignmentFlag.AlignHCenter
        )
        self._power_level_label = QLabel("—")
        self._power_level_label.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        self._power_slider_col.addWidget(self._power_level_label)

        # Target power + Set button
        pwr_row = QHBoxLayout()
        pwr_row.addWidget(QLabel("Target power (mW):"))
        self._pwr_spin = QDoubleSpinBox()
        self._pwr_spin.setRange(0, 10000)
        self._pwr_spin.setDecimals(2)
        pwr_row.addWidget(self._pwr_spin)
        self._btn_set = QPushButton("Set")
        self._btn_set.clicked.connect(self._on_set_power)
        pwr_row.addWidget(self._btn_set)
        self._btn_cancel_feedback = QPushButton("Cancel")
        self._btn_cancel_feedback.clicked.connect(self._on_cancel_feedback)
        self._btn_cancel_feedback.setVisible(False)
        pwr_row.addWidget(self._btn_cancel_feedback)
        pwr_row.addStretch()
        adj_layout.addLayout(pwr_row)

        # The "Power adjustment" box is built here but added to the layout
        # further down, below the power-meter / beam-path setup controls, so
        # the physical setup sits on top and power adjustment sits lower.
        # ─────────────────────────────────────────────────────────────────

        # ── Powermeter position ───────────────────────────────────────────
        # Where the meter is physically placed. Drives whether raw readings are
        # projected to the sample plane via the objective transmission factor.
        # A shared label-column width left-aligns the controls of the three
        # setup rows (power-meter position, shutters & filters, turret).
        setup_label_w = 150
        pm_row = QHBoxLayout()
        pm_label = QLabel("Powermeter position:")
        pm_label.setFixedWidth(setup_label_w)
        pm_row.addWidget(pm_label)
        self._pm_pos_combo = QComboBox()
        self._pm_pos_combo.addItem("Back focal plane (BFP)", POWERMETER_BFP)
        self._pm_pos_combo.addItem("Sample plane", POWERMETER_SAMPLE)
        self._pm_pos_combo.setToolTip(
            "Where the power meter is physically positioned. In the back focal "
            "plane (BFP), raw readings are multiplied by the objective "
            "transmission factor (T_obj = P_sample / P_bfp) to report "
            "sample-plane power; in the sample plane the reading is used "
            "as-is. The power setpoint is always a sample-plane power."
        )
        self._pm_pos_combo.currentIndexChanged.connect(
            self._on_pm_position_changed
        )
        pm_row.addWidget(self._pm_pos_combo)
        pm_row.addStretch()
        layout.addLayout(pm_row)

        # ── Beam-path controls ────────────────────────────────────────────
        bp_row = QHBoxLayout()
        bp_label = QLabel("Shutters & Filters:")
        bp_label.setFixedWidth(setup_label_w)
        bp_row.addWidget(bp_label)
        self._btn_open_sf = QPushButton("Open shutters && set filter")
        self._btn_open_sf.setToolTip(
            "Open the shutter and set the dichroic/filter for the selected "
            "laser. Does not move the objective turret."
        )
        self._btn_open_sf.clicked.connect(self._on_open_shutters_filter)
        bp_row.addWidget(self._btn_open_sf)
        self._btn_bp_close = QPushButton("Close beampath (park)")
        self._btn_bp_close.setToolTip(
            'Move the beam path to its configured "end" position (shutter '
            "closed, turret to the objective)."
        )
        self._btn_bp_close.clicked.connect(self._on_bp_close)
        bp_row.addWidget(self._btn_bp_close)
        bp_row.addStretch()
        layout.addLayout(bp_row)

        # ── Objective turret ──────────────────────────────────────────────
        turret_row = QHBoxLayout()
        turret_label = QLabel("Objective turret:")
        turret_label.setFixedWidth(setup_label_w)
        turret_row.addWidget(turret_label)
        self._btn_turret_obj = QPushButton("→ Objective")
        self._btn_turret_obj.setToolTip(
            "Move the objective turret (nosepiece) to the imaging objective "
            'position, taken from the beam-path "end" entry.'
        )
        self._btn_turret_obj.clicked.connect(self._on_turret_objective)
        self._btn_turret_pm = QPushButton("→ Powermeter")
        self._btn_turret_pm.setToolTip(
            "Move the objective turret (nosepiece) to the BFP powermeter "
            'position, taken from the beam-path "start_calibrate" entry.'
        )
        self._btn_turret_pm.clicked.connect(self._on_turret_powermeter)
        turret_row.addWidget(self._btn_turret_obj)
        turret_row.addWidget(self._btn_turret_pm)
        turret_row.addStretch()
        layout.addLayout(turret_row)

        # Beam-path state label
        self._bp_state_label = QLabel("current beampath settings: unknown")
        self._bp_state_label.setToolTip(
            "Current position of each beam-path element (shutter, filter "
            "turret, ...) as read from the hardware."
        )
        layout.addWidget(self._bp_state_label)

        # Measure button — sits just above the power adjustment box.
        measure_row = QHBoxLayout()
        self._btn_measure = QPushButton("Measure")
        self._btn_measure.clicked.connect(self._on_measure)
        measure_row.addWidget(self._btn_measure)
        # Readiness hint: says whether light is expected to reach the sensor
        # (laser on, beam path set) so a 0-reading isn't a mystery.
        self._measure_hint = QLabel("")
        measure_row.addWidget(self._measure_hint)
        # Pin calibration: one-point rescale of the active calibration to the
        # laser's current output — corrects slow laser-power drift between a
        # full calibration and use without re-running the whole sweep. Shown
        # only in the expert view (see set_expert_view).
        self._btn_pin = QPushButton("Pin calibration")
        self._btn_pin.setToolTip(
            "Measure the current laser's power once and rescale the active "
            "calibration to match it, correcting slow laser-power drift "
            "without a full recalibration. Run it on a warmed-up laser "
            "(~30 min) just before a measurement. Warns if it isn't a pure "
            "rescale (laser still warming up, or a genuine shape change)."
        )
        self._btn_pin.clicked.connect(self._on_pin_calibration)
        measure_row.addWidget(self._btn_pin)
        # Backlash check: re-approach the current attenuator angle from both
        # sides to see if rotation-mount hysteresis explains a calibrate-vs-
        # measure deviation.
        self._btn_backlash = QPushButton("Backlash check")
        self._btn_backlash.setToolTip(
            "Re-approach the current attenuator angle from below and from "
            "above, reading the power each time. A large power spread means "
            "rotation-mount backlash — a likely cause of calibrate-vs-measure "
            "deviation. Moves the attenuator briefly, then restores it."
        )
        self._btn_backlash.clicked.connect(self._on_backlash_check)
        measure_row.addWidget(self._btn_backlash)
        measure_row.addStretch()
        layout.addLayout(measure_row)

        # Status label sits above the power-adjustment box so action feedback
        # is visible next to the controls, not buried between the boxes.
        self._status = QLabel("")
        layout.addWidget(self._status)

        # ── Power adjustment (built above, placed below setup controls) ──
        # The controls box on the left, then the laser-power slider, then the
        # model-power plot on the right at roughly half width (so the plot
        # doesn't stretch the whole tab).
        if self._power_canvas is not None:
            adj_row = QHBoxLayout()
            adj_row.addWidget(adj_group, 1)
            adj_row.addLayout(self._power_slider_col, 0)
            adj_row.addWidget(self._power_canvas, 1)
            layout.addLayout(adj_row)
        else:
            adj_row = QHBoxLayout()
            adj_row.addWidget(adj_group, 1)
            adj_row.addLayout(self._power_slider_col, 0)
            layout.addLayout(adj_row)

        # ── Separator ────────────────────────────────────────────────────────
        sep = QFrame()
        sep.setFrameShape(QFrame.Shape.HLine)
        sep.setFrameShadow(QFrame.Shadow.Sunken)
        layout.addWidget(sep)
        self._hw_sep = sep

        # ── Hardware state section (formerly Adjust tab) ──────────────────
        hw_refresh_row = QHBoxLayout()
        self._btn_hw_refresh = QPushButton("Refresh hardware state")
        self._btn_hw_refresh.setToolTip(
            "Re-read attenuator position and laser power from hardware"
        )
        self._btn_hw_refresh.clicked.connect(self._on_hw_refresh)
        hw_refresh_row.addWidget(self._btn_hw_refresh)
        hw_refresh_row.addStretch()
        layout.addLayout(hw_refresh_row)

        # Attenuator direct control
        hw_att_group = QGroupBox("Attenuator (direct)")
        self._hw_att_group = hw_att_group
        hw_att_layout = QHBoxLayout()
        hw_att_layout.addWidget(QLabel("Position:"))
        self._hw_att_spin = QDoubleSpinBox()
        self._hw_att_spin.setRange(-1e6, 1e6)
        self._hw_att_spin.setDecimals(3)
        hw_att_layout.addWidget(self._hw_att_spin)
        self._btn_hw_att_set = QPushButton("Set")
        self._btn_hw_att_set.clicked.connect(self._on_hw_att_set)
        self._btn_hw_att_home = QPushButton("Home")
        self._btn_hw_att_home.clicked.connect(self._on_hw_att_home)
        hw_att_layout.addWidget(self._btn_hw_att_set)
        hw_att_layout.addWidget(self._btn_hw_att_home)
        hw_att_layout.addStretch()
        hw_att_group.setLayout(hw_att_layout)
        layout.addWidget(hw_att_group)

        # Laser power direct control
        hw_pwr_group = QGroupBox("Laser power (direct)")
        self._hw_pwr_group = hw_pwr_group
        hw_pwr_layout = QHBoxLayout()
        hw_pwr_layout.addWidget(QLabel("Power (mW):"))
        self._hw_pwr_spin = QDoubleSpinBox()
        self._hw_pwr_spin.setRange(0, 10000)
        self._hw_pwr_spin.setDecimals(1)
        hw_pwr_layout.addWidget(self._hw_pwr_spin)
        self._btn_hw_pwr_set = QPushButton("Set")
        self._btn_hw_pwr_set.clicked.connect(self._on_hw_pwr_set)
        hw_pwr_layout.addWidget(self._btn_hw_pwr_set)
        hw_pwr_layout.addStretch()
        hw_pwr_group.setLayout(hw_pwr_layout)
        layout.addWidget(hw_pwr_group)

        layout.addStretch()

    def set_pc(self, pc):
        self._pc = pc
        if pc is None and self._btn_autooff.isChecked():
            # Disconnecting clears the armed auto-off: it can't switch off
            # hardware that's gone, and a later "lasers off" would be false.
            self._btn_autooff.setChecked(False)
        self._laser_combo.blockSignals(True)
        self._laser_combo.clear()
        if pc is not None:
            try:
                pc.instrument.load_calibration_database()
            except Exception:
                pass
            for laser in pc.instrument.lasers:
                self._laser_combo.addItem(str(laser), laser)
        self._laser_combo.blockSignals(False)
        if pc is not None:
            self._load_feedback_gains()
        if self._laser_combo.count():
            self._on_laser_changed(0)
        # Populate the hardware spinboxes from the *live* hardware, so on
        # connect the direct-control "Power (mW)" reflects the laser's actual
        # current power (e.g. a ~10 mW idle floor) rather than 0 or a stale
        # saved set-point. _on_laser_changed() above already applied the saved
        # settings as a fallback, so this overrides them only when the live
        # read succeeds.
        if pc is not None:
            try:
                pos = pc.instrument.attenuator.curr_pos()
                if pos is not None:
                    self._hw_att_spin.setValue(float(pos))
            except Exception:
                pass
            try:
                laser = pc.instrument.curr_laser
                pwr = pc.instrument.lasers[laser].power
                if pwr is not None:
                    self._hw_pwr_spin.setValue(float(pwr))
            except Exception:
                pass
            self._set_bp_label(self._read_bp_positions())
            # Sync the instrument's physical powermeter position to the toggle
            # (the toggle default and the instrument default are both BFP).
            self._sync_powermeter_position_to_instrument()
        else:
            self._set_bp_label(None)
            # Disconnecting invalidates the last feedback run and the plot.
            self._last_feedback = None
            self._btn_suggest_pi.setEnabled(False)
        self._update_turret_buttons_enabled()
        self._update_power_plot()

    def _sync_powermeter_position_to_instrument(self):
        """Reflect the toggle onto the instrument, defaulting from it if set."""
        if self._pc is None:
            return
        try:
            current = getattr(self._pc.instrument, "powermeter_position", None)
            if current is not None:
                idx = self._pm_pos_combo.findData(current)
                if idx >= 0:
                    self._pm_pos_combo.blockSignals(True)
                    self._pm_pos_combo.setCurrentIndex(idx)
                    self._pm_pos_combo.blockSignals(False)
            self._pc.instrument.powermeter_position = (
                self._pm_pos_combo.currentData()
            )
        except Exception:
            pass

    def _apply_saved_state_to_ui(self, laser):
        """Populate the direct hardware spin boxes from persisted settings.

        Loads the laser power set-point and attenuator position last saved for
        ``laser`` (see :mod:`monet.hwstate`) into the direct-control spin boxes.
        This only updates the UI — nothing is sent to the hardware until the
        user clicks Set. Does nothing if no settings were stored.
        """
        if self._pc is None:
            return
        try:
            saved = self._pc.instrument.saved_state(laser)
        except Exception:
            saved = None
        if not saved:
            return
        if saved.get("laser_power") is not None:
            self._hw_pwr_spin.setValue(float(saved["laser_power"]))
        if saved.get("attenuator") is not None:
            self._hw_att_spin.setValue(float(saved["attenuator"]))

    def _on_laser_changed(self, idx):
        if self._pc is None:
            return
        # Save current laser's UI state before switching
        prev_laser = getattr(self, "_current_laser", None)
        if prev_laser is not None:
            self._laser_state[prev_laser] = (
                self._pwr_spin.value(),
                self._mode_combo.currentData(),
            )

        laser = self._laser_combo.currentData()
        if laser is None:
            return
        self._current_laser = laser

        # Switch the instrument's active laser so the model-power plot, range
        # label and power slider all reflect the selected wavelength — the plot
        # reads ``inst.curr_laser`` / ``inst.analyzer`` / ``inst._bfp_factor``,
        # so without this it kept showing the previous laser until a power was
        # set. Force auto-enable off across the switch (mirrors the calibration
        # load path) so merely picking a laser never starts emission.
        inst = getattr(self._pc, "instrument", None) if self._pc else None
        if inst is not None:
            try:
                prev_auto = getattr(inst, "auto_enable_lasers", False)
                inst.auto_enable_lasers = False
                try:
                    inst.laser = laser
                finally:
                    inst.auto_enable_lasers = prev_auto
            except Exception:
                logger.debug("Could not switch instrument to laser %s", laser)

        # Restore saved state for the newly selected laser
        if laser in self._laser_state:
            saved_pwr, saved_mode = self._laser_state[laser]
            self._pwr_spin.setValue(saved_pwr)
            mode_idx = self._mode_combo.findData(saved_mode)
            if mode_idx >= 0:
                self._mode_combo.setCurrentIndex(mode_idx)

        self._sync_laser_toggle(laser)
        # Show the persisted hardware settings for the newly selected laser
        # line (populate only — not applied to hardware).
        self._apply_saved_state_to_ui(laser)
        self._update_range_label()
        self._update_measure_hint()

    # --- helpers ---

    def _read_bp_positions(self):
        """Read the current beam-path positions from hardware.

        Safe to call from a worker thread. Returns None if no beam path is
        configured or it cannot be queried.
        """
        try:
            if not getattr(self._pc.instrument, "use_beampath", False):
                return None
            return dict(self._pc.instrument.beampath.positions)
        except Exception:
            return None

    def _set_bp_label(self, positions):
        """Show the beam-path element positions next to the buttons."""
        # Cache for the Measure readiness hint (filter-cube / turret checks).
        self._last_bp_positions = dict(positions) if positions else None
        self._update_measure_hint()
        if not positions:
            self._bp_state_label.setText("current beampath settings: unknown")
            return

        def _fmt(val):
            if isinstance(val, bool):
                return "open" if val else "closed"
            return str(val)

        self._bp_state_label.setText(
            "current beampath settings: "
            + ", ".join(
                "{}: {}".format(obid, _fmt(pos))
                for obid, pos in positions.items()
            )
        )

    @staticmethod
    def _measure_readiness(
        laser,
        laser_on,
        use_beampath,
        has_bp_preset,
        filter_state="unknown",
        turret_state="unknown",
    ):
        """Whether light is expected to reach the sensor when measuring.

        Pure helper (no hardware / Qt) so it is unit-testable. Returns
        ``(ready, short, detail)`` where ``ready`` is True/False/None (None =
        nothing to say yet), ``short`` is a one-line chip for next to the
        button, and ``detail`` is the button tooltip.

        Parameters
        ----------
        laser : int, str or None
            Selected laser wavelength (None = nothing selected yet).
        laser_on : bool
            Whether the selected laser is currently on.
        use_beampath, has_bp_preset : bool
            Whether a beam path is configured, and whether a preset exists for
            this laser.
        filter_state : {"ok", "mismatch", "unknown"}
            Whether the filter cube currently in the path matches ``laser``.
        turret_state : {"ok", "objective_but_bfp", "unknown"}
            ``"objective_but_bfp"`` when the objective is in the path while the
            meter is set to the back focal plane, so light goes to the sample.

        The shutter is not checked: with autoshutter it opens with the laser.
        """
        if laser is None:
            return (None, "", "")
        if not laser_on:
            return (
                False,
                "⚠ laser OFF — will read ≈ 0",
                "The selected laser is off, so the meter will read about "
                "zero. Switch the laser ON before measuring.",
            )
        if filter_state == "mismatch":
            return (
                False,
                "⚠ filter cube not set for {} nm".format(laser),
                "The filter cube in the path does not match {} nm, so the "
                "excitation may be blocked. Set the correct filter (Open "
                "shutters & set filter) before measuring.".format(laser),
            )
        if turret_state == "objective_but_bfp":
            return (
                False,
                "⚠ objective in path — need meter in sample position",
                "The objective turret is at the imaging objective, not the "
                "BFP powermeter port, so light goes to the sample plane. Put "
                "the power meter in the sample position (and set the toggle to "
                "Sample plane), or move the turret to the Powermeter port for "
                "a BFP reading.",
            )
        if use_beampath and not has_bp_preset:
            return (
                False,
                "⚠ no beam-path preset — check filter/shutter",
                "No beam-path preset is configured for {} nm, so Measure "
                "will not set the filter/light path. Verify the correct "
                "filter is in and the path is open, or the meter may read "
                "about zero.".format(laser),
            )
        if has_bp_preset:
            detail = (
                "Laser is ON and Measure sets the filter/beam path for {} nm "
                "(the shutter opens automatically with the laser, "
                "autoshutter). Light is expected to reach the sensor.".format(
                    laser
                )
            )
        else:
            detail = "Laser is ON. Light is expected to reach the sensor."
        return (True, "✓ light expected", detail)

    def _filter_state(self, laser, bp_for_laser):
        """Compare the current filter cube to the laser's expected filter.

        Returns "ok"/"mismatch"/"unknown" using the last-read beam-path
        positions and the laser's beam-path preset.
        """
        fid = self._filter_id()
        positions = self._last_bp_positions
        if (
            fid is None
            or not positions
            or fid not in positions
            or not isinstance(bp_for_laser, dict)
            or fid not in bp_for_laser
        ):
            return "unknown"
        return "ok" if positions[fid] == bp_for_laser[fid] else "mismatch"

    def _turret_state(self):
        """Whether the turret is consistent with the meter-position toggle.

        Returns "objective_but_bfp" when the objective is in the path while
        the BFP powermeter position is selected (light then goes to the sample
        plane), else "ok"/"unknown".
        """
        nid = self._nosepiece_id()
        positions = self._last_bp_positions
        if nid is None or not positions or nid not in positions:
            return "unknown"
        if self._pm_pos_combo.currentData() != POWERMETER_BFP:
            return "ok"  # sample-plane reading: turret at objective is correct
        cur = positions[nid]
        pm = self._turret_value("powermeter")
        obj = self._turret_value("objective")
        if pm is not None and cur == pm[1]:
            return "ok"
        if obj is not None and cur == obj[1]:
            return "objective_but_bfp"
        return "unknown"

    def _update_measure_hint(self):
        """Refresh the readiness chip/tooltip next to the Measure button."""
        if self._pc is None:
            self._measure_hint.setText("")
            self._btn_measure.setToolTip("")
            return
        laser = self._laser_combo.currentData()
        laser_on = self._btn_onoff.isChecked()
        use_beampath = getattr(self._pc.instrument, "use_beampath", False)
        protocol = getattr(self._pc, "protocol", None) or {}
        bp = protocol.get("beampath") or {}
        bp_for_laser = bp.get(laser)
        has_bp_preset = bool(bp_for_laser)
        ready, short, detail = self._measure_readiness(
            laser,
            laser_on,
            use_beampath,
            has_bp_preset,
            filter_state=self._filter_state(laser, bp_for_laser),
            turret_state=self._turret_state(),
        )
        self._measure_hint.setText(short)
        color = {True: "green", False: "#b36b00"}.get(ready, "")
        self._measure_hint.setStyleSheet(
            "color: {};".format(color) if color else ""
        )
        self._btn_measure.setToolTip(detail)

    def _refresh_bp_label(self):
        """Re-read the beam-path state and update the label."""
        if self._pc is None:
            return
        self._run_hw(
            self._read_bp_positions,
            "Reading beampath state…",
            on_result=self._set_bp_label,
            on_done=lambda: self._emit_status("Ready", 2000),
        )

    def _beampath_matches(self, target_positions):
        """Return True if every key in target_positions already matches the
        current beampath position, so the move can be skipped."""
        try:
            if not getattr(self._pc.instrument, "use_beampath", False):
                return False
            current = self._pc.instrument.beampath.positions
            return all(
                current.get(k) == v for k, v in target_positions.items()
            )
        except Exception:
            return False

    def _on_cancel_feedback(self):
        self._cancel_feedback = True
        self._btn_cancel_feedback.setEnabled(False)

    def _on_feedback_dialog_closed(self, dialog=None):
        """Closing the current live-plot dialog aborts its in-flight run.

        The PI loop polls ``cancel_check`` each iteration, so setting the flag
        stops it at the next step. Guarded on identity so closing a stale
        dialog from an earlier run can't cancel a newer one; a no-op once the
        run has already finished.
        """
        if dialog is None or dialog is self._feedback_dialog:
            self._cancel_feedback = True

    def _on_suggest_pi(self):
        """Propose improved PI gains from the most recent feedback run."""
        if not self._last_feedback:
            return
        try:
            s = suggest_pi_gains(**self._last_feedback)
        except Exception as exc:
            QMessageBox.warning(
                self, "Suggest PI gains", f"Could not analyse the run: {exc}"
            )
            return
        if not s.get("changed"):
            QMessageBox.information(self, "Suggest PI gains", s["message"])
            return
        box = QMessageBox(self)
        box.setWindowTitle("Suggest PI gains")
        box.setIcon(QMessageBox.Icon.Information)
        box.setText(s["message"])
        apply_btn = box.addButton("Apply", QMessageBox.ButtonRole.AcceptRole)
        box.addButton("Keep current", QMessageBox.ButtonRole.RejectRole)
        box.exec()
        if box.clickedButton() is apply_btn:
            self._kp_spin.setValue(float(s["kp"]))
            self._ki_spin.setValue(float(s["ki"]))
            self._maxiter_spin.setValue(int(s["max_iter"]))
            self._emit_status("Applied suggested PI gains.", 4000)

    def _feedback_microscope(self):
        """Name of the connected microscope, or None (for the gain store)."""
        if self._pc is None:
            return None
        try:
            return self._pc.instrument.config["index"].get("name")
        except Exception:
            return None

    def _save_feedback_gains(self, *_):
        """Persist the current PI gains for the connected microscope.

        Connected to the Kp / Ki / max-iter spin boxes' ``valueChanged``; a
        no-op before a microscope is connected (nothing to key the store on).
        """
        scope = self._feedback_microscope()
        if scope is None:
            return
        hwstate.save_feedback_gains(
            scope,
            kp=self._kp_spin.value(),
            ki=self._ki_spin.value(),
            max_iter=self._maxiter_spin.value(),
        )

    def _load_feedback_gains(self):
        """Load persisted PI gains for the connected microscope into the spin
        boxes, with signals blocked so the load does not re-save them."""
        scope = self._feedback_microscope()
        if scope is None:
            return
        saved = hwstate.get_feedback_gains(scope)
        if not saved:
            return
        for spin, key, cast in (
            (self._kp_spin, "kp", float),
            (self._ki_spin, "ki", float),
            (self._maxiter_spin, "max_iter", int),
        ):
            if saved.get(key) is not None:
                spin.blockSignals(True)
                try:
                    spin.setValue(cast(saved[key]))
                finally:
                    spin.blockSignals(False)

    def _on_autotune_pi(self):
        """Actively probe the plant to derive PI gains (fixed-laser mode).

        Runs a short open-loop step test around the target in a worker thread,
        then a confirmation feedback run, and offers to apply the measured
        gains. Independent of any previous run (unlike _on_suggest_pi).
        """
        if self._pc is None:
            return
        laser = self._laser_combo.currentData()
        mode = self._mode_combo.currentData()
        pwr = self._pwr_spin.value()
        if mode != "fixed_laser":
            QMessageBox.information(
                self,
                "Auto-tune PI gains",
                "Auto-tune applies only to fixed-laser mode (the attenuator-"
                "adjusting PI loop). Switch the mode to use it.",
            )
            return
        if not hasattr(self._pc.instrument, "set_power_fixed_attenuator"):
            QMessageBox.warning(
                self,
                "Not supported",
                "This mode requires a multi-laser instrument "
                "with calibrations at multiple laser power levels.",
            )
            return
        if not getattr(self._pc, "powermeter_available", False):
            QMessageBox.warning(
                self,
                "Auto-tune PI gains",
                "A power meter is required to probe the plant, but none is "
                "available.",
            )
            return
        if not self._check_power_in_range(pwr, mode, laser):
            return

        # Resolve beampath / turret on the main thread (as _on_set_power does).
        protocol = getattr(self._pc, "protocol", None) or {}
        bp_dict = protocol.get("beampath") or {}
        bp_for_laser = bp_dict.get(laser)
        nid = self._nosepiece_id()
        if nid is not None and isinstance(bp_for_laser, dict):
            bp_for_laser = {k: v for k, v in bp_for_laser.items() if k != nid}
        bp_end_calibrate = bp_dict.get("end_calibrate")
        bp_end = bp_dict.get("end")
        pm_is_bfp = self._pm_pos_combo.currentData() == POWERMETER_BFP
        turret_kind = "powermeter" if pm_is_bfp else "objective"
        turret_target = self._turret_value(turret_kind)
        # Capture all widget values on the main thread before the worker
        # starts — reading Qt widgets from the worker thread is unsafe.
        kp0 = self._kp_spin.value()
        ki0 = self._ki_spin.value()
        max_iter0 = self._maxiter_spin.value()
        max_dev_pct = self._feedback_tol_spin.value()

        def _do():
            if bp_for_laser:
                self._pc.instrument.beampath.positions = bp_for_laser
            if turret_target is not None:
                tnid, tval = turret_target
                self._pc.instrument.beampath.positions = {tnid: tval}
            result = autotune_pi_gains(
                self._pc.instrument,
                self._pc.powermeter,
                pwr,
                laser,
                "fixed_laser",
                kp=kp0,
                ki=ki0,
                max_dev_pct=max_dev_pct,
                max_iter=max_iter0,
            )
            if bp_end_calibrate is not None:
                self._pc.instrument.beampath.positions = bp_end_calibrate
            if bp_end is not None:
                self._pc.instrument.beampath.positions = bp_end
            self._pc.instrument.record_state(laser)
            return result

        def _apply(result):
            if not result.get("changed"):
                QMessageBox.information(
                    self, "Auto-tune PI gains", result["message"]
                )
                return
            box = QMessageBox(self)
            box.setWindowTitle("Auto-tune PI gains")
            box.setIcon(QMessageBox.Icon.Information)
            box.setText(result["message"])
            apply_btn = box.addButton(
                "Apply", QMessageBox.ButtonRole.AcceptRole
            )
            box.addButton("Keep current", QMessageBox.ButtonRole.RejectRole)
            box.exec()
            if box.clickedButton() is apply_btn:
                self._kp_spin.setValue(float(result["kp"]))
                self._ki_spin.setValue(float(result["ki"]))
                self._maxiter_spin.setValue(int(result["max_iter"]))
                self._emit_status("Applied auto-tuned PI gains.", 4000)

        def _done():
            self._emit_status("Ready", 2000)
            self._refresh_hw_state(laser)
            self._update_range_label()

        self._run_hw(
            _do,
            f"Auto-tuning PI gains at {pwr} mW…",
            on_result=_apply,
            on_done=_done,
        )

    def _action_buttons(self, enabled):
        for btn in (
            self._btn_onoff,
            self._btn_set,
            self._btn_open_sf,
            self._btn_bp_close,
            self._btn_turret_obj,
            self._btn_turret_pm,
            self._btn_measure,
            self._btn_backlash,
            self._btn_alloff,
            self._btn_hw_refresh,
            self._btn_hw_att_set,
            self._btn_hw_att_home,
            self._btn_hw_pwr_set,
            self._btn_autotune_pi,
        ):
            btn.setEnabled(enabled)
        # The turret buttons additionally require a configured nosepiece;
        # re-apply that constraint whenever buttons are being re-enabled.
        if enabled:
            self._update_turret_buttons_enabled()

    def _run_hw(self, func, status_msg, on_done=None, on_result=None):
        """Run a hardware callable in a GenericWorker."""
        self._action_buttons(False)
        self._emit_status(status_msg)

        worker = GenericWorker(func)

        def _on_success(val):
            if on_result:
                on_result(val)
            if on_done:
                on_done()

        def _on_error(msg):
            self._status.setText(f"Error: {msg}")
            self._emit_status(f"Error: {msg}", 5000)
            QMessageBox.critical(self, "Error", msg)

        def _on_finished():
            self._action_buttons(True)
            # Only clear the "current" worker if this is it — under overlapping
            # actions an earlier worker finishing mustn't null a newer one.
            if self._active_worker is worker:
                self._active_worker = None
            self._hw_workers.discard(worker)

        worker.result.connect(_on_success)
        worker.error.connect(_on_error)
        worker.finished.connect(_on_finished)
        self._active_worker = worker
        self._hw_workers.add(worker)
        worker.start()

    def _on_toggle_laser(self, checked):
        if self._pc is None:
            return
        laser = self._laser_combo.currentData()

        def _do():
            if not self._multi_cb.isChecked():
                for lsr in self._pc.instrument.lasers:
                    if lsr != laser:
                        self._pc.instrument.lasers[lsr].enabled = False
            self._pc.instrument.laser = laser
            self._pc.instrument.laser_enabled = checked

        def _done():
            self._btn_onoff.setText("switch OFF" if checked else "switch ON")
            self._status.setText(
                f'Laser {laser} nm {"on" if checked else "off"}.'
            )
            self._update_measure_hint()
            self._emit_status("Ready", 2000)

        self._run_hw(
            _do,
            f'{"Enabling" if checked else "Disabling"} laser {laser} nm…',
            on_done=_done,
        )

    def _on_set_power(self):
        if self._pc is None:
            return
        pwr = self._pwr_spin.value()
        laser = self._laser_combo.currentData()
        mode = self._mode_combo.currentData()

        if mode in ("fixed_attenuator", "fixed_laser") and not hasattr(
            self._pc.instrument, "set_power_fixed_attenuator"
        ):
            QMessageBox.warning(
                self,
                "Not supported",
                "This mode requires a multi-laser instrument "
                "with calibrations at multiple laser power levels.",
            )
            return

        if not self._check_power_in_range(pwr, mode, laser):
            return

        # --- Resolve feedback / beampath settings on the main thread ---
        use_feedback = self._feedback_cb.isChecked() and getattr(
            self._pc, "powermeter_available", False
        )
        protocol = getattr(self._pc, "protocol", None) or {}
        bp_dict = protocol.get("beampath") or {}
        # Shutter/filter for the wavelength, with the turret stripped out (it is
        # positioned separately to follow the powermeter toggle).
        bp_for_laser = bp_dict.get(laser)
        nid = self._nosepiece_id()
        if nid is not None and isinstance(bp_for_laser, dict):
            bp_for_laser = {k: v for k, v in bp_for_laser.items() if k != nid}
        bp_end_calibrate = bp_dict.get("end_calibrate")
        bp_end = bp_dict.get("end")

        # Position the objective turret to match where the meter physically is:
        # BFP → powermeter position, sample plane → imaging objective.
        pm_pos = self._pm_pos_combo.currentData()
        pm_is_bfp = pm_pos == POWERMETER_BFP
        turret_kind = "powermeter" if pm_is_bfp else "objective"
        turret_target = self._turret_value(turret_kind)  # (id, val) or None
        try:
            factor_available = self._pc.instrument._has_transmission_factor(
                laser
            )
        except Exception:
            factor_available = False

        max_dev_pct = self._feedback_tol_spin.value()
        MAX_ITER = self._maxiter_spin.value()

        # --- Build the background callable ---
        if not use_feedback:
            if mode == "fixed_attenuator":

                def _do():
                    self._pc.instrument.set_power_fixed_attenuator(pwr, laser)
                    self._pc.instrument.record_state(laser)

                done_msg = (
                    f"Laser power adjusted for {pwr} mW output "
                    f"(laser {laser} nm, attenuator fixed)."
                )
                status_msg = f"Adjusting laser power for {pwr} mW…"
            elif mode == "fixed_laser":

                def _do():
                    self._pc.instrument.set_power_fixed_laser(pwr, laser)
                    self._pc.instrument.record_state(laser)

                done_msg = (
                    f"Attenuator set for {pwr} mW "
                    f"(laser {laser} nm, laser power fixed)."
                )
                status_msg = f"Setting attenuator for {pwr} mW…"
            else:

                def _do():
                    self._pc.instrument.laser = laser
                    self._pc.instrument.power = pwr
                    self._pc.instrument.record_state(laser)

                done_msg = f"Power set to {pwr} mW for laser {laser} nm."
                status_msg = f"Setting power to {pwr} mW…"

            def _done():
                self._status.setText(done_msg)
                self._emit_status("Ready", 2000)
                self._refresh_hw_state(laser)
                self._update_range_label()
                # Record the just-set power in the MicroManager acquisition
                # comment, tagged [set]. A later Measure supersedes it with
                # [measured].
                self._write_set_comment(laser, pwr)

            self._run_hw(_do, status_msg, on_done=_done)

        else:
            # Capture PI gains on the main thread before the worker starts.
            kp_att = self._kp_spin.value()
            ki_att = self._ki_spin.value()

            # Mutable relay so _do() can call worker.progress.emit once the
            # worker object exists (set just before worker.start() below).
            progress_relay = [None]

            def _do():
                def _emit(iteration, setpoint, meas):
                    if progress_relay[0] is not None:
                        progress_relay[0]((iteration, setpoint, meas))

                # Open shutter/filter for the wavelength and position the turret
                # to match the powermeter toggle. run_power_feedback performs
                # the initial power set and settles before measuring.
                if bp_for_laser:
                    self._pc.instrument.beampath.positions = bp_for_laser
                if turret_target is not None:
                    tnid, tval = turret_target
                    self._pc.instrument.beampath.positions = {tnid: tval}

                # Closed-loop power setting (initial set, settle, PI feedback).
                result = run_power_feedback(
                    self._pc.instrument,
                    self._pc.powermeter,
                    pwr,
                    laser,
                    mode,
                    kp=kp_att,
                    ki=ki_att,
                    max_dev_pct=max_dev_pct,
                    max_iter=MAX_ITER,
                    progress_callback=_emit,
                    cancel_check=lambda: self._cancel_feedback,
                )

                # Restore beampath, mirroring the calibration routine
                if bp_end_calibrate is not None:
                    self._pc.instrument.beampath.positions = bp_end_calibrate
                if bp_end is not None:
                    self._pc.instrument.beampath.positions = bp_end

                self._pc.instrument.record_state(laser)

                return (
                    result["measured"],
                    result["converged"],
                    result["cali_pred"],
                    result["out_of_range"],
                    result["att_pos"],
                    result["laser_pwr"],
                    result.get("measured_raw"),
                    result.get("transmission"),
                )

            def _on_result(res):
                (
                    measured,
                    converged,
                    cali_pred,
                    out_of_range_warned,
                    att_pos,
                    laser_pwr,
                    raw,
                    factor,
                ) = res
                dev_pct = abs(measured - pwr) / pwr * 100.0 if pwr > 0 else 0.0
                # With the meter in the BFP the result is projected to the
                # sample plane (× T_obj), not directly measured there — say
                # "projected" and show the arithmetic in brackets below.
                verb = (
                    "projected"
                    if (factor is not None and factor != 1.0)
                    else "measured"
                )
                parts = [
                    f"Target {pwr} mW → {verb} {measured:.3f} mW "
                    f"({dev_pct:.1f}% deviation)"
                ]
                if not converged:
                    parts.append(f"(did not converge within {MAX_ITER} steps)")
                if out_of_range_warned:
                    parts.append("(attenuator range limit reached)")
                try:
                    unit = self._pc.powermeter.unit
                except Exception:
                    unit = "mW"
                # Annotate whether an objective transmission factor was used.
                if factor is not None and factor != 1.0:
                    parts.append(
                        f"(= measured {raw:.3f} {unit} in BFP"
                        f" × T_obj={factor:.4f})"
                    )
                elif pm_is_bfp and not factor_available:
                    parts.append(
                        f"(⚠ BFP selected but no objective transmission factor "
                        f"for {laser} nm — reporting raw BFP reading as "
                        f"sample-plane power, uncorrected)"
                    )
                else:
                    parts.append("(no objective transmission factor applied)")
                self._status.setText("  ".join(parts))
                mm_err = self._update_mm_comment(
                    laser,
                    measured,
                    unit,
                    att_pos,
                    laser_pwr,
                    raw_power=raw,
                    transmission=factor,
                )
                if mm_err is not None:
                    self._status.setText(
                        "  ".join(parts) + f" — MM comment error: {mm_err}"
                    )
                if cali_pred is not None and cali_pred > 0:
                    cali_dev_pct = (measured - cali_pred) / cali_pred * 100.0
                    self._emit_status(
                        f"Calibration deviation: {cali_dev_pct:+.1f}%"
                        f"  (calibration predicts {cali_pred:.3f} mW,"
                        f" measured {measured:.3f} mW)"
                    )
                else:
                    self._emit_status("Ready", 2000)
                self._refresh_hw_state(laser)
                self._update_range_label()
                # Record the run so "Suggest from last run" can analyse it.
                try:
                    measured_series = list(
                        getattr(self._feedback_dialog, "_measured_vals", [])
                    )
                except Exception:
                    measured_series = []
                self._last_feedback = {
                    "target": pwr,
                    "measured": measured_series,
                    "kp": kp_att,
                    "ki": ki_att,
                    "mode": mode,
                    "converged": converged,
                    "out_of_range": out_of_range_warned,
                    "max_dev_pct": max_dev_pct,
                    "max_iter": MAX_ITER,
                }
                self._btn_suggest_pi.setEnabled(True)

            # Open the live-plot dialog and wire everything up manually
            # (cannot use _run_hw because we need access to the worker object
            # to hook up the progress signal before the thread starts).
            plot_dialog = FeedbackPlotDialog(pwr, max_dev_pct, mode, self)
            plot_dialog.show()
            self._feedback_dialog = plot_dialog  # keep alive (prevent GC)
            # Closing the live-plot dialog aborts an in-flight run (the loop
            # polls cancel_check). Harmless once the run has already finished.
            # Capture this dialog so a stale dialog from an earlier run can't
            # cancel a newer one.
            plot_dialog.finished.connect(
                lambda _r=0, d=plot_dialog: self._on_feedback_dialog_closed(d)
            )

            self._action_buttons(False)
            self._cancel_feedback = False
            self._btn_cancel_feedback.setVisible(True)
            self._btn_cancel_feedback.setEnabled(True)
            self._emit_status(f"Setting {pwr} mW with feedback…")

            worker = GenericWorker(_do)
            progress_relay[0] = worker.progress.emit
            worker.progress.connect(plot_dialog.add_point)

            def _on_success(val):
                _on_result(val)

            def _on_error(msg):
                self._status.setText(f"Error: {msg}")
                self._emit_status(f"Error: {msg}", 5000)
                QMessageBox.critical(self, "Error", msg)

            def _on_finished():
                self._action_buttons(True)
                self._btn_cancel_feedback.setVisible(False)
                self._active_worker = None

            worker.result.connect(_on_success)
            worker.error.connect(_on_error)
            worker.finished.connect(_on_finished)
            self._active_worker = worker
            worker.start()

    def _on_pm_position_changed(self, _idx=None):
        """Push the selected physical power-meter position to the instrument.

        This drives whether raw meter readings are projected to the sample
        plane via the objective transmission factor (see
        :meth:`IlluminationLaserControl._measurement_factor`).
        """
        if self._pc is None:
            return
        pos = self._pm_pos_combo.currentData()
        try:
            self._pc.instrument.powermeter_position = pos
        except Exception as exc:
            self._status.setText(str(exc))
            return
        self._update_range_label()
        self._update_measure_hint()

    def _nosepiece_id(self):
        """Return the beam-path object id of the objective turret, or None.

        Detected by scanning the configured beam-path objects for a
        ``NikonNosepiece`` instance.
        """
        try:
            objects = self._pc.instrument.beampath.objects
        except Exception:
            return None
        for obid, obj in objects.items():
            if isinstance(obj, NikonNosepiece):
                return obid
        return None

    def _filter_id(self):
        """Return the beam-path object id of the filter cube/turret, or None.

        Detected by scanning the configured beam-path objects for a
        ``NikonFilterWheel`` instance.
        """
        try:
            objects = self._pc.instrument.beampath.objects
        except Exception:
            return None
        for obid, obj in objects.items():
            if isinstance(obj, NikonFilterWheel):
                return obid
        return None

    def _turret_value(self, kind):
        """Nosepiece target for the turret, read from the beam-path config.

        ``kind='powermeter'`` reads the nosepiece value from the
        ``start_calibrate`` beam-path entry; ``kind='objective'`` reads it from
        the ``end`` entry (falling back to ``end_calibrate``). Returns
        ``(nosepiece_id, value)`` or ``None`` if no nosepiece is configured or
        the relevant entry has no nosepiece position.
        """
        nid = self._nosepiece_id()
        if nid is None:
            return None
        protocol = getattr(self._pc, "protocol", None) or {}
        bp_dict = protocol.get("beampath") or {}
        if kind == "powermeter":
            entries = [bp_dict.get("start_calibrate")]
        else:  # objective
            entries = [bp_dict.get("end"), bp_dict.get("end_calibrate")]
        for entry in entries:
            if isinstance(entry, dict) and nid in entry:
                return nid, entry[nid]
        return None

    def _update_turret_buttons_enabled(self):
        """Enable the turret buttons only when a nosepiece target is defined."""
        has_obj = self._pc is not None and self._turret_value("objective")
        has_pm = self._pc is not None and self._turret_value("powermeter")
        self._btn_turret_obj.setEnabled(bool(has_obj))
        self._btn_turret_pm.setEnabled(bool(has_pm))
        if self._pc is not None and self._nosepiece_id() is None:
            tip = "No objective turret (nosepiece) is configured."
            self._btn_turret_obj.setToolTip(tip)
            self._btn_turret_pm.setToolTip(tip)

    def _move_turret(self, kind, status_verb):
        """Move the objective turret (nosepiece only) to a named position."""
        if self._pc is None:
            return
        target = self._turret_value(kind)
        if target is None:
            self._status.setText(
                "No {} turret position configured.".format(kind)
            )
            return
        nid, value = target
        positions = {nid: value}

        def _do():
            self._pc.instrument.beampath.positions = positions
            return self._read_bp_positions()

        def _done():
            self._status.setText(
                "Objective turret moved to {} position.".format(kind)
            )
            self._emit_status("Ready", 2000)

        self._run_hw(
            _do,
            status_verb,
            on_done=_done,
            on_result=self._set_bp_label,
        )

    def _on_turret_objective(self):
        self._move_turret("objective", "Moving turret to objective…")

    def _on_turret_powermeter(self):
        self._move_turret("powermeter", "Moving turret to powermeter…")

    def _on_open_shutters_filter(self):
        """Open the shutter and set the dichroic/filter for the laser.

        Applies the per-laser beam-path entry but strips any nosepiece key so
        the objective turret is never moved by this action (that is handled by
        the dedicated turret buttons).
        """
        if self._pc is None:
            return
        laser = self._laser_combo.currentData()
        protocol = getattr(self._pc, "protocol", None) or {}
        bp_positions = (protocol.get("beampath") or {}).get(laser)
        if bp_positions is None:
            self._status.setText("No beampath config for this laser.")
            return
        nid = self._nosepiece_id()
        if nid is not None and isinstance(bp_positions, dict):
            bp_positions = {k: v for k, v in bp_positions.items() if k != nid}
        if not bp_positions:
            self._status.setText(
                "No shutter/filter beampath config for this laser."
            )
            return

        def _do():
            self._pc.instrument.beampath.positions = bp_positions
            return self._read_bp_positions()

        def _done():
            self._status.setText("Shutter opened and filter set.")
            self._emit_status("Ready", 2000)

        self._run_hw(
            _do,
            "Opening shutter and setting filter…",
            on_done=_done,
            on_result=self._set_bp_label,
        )

    def _on_bp_close(self):
        if self._pc is None:
            return
        protocol = getattr(self._pc, "protocol", None) or {}
        end_pos = (protocol.get("beampath") or {}).get("end")
        if end_pos is None:
            self._status.setText("No beampath end position configured.")
            return

        def _do():
            self._pc.instrument.beampath.positions = end_pos
            return self._read_bp_positions()

        def _done():
            self._status.setText("Beampath closed.")
            self._emit_status("Ready", 2000)

        self._run_hw(
            _do,
            "Closing beampath…",
            on_done=_done,
            on_result=self._set_bp_label,
        )

    def _update_mm_comment(
        self,
        laser,
        measured,
        unit,
        att_pos=None,
        laser_pwr=None,
        raw_power=None,
        transmission=None,
        kind="measured",
    ):
        """Write a power line into the MicroManager acquisition comment.

        Thin wrapper around util.update_mm_acquisition_comment. ``kind`` is
        ``"measured"`` when the power was measured or ``"set"`` when it was only
        commanded; a later measurement supersedes an earlier set line.
        """
        return update_mm_acquisition_comment(
            laser,
            measured,
            unit,
            att_pos,
            laser_pwr,
            raw_power=raw_power,
            transmission=transmission,
            kind=kind,
        )

    def _write_set_comment(self, laser, pwr):
        """Record a just-set (not measured) power in the MM comment as [set].

        Best-effort: reads the attenuator position and laser power set-point to
        include alongside, and never raises (a missing MicroManager /
        pycromanager is simply a no-op).
        """
        if self._pc is None:
            return
        att_pos = None
        laser_pwr = None
        try:
            att_pos = self._pc.instrument.attenuator.curr_pos()
        except Exception:
            pass
        try:
            laser_pwr = self._pc.instrument.lasers[laser].power
        except Exception:
            pass
        try:
            err = self._update_mm_comment(
                laser,
                pwr,
                "mW",
                att_pos=att_pos,
                laser_pwr=laser_pwr,
                kind="set",
            )
            if err:
                logger.debug("Set-power MM comment update failed: %s", err)
        except Exception as exc:
            logger.debug("Could not write set-power MM comment: %s", exc)

    def _meter_routing(self, laser):
        """Return ``(bp_for_laser, turret_target)`` to route ``laser`` to the
        power meter.

        ``bp_for_laser`` is the shutter/filter preset for the laser with the
        nosepiece stripped out (the turret is positioned separately so it can
        follow the powermeter toggle). ``turret_target`` is ``(nosepiece_id,
        value)`` for the meter's physical plane (BFP → powermeter position,
        sample → imaging objective), or ``None``.
        """
        protocol = getattr(self._pc, "protocol", None) or {}
        bp_dict = protocol.get("beampath") or {}
        bp_for_laser = bp_dict.get(laser)
        nid = self._nosepiece_id()
        if nid is not None and isinstance(bp_for_laser, dict):
            bp_for_laser = {k: v for k, v in bp_for_laser.items() if k != nid}
        pm_pos = self._pm_pos_combo.currentData()
        turret_kind = "powermeter" if pm_pos == POWERMETER_BFP else "objective"
        return bp_for_laser, self._turret_value(turret_kind)

    def _apply_meter_routing(self, bp_for_laser, turret_target):
        """Worker-thread side of :meth:`_meter_routing`: move the shutter/filter
        and turret, then settle. Per-move errors are swallowed (hardware may not
        have the stage); a 2 s sleep follows any move (no beampath polling API).
        """
        import time

        moved = False
        if bp_for_laser:
            try:
                self._pc.instrument.beampath.positions = bp_for_laser
                moved = True
            except Exception:
                pass
        if turret_target is not None:
            tnid, tval = turret_target
            try:
                self._pc.instrument.beampath.positions = {tnid: tval}
                moved = True
            except Exception:
                pass
        if moved:
            time.sleep(2)

    def _on_measure(self):
        if self._pc is None:
            return
        laser = self._laser_combo.currentData()
        bp_for_laser, turret_target = self._meter_routing(laser)
        mode = self._mode_combo.currentData()
        pm_is_bfp = self._pm_pos_combo.currentData() == POWERMETER_BFP
        try:
            factor_available = self._pc.instrument._has_transmission_factor(
                laser
            )
        except Exception:
            factor_available = False

        def _do():
            self._apply_meter_routing(bp_for_laser, turret_target)
            # Project the raw reading to the sample plane. The factor depends on
            # where the meter physically is (the powermeter toggle), not on the
            # stored calibration.
            raw = self._pc.powermeter.read()
            measured = self._pc.instrument.to_sample_plane(raw, laser)
            try:
                factor = self._pc.instrument._measurement_factor(laser)
            except Exception:
                factor = None
            try:
                if mode == "fixed_attenuator" and hasattr(
                    self._pc.instrument, "predict_power_fixed_attenuator"
                ):
                    curr_lp = self._pc.instrument.lasers[laser].power
                    cali_pred = (
                        self._pc.instrument.predict_power_fixed_attenuator(
                            curr_lp, laser
                        )
                    )
                else:
                    cali_pred = self._pc.instrument.power
            except Exception:
                cali_pred = None
            try:
                att_pos = self._pc.instrument.attenuator.curr_pos()
            except Exception:
                att_pos = None
            try:
                laser_pwr = self._pc.instrument.lasers[laser].power
            except Exception:
                laser_pwr = None
            return (
                measured,
                cali_pred,
                att_pos,
                laser_pwr,
                (self._read_bp_positions()),
                raw,
                factor,
            )

        def _on_val(res):
            (
                measured,
                cali_pred,
                att_pos,
                laser_pwr,
                bp_positions,
                raw,
                factor,
            ) = res
            self._set_bp_label(bp_positions)
            try:
                unit = self._pc.powermeter.unit
            except Exception:
                unit = "a.u."

            # When the meter is in the BFP the reported value is the raw reading
            # *projected* to the sample plane (× T_obj), not a direct sample-
            # plane measurement — label it "Projected" and show the arithmetic.
            if factor is not None and factor != 1.0:
                label = "Projected sample-plane power"
                trans_note = f" (= measured {raw:.3f} {unit} in BFP × T_obj={factor:.4f})"
            elif pm_is_bfp and not factor_available:
                label = "Measured power"
                trans_note = (
                    f" (⚠ BFP selected but no objective transmission factor "
                    f"for {laser} nm — reporting raw BFP reading as "
                    f"sample-plane power, uncorrected)"
                )
            else:
                label = "Measured power"
                trans_note = " (no objective transmission factor applied)"
            self._status.setText(f"{label}: {measured:.3f} {unit}{trans_note}")

            mm_err = self._update_mm_comment(
                laser,
                measured,
                unit,
                att_pos,
                laser_pwr,
                raw_power=raw,
                transmission=factor,
            )

            if cali_pred is not None and cali_pred > 0:
                cali_dev_pct = (measured - cali_pred) / cali_pred * 100.0
                self._emit_status(
                    f"Calibration deviation: {cali_dev_pct:+.1f}%"
                    f"  (calibration predicts {cali_pred:.3f} {unit},"
                    f" measured {measured:.3f} {unit})"
                )
            else:
                self._emit_status("Ready", 2000)

            if mm_err is not None:
                self._status.setText(
                    f"Measured: {measured:.3f} {unit}{trans_note}"
                    f" — MM comment error: {mm_err}"
                )

        self._run_hw(_do, "Measuring power…", on_result=_on_val)

    def _on_backlash_check(self):
        """Re-approach the current attenuator angle from both sides and report
        the power spread — a direct test for rotation-mount backlash."""
        if self._pc is None:
            return

        def _do():
            return self._pc.instrument.attenuator_hysteresis_probe(
                read_power=self._pc.powermeter.read
            )

        def _on_val(res):
            try:
                unit = self._pc.powermeter.unit
            except Exception:
                unit = "a.u."
            spread = res.get("power_spread_frac")
            if isinstance(spread, float) and spread == spread:
                spread_txt = "{:.1f}%".format(spread * 100.0)
            else:
                spread_txt = "n/a"
            msg = (
                "Backlash check @ {:.2f}: from below {:.3f} {}, from above "
                "{:.3f} {} → power spread {}".format(
                    res["target"],
                    res["power_from_below"],
                    unit,
                    res["power_from_above"],
                    unit,
                    spread_txt,
                )
            )
            self._status.setText(msg)
            self._emit_status(msg, 8000)

        self._run_hw(
            _do,
            "Backlash check (re-approaching from both sides)…",
            on_result=_on_val,
        )

    def _on_pin_calibration(self):
        """One-point rescale ('pin') the active calibration to the laser's
        current output, routing the beam to the meter exactly like Measure."""
        if self._pc is None:
            return
        inst = self._pc.instrument
        if not hasattr(inst, "pin_calibration"):
            self._status.setText(
                "Pin calibration is not available for this instrument."
            )
            return
        if not getattr(inst, "is_calibrated", False):
            QMessageBox.warning(
                self,
                "Not calibrated",
                "Calibrate (or load a calibration) before pinning.",
            )
            return
        laser = self._laser_combo.currentData()
        try:
            sel_enabled = inst.lasers[laser].enabled
        except Exception:
            sel_enabled = getattr(inst, "laser_enabled", False)
        if not sel_enabled:
            QMessageBox.warning(
                self,
                "Laser off",
                "Switch the laser on (and let it warm up) before pinning — "
                "the pin measures its current output.",
            )
            return

        bp_for_laser, turret_target = self._meter_routing(laser)

        def _do():
            # select the laser the user picked (like _on_set_power) so the pin
            # is measured on and stored for the right line, not curr_laser
            inst.laser = laser
            self._apply_meter_routing(bp_for_laser, turret_target)
            return inst.pin_calibration(read_power=self._pc.powermeter.read)

        def _on_val(res):
            f = res.get("factor", float("nan"))
            msg = (
                "Pinned {} nm calibration ×{:.3f} (measured {:.3g} vs model "
                "{:.3g} @ {:.1f}°).".format(
                    laser,
                    f,
                    res.get("measured", float("nan")),
                    res.get("predicted", float("nan")),
                    res.get("anchor_angle", float("nan")),
                )
            )
            if not res.get("shape_ok", True):
                msg += (
                    " ⚠ Not a pure rescale ({:+.1f}%FS at the check point): "
                    "the laser is probably still warming up, or the curve "
                    "shape genuinely changed. Let it warm up (~30 min) and "
                    "retry; if it persists, recalibrate this line.".format(
                        res.get("check_resid_fs", float("nan"))
                    )
                )
                QMessageBox.warning(self, "Pin check: not a pure rescale", msg)
            self._status.setText(msg)
            self._emit_status("Calibration pinned", 6000)
            self._update_range_label()

        self._run_hw(
            _do,
            "Pinning calibration (one-point rescale)…",
            on_result=_on_val,
        )

    def _toggle_pi_params(self):
        visible = not self._pi_panel.isVisible()
        self._pi_panel.setVisible(visible)
        self._btn_pi_params.setText(
            "▼ PI parameters" if visible else "▶ PI parameters"
        )

    def _on_mode_changed(self, _idx):
        """Enable feedback only for single-axis modes (not combined)."""
        self._update_feedback_enabled()
        self._update_range_label()

    def _update_feedback_enabled(self):
        mode = self._mode_combo.currentData()
        powermeter_ok = self._btn_measure.isEnabled()
        feedback_ok = powermeter_ok and mode != "combined"
        self._feedback_cb.setEnabled(feedback_ok)
        self._feedback_tol_spin.setEnabled(feedback_ok)
        if not feedback_ok:
            self._feedback_cb.setChecked(False)

    def set_powermeter_available(self, available):
        """Enable or disable powermeter-dependent controls.

        ``available`` is tri-state (True/False/None); None (not yet probed) and
        False both disable, so a plain bool coercion is right here."""
        enabled = bool(available)
        self._btn_measure.setEnabled(enabled)
        self._btn_backlash.setEnabled(enabled)
        self._btn_pin.setEnabled(enabled)
        self._update_feedback_enabled()

    def _on_all_on(self):
        if self._pc is None:
            return

        def _do():
            for laser in self._pc.instrument.lasers:
                self._pc.instrument.lasers[laser].enabled = True

        def _done():
            self._status.setText("All lasers switched on.")
            self._btn_onoff.setChecked(True)
            self._btn_onoff.setText("switch OFF")
            self._update_measure_hint()
            self._emit_status("Ready", 2000)

        self._run_hw(_do, "Switching all lasers on…", on_done=_done)

    def _on_all_off(self):
        if self._pc is None:
            return

        def _do():
            for laser in self._pc.instrument.lasers:
                self._pc.instrument.lasers[laser].enabled = False

        def _done():
            self._status.setText("All lasers switched off.")
            self._btn_onoff.setChecked(False)
            self._btn_onoff.setText("switch ON")
            self._update_measure_hint()
            self._emit_status("Ready", 2000)

        self._run_hw(_do, "Switching all lasers off…", on_done=_done)

    # ---- auto-off timer ------------------------------------------------
    @staticmethod
    def _format_countdown(seconds):
        seconds = max(0, int(seconds))
        h, rem = divmod(seconds, 3600)
        m, s = divmod(rem, 60)
        return "off in {:d}:{:02d}:{:02d}".format(h, m, s)

    def _on_autooff_toggled(self, armed):
        if armed:
            hours = self._autooff_hours.value()
            self._autooff_deadline = time.monotonic() + hours * 3600
            self._autooff_hours.setEnabled(False)
            self._btn_autooff.setText("Cancel")
            self._autooff_timer.start()
            self._autooff_tick()
            self._emit_status(
                "Auto-off armed: all lasers off in {:.1f} h.".format(hours),
                4000,
            )
        else:
            self._autooff_timer.stop()
            self._autooff_deadline = None
            self._autooff_hours.setEnabled(True)
            self._btn_autooff.setText("Arm")
            self._autooff_label.setText("")
        # Keep the group visible while armed even outside expert view.
        self._update_autooff_visibility()

    def _autooff_tick(self):
        if self._autooff_deadline is None:
            return
        remaining = self._autooff_deadline - time.monotonic()
        if remaining <= 0:
            # Disarm (resets the controls) then fire the shut-off.
            self._btn_autooff.setChecked(False)
            if self._pc is None:
                # No controller — be honest, don't claim lasers were switched
                # off (set_pc normally cancels the timer on disconnect; this is
                # the belt-and-suspenders path).
                self._autooff_label.setText(
                    "Auto-off elapsed — no microscope connected."
                )
                return
            self._autooff_label.setText("Auto-off fired — lasers off.")
            self._emit_status("Auto-off: switching all lasers off.", 0)
            self._on_all_off()
            return
        self._autooff_label.setText(self._format_countdown(remaining))

    def _sync_laser_toggle(self, laser=None):
        """Reflect a laser's actual on/off state onto the toggle button.

        Reads ``enabled`` for ``laser`` (the currently selected one if None) and
        sets the switch-ON/OFF button's checked state and label to match.
        """
        if self._pc is None:
            return
        if laser is None:
            laser = self._laser_combo.currentData()
        try:
            enabled = bool(self._pc.instrument.lasers[laser].enabled)
        except Exception as exc:
            self._status.setText(str(exc))
            return
        self._btn_onoff.setChecked(enabled)
        self._btn_onoff.setText("switch OFF" if enabled else "switch ON")

    def refresh_laser_toggle(self):
        """Re-sync the on/off button with the hardware's actual laser state.

        A calibration run switches every laser off when it finishes, but this
        tab's toggle is only updated on user interaction, so it would be left
        showing "switch OFF" (on) for the selected laser. Called from the
        calibration-finished hook so the button isn't left stale.
        """
        self._sync_laser_toggle()

    # ── Hardware state helpers ───────────────────────────────────────────────

    def _refresh_hw_state(self, laser=None):
        """Read back attenuator position and laser power into spinboxes.

        Called on the main thread immediately after a set-power action
        finishes.
        """
        if self._pc is None:
            return
        if laser is None:
            laser = self._laser_combo.currentData()
        try:
            pos = self._pc.instrument.attenuator.curr_pos()
            if pos is not None:
                self._hw_att_spin.setValue(float(pos))
        except Exception:
            pass
        try:
            if laser and hasattr(self._pc.instrument, "lasers"):
                pwr = self._pc.instrument.lasers[laser].power
                if pwr is not None:
                    self._hw_pwr_spin.setValue(float(pwr))
        except Exception:
            pass

    def _check_power_in_range(self, pwr, mode, laser):
        """Return True if pwr is reachable in this mode, else warn and
        return False. Catches the request before it reaches the calibration
        model, which would otherwise raise a bare out-of-range error."""
        try:
            lo, hi = self._pc.instrument.accessible_power_range(mode, laser)
        except Exception as exc:
            # cannot determine the range (e.g. not calibrated) — let the
            # hardware call report the problem
            logger.debug("Could not check power range: %s", exc)
            return True

        tol = 1e-6 * max(abs(hi), 1.0)
        if lo - tol <= pwr <= hi + tol:
            return True

        QMessageBox.warning(
            self,
            "Power out of range",
            f"{pwr:g} mW is not reachable for laser {laser} nm in mode\n"
            f'"{self._mode_combo.currentText()}".\n\n'
            f"Accessible range in this mode: {lo:.2f} – {hi:.2f} mW.\n\n"
            "Choose a power within the range, or switch to a mode that "
            "adjusts the other axis as well.",
        )
        return False

    def refresh_calibration_state(self):
        """Re-sync the calibration-dependent UI after a calibration run.

        A run reloads the instrument's calibration database at the end, but
        this tab's range label is only recomputed on user interaction, so it
        would keep showing the pre-run value. Refresh it here; also reload
        defensively should the instrument-side reload have failed, so the tab
        is never wedged as "not calibrated" when a calibration exists.
        """
        if self._pc is None:
            return
        if not getattr(self._pc.instrument, "is_calibrated", False):
            try:
                self._pc.instrument.load_calibration_database()
            except Exception:
                pass
        self._update_range_label()

    def _update_range_label(self):
        """Compute and display the accessible power range for the mode.

        Also refreshes the modeled-power plot, so both stay in sync with the
        current laser / laser-power / mode wherever the range is updated.
        """
        if self._pc is None or not getattr(
            self._pc.instrument, "is_calibrated", False
        ):
            self._range_label.setText("Range: N/A (not calibrated)")
        else:
            laser = self._laser_combo.currentData()
            mode = self._mode_combo.currentData()
            try:
                lo, hi = self._pc.instrument.accessible_power_range(
                    mode, laser
                )
                self._range_label.setText(f"Range: {lo:.2f} – {hi:.2f} mW")
            except Exception:
                self._range_label.setText("Range: N/A")
        self._update_power_plot()
        self._refresh_power_slider()

    @staticmethod
    def _eval_power(az, grid, bfp):
        """``estimate_power`` over the whole angle ``grid`` (× ``bfp``).

        Vectorised when the analyzer accepts an array, else a scalar loop.
        """
        try:
            vals = np.asarray(az.estimate_power(grid), dtype=float)
            if vals.shape != grid.shape:
                raise ValueError("estimate_power did not vectorise")
        except Exception:
            vals = np.asarray(
                [az.estimate_power(g) for g in grid], dtype=float
            )
        return vals * bfp

    def _model_curves(self, inst, laser, power, grid):
        """``(base, effective)`` sample-plane power across ``grid`` angles for
        a given laser power.

        ``base`` is the model without the one-point pin; ``effective`` applies
        it (so the dashed/operating-point curve sits on it). Uses the exact
        preset analyzer when ``power`` is a calibrated level, else linearly
        interpolates the two bracketing presets (matching a continuous,
        between-presets laser power). ``estimate_power`` is evaluated once per
        needed level. Falls back to the single active analyzer when the
        per-level analyzers aren't available. Returns ``(None, None)`` if
        nothing can be evaluated.
        """
        try:
            bfp = float(inst._bfp_factor(laser))
        except Exception:
            bfp = 1.0
        analyzers = getattr(inst, "_analyzers", None)
        if not analyzers:
            az = getattr(inst, "analyzer", None)
            if az is None:
                return None, None
            base = self._eval_power(az, grid, bfp)
            try:
                pin = float(inst._pin_factor())
            except Exception:
                pin = 1.0
            return base, base * pin

        def raw_pin(level):
            raw = self._eval_power(analyzers[level], grid, bfp)
            try:
                pin = float(inst._pin_for(laser, level))
            except Exception:
                pin = 1.0
            return raw, pin

        levels = sorted(analyzers.keys(), key=lambda k: float(k))
        flev = [float(k) for k in levels]
        p = float(power)
        if p <= flev[0]:
            raw, pin = raw_pin(levels[0])
            return raw, raw * pin
        if p >= flev[-1]:
            raw, pin = raw_pin(levels[-1])
            return raw, raw * pin
        # bracket the between-presets power (levels ascending)
        i = 1
        while i < len(flev) and flev[i] < p:
            i += 1
        lo_raw, lo_pin = raw_pin(levels[i - 1])
        hi_raw, hi_pin = raw_pin(levels[i])
        w = (p - flev[i - 1]) / (flev[i] - flev[i - 1])
        base = lo_raw * (1 - w) + hi_raw * w
        effective = (lo_raw * lo_pin) * (1 - w) + (hi_raw * hi_pin) * w
        return base, effective

    def _model_curve(self, inst, laser, power, grid, with_pin):
        """``_model_curves`` convenience: the base or the pinned curve."""
        base, effective = self._model_curves(inst, laser, power, grid)
        return effective if with_pin else base

    def _update_power_plot(self, preview_power=None):
        """Draw modeled beam power vs. attenuator angle for the current laser.

        Evaluates the calibration model across the attenuator control range
        (projected to the sample plane) at the current — or ``preview_power``
        (slider-dragged) — laser power, and marks the current operating point.
        A no-op when matplotlib is unavailable; shows an explanatory title when
        not calibrated.
        """
        if self._power_canvas is None:
            return
        ax = self._power_ax
        ax.clear()
        self._plot_grid = None  # disables hover/click until redrawn
        self._plot_power = None
        self._hover_annot = None
        inst = getattr(self._pc, "instrument", None) if self._pc else None
        if inst is None or not getattr(inst, "is_calibrated", False):
            ax.set_title("model power vs. angle — not calibrated", fontsize=9)
            ax.set_xticks([])
            ax.set_yticks([])
            self._power_canvas.draw_idle()
            return
        try:
            laser = inst.curr_laser
            params = inst.analyzer.analysis_parameters
            lo = float(params.get("min", 0))
            hi = float(params.get("max", 180))
            if lo > hi:  # keep the grid ascending (np.interp needs that)
                lo, hi = hi, lo
            grid = np.linspace(lo, hi, 240)
            # The laser power the curve is drawn for: the slider preview while
            # dragging, else the live hardware laser power (which, in
            # fixed-attenuator mode, can sit between calibrated presets).
            if preview_power is not None:
                shown = float(preview_power)
            else:
                try:
                    shown = float(inst.lasers[laser].power)
                except Exception:
                    shown = float(inst.curr_laserpower)
            base, effective = self._model_curves(inst, laser, shown, grid)
            if base is None:
                raise ValueError("no model for this laser power")
            if effective is None:
                effective = base
            ax.plot(grid, base, "-", color="#1f77b4", lw=1.6, label="model")
            # The curve hover/click reads off is the one power is actually set
            # from: the pinned curve when a one-point pin is active, else the
            # base model. The operating point sits on it.
            if not np.allclose(effective, base):
                ax.plot(
                    grid,
                    effective,
                    "--",
                    color="#1f77b4",
                    lw=1.4,
                    label="pinned",
                )
            self._plot_grid = grid
            self._plot_power = effective
            # Current operating point: the live attenuator angle, with its
            # power read off the drawn curve so it always sits on it.
            try:
                cur_ang = float(inst.attenuator.curr_pos())
                cur_pwr = float(np.interp(cur_ang, grid, effective))
                ax.plot(
                    cur_ang,
                    cur_pwr,
                    "o",
                    color="#d62728",
                    ms=6,
                    label="current",
                )
                ax.annotate(
                    "{:.2f} mW".format(cur_pwr),
                    (cur_ang, cur_pwr),
                    textcoords="offset points",
                    xytext=(6, 6),
                    fontsize=7,
                    color="#d62728",
                )
            except Exception:
                pass
            # Hover annotation (updated in _on_plot_hover), hidden until used.
            self._hover_annot = ax.annotate(
                "",
                (0, 0),
                textcoords="offset points",
                xytext=(8, 8),
                fontsize=7,
                bbox=dict(boxstyle="round", fc="#ffffcc", ec="0.5", alpha=0.9),
            )
            self._hover_annot.set_visible(False)
            ax.set_xlabel("attenuator angle", fontsize=8)
            # The curves are projected to the sample plane (×T_obj) in
            # _model_curves, so label the axis accordingly.
            ax.set_ylabel("sample-plane power [mW]", fontsize=8)
            ax.set_title(
                "model sample-plane power — {} nm @ {:g} mW  "
                "(click to set)".format(laser, shown),
                fontsize=9,
            )
            ax.grid(True, alpha=0.3)
            ax.tick_params(labelsize=7)
            ax.legend(fontsize=7, loc="best")
        except Exception as exc:
            logger.debug("Could not draw power plot: %s", exc)
            self._plot_grid = None
            self._plot_power = None
            self._hover_annot = None
            ax.set_title("model power vs. angle — unavailable", fontsize=9)
        self._power_canvas.draw_idle()

    def _refresh_power_slider(self):
        """Sync the laser-power slider to the current laser's preset levels.

        Ticks mark the calibrated levels; the handle reflects the live laser
        power. Disabled when uncalibrated. Skipped while the user is dragging
        so it doesn't fight the drag.
        """
        slider = getattr(self, "_power_slider", None)
        if slider is None or slider.isSliderDown():
            return
        inst = getattr(self._pc, "instrument", None) if self._pc else None
        presets = []
        if inst is not None and getattr(inst, "is_calibrated", False):
            try:
                presets = sorted(float(p) for p in inst._power_ranges.index)
            except Exception:
                presets = []
        if not presets:
            slider.setEnabled(False)
            slider.configure(0.0, 1.0, [])
            self._power_level_label.setText("—")
            return
        slider.setEnabled(True)
        slider.configure(presets[0], presets[-1], presets)
        try:
            cur = float(inst.lasers[inst.curr_laser].power)
        except Exception:
            try:
                cur = float(inst.curr_laserpower)
            except Exception:
                cur = presets[0]
        slider.set_power(cur)
        self._power_level_label.setText("{:g} mW".format(cur))

    def _slider_power(self):
        """The laser power the slider currently represents, snapped to a
        preset outside fixed-attenuator (continuous) mode."""
        p = self._power_slider.power()
        if self._mode_combo.currentData() != "fixed_attenuator":
            p = self._power_slider.nearest_preset(p)
        return p

    def _on_power_slider_moved(self, _value):
        """Live preview: redraw the plot for the dragged laser power only
        (no hardware change until release)."""
        if self._power_slider is None or self._pc is None:
            return
        p = self._slider_power()
        self._power_level_label.setText("{:g} mW".format(p))
        self._update_power_plot(preview_power=p)

    def _on_power_slider_released(self):
        """Commit the dragged laser power to the hardware."""
        if self._power_slider is None or self._pc is None:
            return
        # Respect an in-flight run: the Set button is disabled then, so a
        # slider release must not start a second, concurrent hardware op.
        # Snap the handle back to the live power so the drag isn't left
        # looking applied.
        if not self._btn_set.isEnabled():
            self._refresh_power_slider()
            return
        mode = self._mode_combo.currentData()
        p = self._slider_power()
        if mode != "fixed_attenuator":
            self._power_slider.set_power(p)  # snap the handle to the preset
        inst = self._pc.instrument
        laser = inst.curr_laser

        def _do():
            if mode == "fixed_attenuator":
                # continuous: set the raw laser power (no preset analyzer)
                inst.lasers[laser].power = p
            else:
                inst.laserpower = p
            inst.record_state()

        def _done():
            self._status.setText("Laser power set to {:g} mW.".format(p))
            self._emit_status("Ready", 2000)
            self._refresh_hw_state(laser)
            self._update_range_label()

        self._run_hw(
            _do, "Setting laser power to {:g} mW…".format(p), on_done=_done
        )

    def _power_at_event(self, event):
        """Modeled (angle, power) under a plot event, or ``None``.

        ``None`` when the plot has no live curve, the event is outside the
        axes, or the cursor is beyond the attenuator range. ``_plot_grid`` and
        ``_plot_power`` are always set/cleared together by _update_power_plot.
        """
        if (
            self._plot_grid is None
            or self._plot_power is None
            or event.inaxes is not self._power_ax
            or event.xdata is None
        ):
            return None
        x = float(event.xdata)
        if x < float(self._plot_grid[0]) or x > float(self._plot_grid[-1]):
            return None
        return x, float(np.interp(x, self._plot_grid, self._plot_power))

    def _on_plot_hover(self, event):
        """Show the modeled power at the hovered attenuator angle."""
        if self._power_canvas is None or self._hover_annot is None:
            return
        at = self._power_at_event(event)
        if at is None:
            if self._hover_annot.get_visible():
                self._hover_annot.set_visible(False)
                self._power_canvas.draw_idle()
            return
        x, p = at
        text = "{:.1f}°\n{:.2f} mW".format(x, p)
        # Motion events fire continuously; only redraw when something changed.
        if (
            self._hover_annot.get_visible()
            and self._hover_annot.get_text() == (text)
        ):
            return
        self._hover_annot.xy = (x, p)
        self._hover_annot.set_text(text)
        self._hover_annot.set_visible(True)
        self._power_canvas.draw_idle()

    def _on_plot_click(self, event):
        """Left-click the plot to set the modeled power at that angle."""
        if self._pc is None or getattr(event, "button", None) != 1:
            return
        # Respect an in-flight set/feedback run: the Set button is disabled
        # then, so clicking the plot must not start a second, concurrent run.
        if not self._btn_set.isEnabled():
            return
        at = self._power_at_event(event)
        if at is None:
            return
        p = at[1]
        if not np.isfinite(p) or p < 0:
            return
        self._pwr_spin.setValue(p)
        self._on_set_power()

    def _on_hw_refresh(self):
        """Read attenuator position and laser power from hardware."""
        if self._pc is None:
            return

        def _do():
            result = {}
            try:
                pos = self._pc.instrument.attenuator.curr_pos()
                if pos is not None:
                    result["att_pos"] = float(pos)
            except Exception:
                pass
            try:
                laser = self._pc.instrument.curr_laser
                pwr = self._pc.instrument.lasers[laser].power
                if pwr is not None:
                    result["laser_pwr"] = float(pwr)
            except Exception:
                pass
            result["beampath"] = self._read_bp_positions()
            return result

        def _on_result(result):
            if "att_pos" in result:
                self._hw_att_spin.setValue(result["att_pos"])
            if "laser_pwr" in result:
                self._hw_pwr_spin.setValue(result["laser_pwr"])
            self._set_bp_label(result.get("beampath"))
            self._status.setText("Hardware state refreshed.")
            self._emit_status("Ready", 2000)
            self._update_power_plot()

        self._run_hw(_do, "Refreshing hardware state…", on_result=_on_result)

    def _on_hw_att_set(self):
        if self._pc is None:
            return
        pos = self._hw_att_spin.value()

        def _do():
            self._pc.instrument.attenuator.set(pos)
            self._pc.instrument.record_state()

        def _done():
            self._status.setText(f"Attenuator set to {pos:.3f}.")
            self._emit_status("Ready", 2000)
            self._update_power_plot()

        self._run_hw(_do, f"Setting attenuator to {pos:.3f}…", on_done=_done)

    def _on_hw_att_home(self):
        if self._pc is None:
            return

        def _do():
            self._pc.instrument.attenuator.home()
            self._pc.instrument.record_state()

        def _done():
            self._status.setText("Attenuator homed.")
            self._emit_status("Ready", 2000)
            try:
                pos = self._pc.instrument.attenuator.curr_pos()
                if pos is not None:
                    self._hw_att_spin.setValue(float(pos))
            except Exception:
                pass
            self._update_power_plot()

        self._run_hw(_do, "Homing attenuator…", on_done=_done)

    def _on_hw_pwr_set(self):
        if self._pc is None:
            return
        pwr = self._hw_pwr_spin.value()

        def _do():
            self._pc.instrument.laserpower = pwr
            self._pc.instrument.record_state()
            return self._pc.instrument.is_calibrated

        def _on_result(calibrated):
            self._update_range_label()
            if calibrated:
                self._status.setText(f"Laser power set to {pwr} mW.")
                self._emit_status("Ready", 2000)
            else:
                msg = (
                    f"Laser power set to {pwr} mW, but no calibration "
                    "exists for this power. The instrument is uncalibrated "
                    "until a calibrated power is selected or this power is "
                    "calibrated."
                )
                self._status.setText(msg)
                self._emit_status(msg, 5000)
                QMessageBox.warning(self, "Uncalibrated laser power", msg)

        self._run_hw(
            _do, f"Setting laser power to {pwr} mW…", on_result=_on_result
        )


# ---------------------------------------------------------------------------
# Tab 4 — Database
# ---------------------------------------------------------------------------


def _run_span(run):
    """Short 'HH:MM' or 'HH:MM–HH:MM' time span of a run."""
    span = run["start"][11:]
    if run["end"] != run["start"]:
        span += "–" + run["end"][11:]
    return span


def _plot_run_amplitudes(ax, runs, title=""):
    """Plot amplitude vs laser power for each run.

    Colour approximates each wavelength's visible-spectrum colour (shared
    across runs); each run gets a distinct line style *and* marker so its
    legend entries are told apart even at the same colour. Each ``run`` is a
    dict with an ``amplitudes`` map ``{wavelength: {power: max}}`` (see
    :func:`monet.io.list_calibration_runs` with ``ana_config``).
    """
    ax.clear()
    styles = ["-", "--", ":", "-."]
    markers = ["o", "s", "^", "D"]
    plotted = False
    for ri, run in enumerate(runs):
        style = styles[ri % len(styles)]
        marker = markers[ri % len(markers)]
        amps = run.get("amplitudes") or {}
        tag = "{} {}".format(
            run.get("powermeter_type", ""), run.get("date", "")
        )
        for wl in sorted(amps, key=float):
            pts = amps[wl]
            if not pts:
                continue
            powers = sorted(pts, key=float)
            ax.plot(
                powers,
                [pts[p] for p in powers],
                marker=marker,
                linestyle=style,
                color=wavelength_to_rgb(wl),
                label="{:g} nm · {}".format(float(wl), tag),
            )
            plotted = True
    ax.set_xlabel("laser power set-point [mW]", fontsize=8)
    ax.set_ylabel("max power [mW]", fontsize=8)
    if title:
        ax.set_title(title, fontsize=9)
    ax.tick_params(labelsize=7)
    ax.grid(True, alpha=0.3)
    if plotted:
        # A longer handle makes the dash pattern visible in the legend.
        ax.legend(fontsize=6, handlelength=3)
    else:
        ax.text(
            0.5,
            0.5,
            "select run(s) to plot",
            ha="center",
            va="center",
            transform=ax.transAxes,
            fontsize=8,
        )


class RunPairDialog(QDialog):
    """Curate which calibration runs define the objective transmission factor.

    Runs (from :func:`monet.io.list_calibration_runs`) are grouped by
    power-meter position. Each run has a **checkbox** marking whether it is used
    for the transmission factor; **clicking** a run shows its amplitude-vs-power
    curves in the graph (click/focus = view, checkbox = use). The tick state is
    restored from the stored pairs, so the dialog can be reopened to review and
    change which runs are in use. On accept, every ticked sample run is paired
    with every ticked BFP run.
    """

    def __init__(self, runs, used_sample=None, used_bfp=None, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Transmission runs — select which to use")
        self._used_sample = used_sample or set()
        self._used_bfp = used_bfp or set()
        self.checked_samples = []
        self.checked_bfps = []

        layout = QVBoxLayout(self)
        layout.addWidget(
            QLabel(
                "Tick the sample-plane and BFP runs to use for the objective "
                "transmission factor; click a run to view its amplitude "
                "curves below. Ticked sample and BFP runs are paired "
                "automatically by wavelength and power, and remembered."
            )
        )

        lists_row = QHBoxLayout()
        self._sample_list = QListWidget()
        self._bfp_list = QListWidget()
        for lst, pm, used in (
            (self._sample_list, POWERMETER_SAMPLE, self._used_sample),
            (self._bfp_list, POWERMETER_BFP, self._used_bfp),
        ):
            for r in runs:
                if r["powermeter_type"] != pm:
                    continue
                item = QListWidgetItem(self._fmt_run(r))
                item.setData(Qt.ItemDataRole.UserRole, r)
                item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                item.setCheckState(
                    Qt.CheckState.Checked
                    if self._run_used(r, used)
                    else Qt.CheckState.Unchecked
                )
                lst.addItem(item)
            lst.itemSelectionChanged.connect(self._update)
            lst.itemChanged.connect(self._update)

        for title, lst in (
            ("Sample-plane runs", self._sample_list),
            ("BFP runs", self._bfp_list),
        ):
            col = QVBoxLayout()
            col.addWidget(QLabel(title))
            col.addWidget(lst)
            lists_row.addLayout(col)
        layout.addLayout(lists_row)

        # Amplitude-vs-power graph of the clicked (focused) runs.
        self._canvas = None
        try:
            from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg
            from matplotlib.figure import Figure

            self._fig = Figure(figsize=(5, 2.6), tight_layout=True)
            self._ax = self._fig.add_subplot(111)
            self._canvas = FigureCanvasQTAgg(self._fig)
            self._canvas.setMinimumHeight(220)
            layout.addWidget(self._canvas)
        except Exception:
            self._canvas = None

        self._preview = QLabel("")
        layout.addWidget(self._preview)

        btn_row = QHBoxLayout()
        btn_row.addStretch()
        btn_cancel = QPushButton("Cancel")
        btn_cancel.clicked.connect(self.reject)
        btn_row.addWidget(btn_cancel)
        self._btn_ok = QPushButton("Save selection")
        self._btn_ok.clicked.connect(self.accept)
        btn_row.addWidget(self._btn_ok)
        layout.addLayout(btn_row)
        self.resize(720, 580)
        self._update()

    @staticmethod
    def _fmt_run(r):
        wls = "/".join("{:g}".format(w) for w in r["wavelengths"])
        pwrs = "/".join("{:g}".format(p) for p in r["powers"])
        return "{} {}  ·  {} cals  ·  {} nm  ·  {} mW".format(
            r["date"], _run_span(r), r["n_cals"], wls, pwrs
        )

    @staticmethod
    def _run_used(run, used):
        for wl, power, date, time_v in run["members"]:
            key = (float(wl), float(power), str(date)[:10], str(time_v)[:5])
            if key in used:
                return True
        return False

    @staticmethod
    def _focused(lst):
        items = lst.selectedItems()
        return items[0].data(Qt.ItemDataRole.UserRole) if items else None

    @staticmethod
    def _checked(lst):
        out = []
        for i in range(lst.count()):
            it = lst.item(i)
            if it.checkState() == Qt.CheckState.Checked:
                out.append(it.data(Qt.ItemDataRole.UserRole))
        return out

    def _update(self, *args):
        self.checked_samples = self._checked(self._sample_list)
        self.checked_bfps = self._checked(self._bfp_list)
        self._preview.setText(
            "Using {} sample-plane and {} BFP run(s).".format(
                len(self.checked_samples), len(self.checked_bfps)
            )
        )
        if self._canvas is not None:
            chosen = [
                r
                for r in (
                    self._focused(self._sample_list),
                    self._focused(self._bfp_list),
                )
                if r is not None
            ]
            _plot_run_amplitudes(
                self._ax, chosen, "clicked runs — amplitude vs laser power"
            )
            self._canvas.draw_idle()


class DatabaseTab(_MonetTab):
    """Tab for exploring calibration runs and objective transmission factors.

    The left table lists 2D calibration *runs* (grouped from the database by
    power-meter position and time); selecting one or more plots their
    amplitude-vs-laser-power curves on the right.
    """

    status = pyqtSignal(str, int)
    # Emitted after the objective transmission factors change (recompute /
    # remove), so the window can refresh the Set Power tab's live control.
    factors_changed = pyqtSignal()

    RUN_COLUMNS = [
        "Date",
        "Time",
        "Position",
        "Wavelengths (nm)",
        "Powers (mW)",
        "#",
        "Comment",
    ]

    def __init__(self, parent=None):
        super().__init__(parent)
        self._pc = None
        self._db_fname = None
        self._runs = []
        self._active_worker = None
        self._factor_worker = None  # keep alive to prevent GC
        self._factor_canvas = None
        self._factor_ax = None
        self._runs_canvas = None
        self._runs_ax = None
        self._build_ui()

    def _emit_status(self, msg, timeout_ms=0):
        self.status.emit(msg, timeout_ms)

    def _build_ui(self):
        layout = QVBoxLayout(self)

        # Top controls. The tab always shows the connected microscope only
        # (other scopes are reachable via the web dashboard link below).
        ctrl_row = QHBoxLayout()
        btn_refresh = QPushButton("Refresh")
        btn_refresh.clicked.connect(self._on_refresh)
        ctrl_row.addWidget(btn_refresh)
        self._btn_delete_run = QPushButton("Delete run")
        self._btn_delete_run.setEnabled(False)
        self._btn_delete_run.setToolTip(
            "Delete every calibration belonging to the selected run(s) from "
            "the database."
        )
        self._btn_delete_run.clicked.connect(self._on_delete_run)
        ctrl_row.addWidget(self._btn_delete_run)
        ctrl_row.addStretch()
        layout.addLayout(ctrl_row)

        # Database link (shown when database is an HTTP server URL)
        self._db_link_label = QLabel("")
        self._db_link_label.setOpenExternalLinks(True)
        self._db_link_label.setTextFormat(Qt.TextFormat.RichText)
        layout.addWidget(self._db_link_label)

        # Runs table (left) + amplitude-vs-power plot (right).
        split = QSplitter(Qt.Orientation.Horizontal)
        self._table = QTableWidget(0, len(self.RUN_COLUMNS))
        self._table.setHorizontalHeaderLabels(self.RUN_COLUMNS)
        self._table.setSelectionBehavior(
            QAbstractItemView.SelectionBehavior.SelectRows
        )
        self._table.setSelectionMode(
            QAbstractItemView.SelectionMode.ExtendedSelection
        )
        self._table.setEditTriggers(
            QAbstractItemView.EditTrigger.NoEditTriggers
        )
        self._table.horizontalHeader().setSectionResizeMode(
            QHeaderView.ResizeMode.ResizeToContents
        )
        self._table.horizontalHeader().setStretchLastSection(True)
        self._table.itemSelectionChanged.connect(self._plot_selected_runs)
        self._table.setMinimumWidth(340)
        split.addWidget(self._table)

        try:
            from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg
            from matplotlib.figure import Figure

            self._runs_fig = Figure(figsize=(4.5, 3.0), tight_layout=True)
            self._runs_ax = self._runs_fig.add_subplot(111)
            self._runs_canvas = FigureCanvasQTAgg(self._runs_fig)
            self._runs_canvas.setMinimumWidth(340)
            split.addWidget(self._runs_canvas)
            split.setSizes([420, 520])
        except Exception:
            self._runs_canvas = None
            split.addWidget(QLabel("matplotlib not available — no plot."))
        layout.addWidget(split, 1)

        # Status
        self._status = QLabel("")
        layout.addWidget(self._status)

        # Correction factors section
        sep = QFrame()
        sep.setFrameShape(QFrame.Shape.HLine)
        sep.setFrameShadow(QFrame.Shadow.Sunken)
        layout.addWidget(sep)
        factors_hdr = QHBoxLayout()
        factors_hdr.addWidget(QLabel("Objective Transmission (sample / BFP)"))
        factors_hdr.addStretch()
        self._btn_add_pair = QPushButton("Pair runs…")
        self._btn_add_pair.setEnabled(False)
        self._btn_add_pair.setToolTip(
            "Pick a whole sample-plane calibration run and a whole BFP run; "
            "their single calibrations are paired automatically by wavelength "
            "and power to compute the objective transmission factors. Stored "
            "pairs are remembered and drive the plot below."
        )
        self._btn_add_pair.clicked.connect(self._on_add_pairing)
        factors_hdr.addWidget(self._btn_add_pair)
        self._btn_remove_pair = QPushButton("Remove pair")
        self._btn_remove_pair.setEnabled(False)
        self._btn_remove_pair.setToolTip(
            "Remove the selected manually-added transmission pair."
        )
        self._btn_remove_pair.clicked.connect(self._on_remove_pair)
        factors_hdr.addWidget(self._btn_remove_pair)
        self._btn_compute_transmission = QPushButton("Auto-compute")
        self._btn_compute_transmission.setEnabled(False)
        self._btn_compute_transmission.setToolTip(
            "Automatically pair same-day sample-plane and BFP calibrations "
            "and compute the transmission factor for each wavelength."
        )
        self._btn_compute_transmission.clicked.connect(
            self._on_compute_transmission
        )
        factors_hdr.addWidget(self._btn_compute_transmission)
        self._btn_set_factor = QPushButton("Set factor manually…")
        self._btn_set_factor.setEnabled(False)
        self._btn_set_factor.setToolTip(
            "Enter the objective transmission factor (P_sample / P_bfp) for a "
            "wavelength by hand, bypassing auto-computation. Use this when the "
            "paired runs give an implausible value. Applied to power-setting "
            "immediately."
        )
        self._btn_set_factor.clicked.connect(self._on_set_factor_manually)
        factors_hdr.addWidget(self._btn_set_factor)
        layout.addLayout(factors_hdr)
        # Shows the manually-selected pairs when any exist, otherwise the
        # auto-computed factors.  ``_showing_manual_pairs`` tracks which.
        self._showing_manual_pairs = False
        self._factors_table = QTableWidget(0, 6)
        self._factors_table.setHorizontalHeaderLabels(
            [
                "Microscope",
                "Wavelength (nm)",
                "Power (mW)",
                "Date",
                "transmission_objective",
                "n / std",
            ]
        )
        self._factors_table.setSelectionBehavior(
            QAbstractItemView.SelectionBehavior.SelectRows
        )
        self._factors_table.setEditTriggers(
            QAbstractItemView.EditTrigger.NoEditTriggers
        )
        self._factors_table.horizontalHeader().setSectionResizeMode(
            QHeaderView.ResizeMode.ResizeToContents
        )
        self._factors_table.horizontalHeader().setStretchLastSection(True)
        self._factors_table.setMaximumHeight(150)
        self._factors_table.itemSelectionChanged.connect(
            self._update_pair_buttons
        )
        layout.addWidget(self._factors_table)

        # Transmission-factor plot: one point per (date, wavelength, laser
        # power), so drift and per-input outliers are visible at a glance.
        try:
            from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg
            from matplotlib.figure import Figure

            self._factor_fig = Figure(figsize=(5, 2.6), tight_layout=True)
            self._factor_ax = self._factor_fig.add_subplot(111)
            self._factor_canvas = FigureCanvasQTAgg(self._factor_fig)
            self._factor_canvas.setMinimumHeight(200)
            layout.addWidget(self._factor_canvas)
        except Exception:
            self._factor_canvas = None
            layout.addWidget(
                QLabel(
                    "matplotlib not available — no transmission-factor plot."
                )
            )

    def set_pc(self, pc):
        self._pc = pc
        if pc is not None:
            self._db_fname = pc.instrument.config.get("database")
        else:
            self._db_fname = None
        self._btn_compute_transmission.setEnabled(pc is not None)
        self._btn_set_factor.setEnabled(pc is not None)
        self._update_db_link()
        self._on_refresh()

    def _current_scope(self):
        """Name of the connected microscope, or None. The tab shows only it."""
        if self._pc is None:
            return None
        try:
            return self._pc.instrument.config["index"].get("name")
        except Exception:
            return None

    def _update_db_link(self):
        db = self._db_fname or ""
        if db.startswith("http://") or db.startswith("https://"):
            docs_url = db.rstrip("/") + "/dashboard"
            self._db_link_label.setText(
                f'Server: <a href="{docs_url}">{docs_url}</a>'
            )
        else:
            self._db_link_label.setText(f"File: {db}" if db else "")

    def _ana_config(self):
        if self._pc is None:
            return None
        try:
            return self._pc.instrument.config["analysis"]
        except Exception:
            return None

    def _on_refresh(self):
        if self._db_fname is None:
            self._status.setText("No database configured.")
            return
        try:
            self._runs = io.list_calibration_runs(
                self._db_fname, self._current_scope(), self._ana_config()
            )
        except Exception as exc:
            self._status.setText(f"Error loading database: {exc}")
            self._runs = []
        self._table.setRowCount(0)

        _pos_label = {POWERMETER_SAMPLE: "sample plane", POWERMETER_BFP: "BFP"}
        for run in self._runs:
            r = self._table.rowCount()
            self._table.insertRow(r)
            wls = "/".join("{:g}".format(w) for w in run["wavelengths"])
            pwrs = "/".join("{:g}".format(p) for p in run["powers"])
            comment = run.get("comment", "")
            values = [
                run["date"],
                _run_span(run),
                _pos_label.get(run["powermeter_type"], run["powermeter_type"]),
                wls,
                pwrs,
                str(run["n_cals"]),
                comment,
            ]
            for col, val in enumerate(values):
                item = QTableWidgetItem(val)
                if self.RUN_COLUMNS[col] == "Comment" and comment:
                    item.setToolTip(comment)
                self._table.setItem(r, col, item)
            self._table.item(r, 0).setData(Qt.ItemDataRole.UserRole, run)

        if self._runs:
            self._status.setText("{} run(s)".format(len(self._runs)))
        else:
            # list_calibration_runs() swallows load errors to an empty list, so
            # an empty table is ambiguous (server unreachable? no rows for this
            # device? query error?). Probe once to tell the operator which —
            # otherwise a reachable-but-empty result looks identical to a
            # silent failure.
            self._status.setText(self._describe_empty())
        self._plot_selected_runs()
        self._refresh_factors_table()
        self._refresh_factor_plot()

    def _describe_empty(self):
        """Explain an empty run list: distinguish 'no rows for this device'
        from a read error (runs only when the table is empty).

        Note: load_database falls back to the local cache on a connection
        error, so a KeyError here means "no rows for this device in the server
        *or* the offline cache", which we report as not-found; only a non-cache
        read error surfaces as an error.
        """
        scope = self._current_scope()
        index = {DEVICE_TAG: scope} if scope else {}
        try:
            io.load_database(self._db_fname, index, time_idx="all")
        except KeyError:
            return "No calibrations found for '{}' in this database.".format(
                scope or "(any device)"
            )
        except Exception as exc:
            return "Could not read database: {}".format(exc)
        return "0 run(s)"

    def _selected_runs(self):
        """Run dicts for the currently-selected rows."""
        rows = sorted({idx.row() for idx in self._table.selectedIndexes()})
        runs = []
        for r in rows:
            item = self._table.item(r, 0)
            run = item.data(Qt.ItemDataRole.UserRole) if item else None
            if run:
                runs.append(run)
        return runs

    def _plot_selected_runs(self):
        """Plot amplitude vs laser power for the selected runs."""
        runs = self._selected_runs()
        self._btn_delete_run.setEnabled(bool(runs) and self._pc is not None)
        if self._runs_canvas is None:
            return
        _plot_run_amplitudes(self._runs_ax, runs, "amplitude vs laser power")
        self._runs_canvas.draw_idle()

    def _on_delete_run(self):
        runs = self._selected_runs()
        if not runs or self._db_fname is None:
            return
        n_cals = sum(r.get("n_cals", 0) for r in runs)
        reply = QMessageBox.question(
            self,
            "Delete run(s)",
            "Delete {} run(s) — {} calibration record(s) — from the "
            "database?\nThis cannot be undone.".format(len(runs), n_cals),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        db_fname = self._db_fname
        self._btn_delete_run.setEnabled(False)
        self._emit_status("Deleting run(s)…")

        def _do():
            deleted = 0
            for run in runs:
                deleted += io.delete_calibration_run(db_fname, run)
            return deleted

        def _on_result(deleted):
            self._active_worker = None
            self._emit_status(
                "Deleted {} calibration record(s).".format(deleted), 5000
            )
            self._on_refresh()

        def _on_error(msg):
            self._active_worker = None
            QMessageBox.critical(self, "Delete error", msg)
            self._on_refresh()

        worker = GenericWorker(_do)
        worker.result.connect(_on_result)
        worker.error.connect(_on_error)
        self._active_worker = worker
        worker.start()

    def _refresh_factors_table(self):
        """Show manually-selected pairs if any exist, else the auto factors."""
        self._factors_table.setRowCount(0)
        self._showing_manual_pairs = False
        if self._db_fname is None:
            self._update_pair_buttons()
            return
        scope = self._current_scope()
        try:
            pairs_df = io.load_factor_pairs(
                self._db_fname, device=scope if scope else None
            )
        except Exception:
            pairs_df = None

        if pairs_df is not None and not pairs_df.empty:
            self._showing_manual_pairs = True
            for _, row in pairs_df.iterrows():
                r = self._factors_table.rowCount()
                self._factors_table.insertRow(r)
                vals = [
                    str(row.get("device", "")),
                    str(row.get("wavelength", "")),
                    str(row.get("laser_power", "")),
                    str(row.get("date", "")),
                    self._fmt(row.get("factor", "")),
                    "n={}".format(row.get("n_points", "")),
                ]
                for c, v in enumerate(vals):
                    self._factors_table.setItem(r, c, QTableWidgetItem(v))
                # Keep the pair dict so it can be deleted from the store.
                self._factors_table.item(r, 0).setData(
                    Qt.ItemDataRole.UserRole, row.to_dict()
                )
            self._update_pair_buttons()
            return

        # Fallback: auto-computed factors (also used for power projection).
        try:
            factors_df = io.load_factors(
                self._db_fname, device=scope if scope else None
            )
        except Exception:
            factors_df = None
        if factors_df is not None and not factors_df.empty:
            for idx, row in factors_df.iterrows():
                if not isinstance(idx, tuple):
                    idx = (idx,)
                r = self._factors_table.rowCount()
                self._factors_table.insertRow(r)
                std_val = row.get("transmission_objective_std", "")
                vals = [
                    str(idx[0] if len(idx) > 0 else ""),
                    str(idx[1] if len(idx) > 1 else ""),
                    "",  # no per-power breakdown for auto factors
                    str(idx[2] if len(idx) > 2 else ""),
                    self._fmt(row.get("transmission_objective_mean", "")),
                    (
                        "std={:.4f}".format(std_val)
                        if isinstance(std_val, float)
                        else str(std_val)
                    ),
                ]
                for c, v in enumerate(vals):
                    self._factors_table.setItem(r, c, QTableWidgetItem(v))
        self._update_pair_buttons()

    def _update_pair_buttons(self):
        """Enable pair actions per selection / mode."""
        connected = self._pc is not None
        self._btn_add_pair.setEnabled(connected)
        can_remove = self._showing_manual_pairs and bool(
            self._factors_table.selectedIndexes()
        )
        self._btn_remove_pair.setEnabled(can_remove)

    @staticmethod
    def _fmt(v):
        try:
            return "{:.4f}".format(float(v))
        except (TypeError, ValueError):
            return str(v)

    def _on_add_pairing(self):
        """Scan calibration runs, then let the user pair a sample and BFP run."""
        if self._pc is None or self._db_fname is None:
            return
        try:
            ana_config = self._pc.instrument.config["analysis"]
        except Exception as exc:
            QMessageBox.critical(self, "Error", str(exc))
            return
        device = self._current_scope()
        db_fname = self._db_fname
        self._btn_add_pair.setEnabled(False)
        self._emit_status("Scanning calibration runs…")

        def _do():
            return io.list_calibration_runs(db_fname, device, ana_config)

        def _on_result(runs):
            self._active_worker = None
            self._btn_add_pair.setEnabled(True)
            self._emit_status("", 0)
            self._show_run_dialog(runs or [], ana_config)

        def _on_error(msg):
            self._active_worker = None
            self._btn_add_pair.setEnabled(True)
            QMessageBox.critical(self, "Error", msg)

        worker = GenericWorker(_do)
        worker.result.connect(_on_result)
        worker.error.connect(_on_error)
        self._active_worker = worker
        worker.start()

    def _used_run_keys(self):
        """(sample, bfp) sets of (wl, power, date, time) already used in pairs.

        Lets the dialog restore its checkboxes to the runs currently in use.
        """
        us, ub = set(), set()
        try:
            df = io.load_factor_pairs(
                self._db_fname, device=self._current_scope()
            )
        except Exception:
            return us, ub
        if not hasattr(df, "iterrows"):
            return us, ub

        def _v(row, key, fallback):
            v = row.get(key)
            if v is None or (isinstance(v, float) and v != v):
                v = row.get(fallback)
            return v

        for _, row in df.iterrows():
            try:
                wl = float(row["wavelength"])
                p = float(row["laser_power"])
            except (TypeError, ValueError, KeyError):
                continue
            us.add(
                (
                    wl,
                    p,
                    str(_v(row, "sample_date", "date"))[:10],
                    str(row.get("sample_time"))[:5],
                )
            )
            ub.add(
                (
                    wl,
                    p,
                    str(_v(row, "bfp_date", "date"))[:10],
                    str(row.get("bfp_time"))[:5],
                )
            )
        return us, ub

    def _show_run_dialog(self, runs, ana_config):
        samples = [
            r for r in runs if r["powermeter_type"] == POWERMETER_SAMPLE
        ]
        bfps = [r for r in runs if r["powermeter_type"] == POWERMETER_BFP]
        if not samples or not bfps:
            QMessageBox.information(
                self,
                "Not enough runs",
                "Need at least one sample-plane run and one BFP run for this "
                "microscope. Calibrate at both power-meter positions first.",
            )
            return
        used_sample, used_bfp = self._used_run_keys()
        dlg = RunPairDialog(runs, used_sample, used_bfp, self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        checked_s = list(dlg.checked_samples)
        checked_b = list(dlg.checked_bfps)
        db_fname = self._db_fname
        device = self._current_scope()
        self._emit_status("Storing transmission selection…")

        def _do():
            # The ticked runs are authoritative: clear the device's pairs and
            # recompute from every ticked sample × ticked BFP run.
            io.clear_factor_pairs(db_fname, device)
            total = 0
            for s in checked_s:
                for b in checked_b:
                    total += len(
                        io.compute_run_pair_factors(db_fname, s, b, ana_config)
                    )
            return total

        def _on_result(total):
            self._active_worker = None
            self._emit_status(
                "Stored {} transmission pair(s).".format(total), 5000
            )
            self._on_refresh()
            self._apply_factors_to_instrument()

        def _on_error(msg):
            self._active_worker = None
            QMessageBox.critical(self, "Error", msg)
            self._on_refresh()

        worker = GenericWorker(_do)
        worker.result.connect(_on_result)
        worker.error.connect(_on_error)
        self._active_worker = worker
        worker.start()

    def _on_remove_pair(self):
        if not self._showing_manual_pairs or self._db_fname is None:
            return
        rows = sorted(
            {idx.row() for idx in self._factors_table.selectedIndexes()}
        )
        if not rows:
            return
        removed = 0
        for r in rows:
            item = self._factors_table.item(r, 0)
            pair = item.data(Qt.ItemDataRole.UserRole) if item else None
            if pair:
                try:
                    removed += io.delete_factor_pair(self._db_fname, pair)
                except Exception as exc:
                    logger.debug("delete pair failed: %s", exc)
        self._emit_status("Removed {} pair(s).".format(removed), 4000)
        self._on_refresh()
        self._apply_factors_to_instrument()

    def _apply_factors_to_instrument(self):
        """Push freshly stored transmission factors into the live control.

        ``self._pc.instrument`` is the same object the Set Power tab actuates
        through; its ``_factors`` cache is only populated when the calibration
        is loaded, which is *before* the operator computes the factor here.
        Reload it in place so the sample-plane correction takes effect without
        a reconnect, then signal the window to refresh the dependent UI.
        """
        if self._pc is None:
            return
        try:
            self._pc.instrument.reload_factors()
        except Exception as exc:
            logger.debug("reload_factors failed: %s", exc)
        self.factors_changed.emit()

    def _refresh_factor_plot(self):
        """Redraw the transmission-factor plot.

        Manually-selected pairs take precedence; when none exist the auto
        same-day breakdown is shown instead.
        """
        if self._factor_canvas is None or self._db_fname is None:
            return
        device = self._current_scope()
        db_fname = self._db_fname

        # Prefer the hand-picked pairs — this is the graph the operator curates.
        try:
            pairs_df = io.load_factor_pairs(
                db_fname, device=device if device else None
            )
        except Exception:
            pairs_df = None
        if pairs_df is not None and not pairs_df.empty:
            self._draw_factor_plot(pairs_df, source="manual pairs")
            return

        ana_config = None
        if self._pc is not None:
            try:
                ana_config = self._pc.instrument.config["analysis"]
            except Exception:
                ana_config = None
        # A specific microscope and its analysis config are needed to rebuild
        # the models the auto factor is sampled from.
        if not device or ana_config is None:
            self._draw_factor_plot(None)
            return

        def _do():
            return io.compute_factor_breakdown(db_fname, device, ana_config)

        def _on_result(df):
            self._draw_factor_plot(df, source="auto (same-day pairing)")
            self._factor_worker = None

        def _on_error(msg):
            logger.debug("transmission breakdown failed: %s", msg)
            self._factor_worker = None

        worker = GenericWorker(_do)
        worker.result.connect(_on_result)
        worker.error.connect(_on_error)
        self._factor_worker = worker
        worker.start()

    def _draw_factor_plot(self, df, source=""):
        """Draw factor vs date, colored by wavelength, a point per power."""
        if self._factor_canvas is None:
            return
        ax = self._factor_ax
        ax.clear()
        if df is None or not hasattr(df, "empty") or df.empty:
            ax.text(
                0.5,
                0.5,
                "No transmission pairs to plot\n"
                "(use 'Pair runs…' to select runs)",
                ha="center",
                va="center",
                fontsize=8,
                transform=ax.transAxes,
            )
            ax.set_axis_off()
            self._factor_canvas.draw_idle()
            return
        ax.set_axis_on()
        from datetime import datetime as _dt

        def _parse(d):
            try:
                return _dt.strptime(str(d)[:10], "%Y-%m-%d")
            except Exception:
                return None

        wavelengths = sorted(df["wavelength"].unique())
        for wl in wavelengths:
            sub = df[df["wavelength"] == wl]
            color = wavelength_to_rgb(wl)
            # Individual factors (one per date / power) as faint points.
            xs = [_parse(d) for d in sub["date"]]
            if any(x is None for x in xs):
                xs = list(range(len(sub)))
            ax.scatter(xs, sub["factor"], s=22, color=color, alpha=0.35)
            # Temporal evolution: median factor per date, connected over time.
            med = sub.groupby("date")["factor"].median()
            mxs = [_parse(d) for d in med.index]
            if all(x is not None for x in mxs) and len(med):
                order = sorted(range(len(mxs)), key=lambda k: mxs[k])
                ax.plot(
                    [mxs[k] for k in order],
                    [med.values[k] for k in order],
                    color=color,
                    marker="o",
                    linewidth=1.6,
                    label="{:g} nm (median)".format(wl),
                )
            else:
                # Undated fallback: still label the wavelength via the points.
                ax.scatter([], [], color=color, label="{:g} nm".format(wl))
        ax.set_ylabel("T_obj = P_sample / P_bfp", fontsize=8)
        ax.set_xlabel("date", fontsize=8)
        title = "objective transmission over time (median per wavelength)"
        if source:
            title += "  —  {}".format(source)
        ax.set_title(title, fontsize=9)
        ax.tick_params(labelsize=7)
        ax.grid(True, alpha=0.3)
        ax.legend(fontsize=7)
        for label in ax.get_xticklabels():
            label.set(rotation=30, horizontalalignment="right")
        self._factor_canvas.draw_idle()

    def _on_compute_transmission(self):
        if self._pc is None or self._db_fname is None:
            return

        try:
            device = self._pc.instrument.config["index"]["name"]
            # All configured wavelengths: the factor is computed from the stored
            # sample/BFP calibrations in the DB, so it works for a laser whose
            # hardware did not load this session too.
            lasers = sorted(self._pc.instrument._all_laser_keys())
            ana_config = self._pc.instrument.config["analysis"]
        except Exception as exc:
            QMessageBox.critical(
                self, "Error", f"Could not read microscope config: {exc}"
            )
            return

        self._btn_compute_transmission.setEnabled(False)
        self._emit_status("Computing objective transmission…")

        def _do():
            for laser in lasers:
                io.compute_and_save_factor(
                    self._db_fname, device, laser, ana_config
                )

        def _on_done():
            self._btn_compute_transmission.setEnabled(True)
            self._active_worker = None
            self._emit_status("Objective transmission computed.", 4000)
            self._on_refresh()
            self._apply_factors_to_instrument()

        def _on_error(msg):
            self._btn_compute_transmission.setEnabled(True)
            self._active_worker = None
            self._emit_status("", 0)
            QMessageBox.critical(self, "Error", msg)

        worker = GenericWorker(_do)
        worker.finished.connect(_on_done)
        worker.error.connect(_on_error)
        self._active_worker = worker
        worker.start()

    def _on_set_factor_manually(self):
        """Set the objective transmission factor for a wavelength by hand.

        The escape hatch when auto-computation yields an implausible value
        (e.g. a dark/degenerate run makes P_sample / P_bfp explode). Writes to
        the same projection store the power-setting path reads and reloads the
        live control, so the manual value takes effect immediately.
        """
        if self._pc is None or self._db_fname is None:
            return
        try:
            device = self._pc.instrument.config["index"]["name"]
            # Every configured wavelength, not only the ones whose hardware
            # loaded this session — a laser with a down COM port still has a
            # stored calibration whose transmission factor you may need to set.
            lasers = sorted(self._pc.instrument._all_laser_keys())
        except Exception as exc:
            QMessageBox.critical(
                self, "Error", f"Could not read microscope config: {exc}"
            )
            return
        if not lasers:
            QMessageBox.information(
                self, "No lasers", "No lasers are configured for this scope."
            )
            return

        items = ["{} nm".format(w) for w in lasers]
        item, ok = QInputDialog.getItem(
            self,
            "Set transmission factor",
            "Wavelength:",
            items,
            0,
            False,
        )
        if not ok:
            return
        laser = lasers[items.index(item)]
        value, ok = QInputDialog.getDouble(
            self,
            "Set transmission factor",
            "Objective transmission (P_sample / P_bfp) for {} nm:".format(
                laser
            ),
            0.8,
            0.0001,
            float(io.MAX_PHYSICAL_TRANSMISSION),
            4,
        )
        if not ok:
            return

        from datetime import datetime as _dt

        today = _dt.now().strftime("%Y-%m-%d")
        try:
            io.save_transmission_factor(
                self._db_fname, device, int(laser), today, value, 0.0, 0
            )
        except Exception as exc:
            QMessageBox.critical(
                self, "Error", f"Could not save factor: {exc}"
            )
            return
        self._emit_status(
            "Set {} nm transmission factor to {:.4f}.".format(laser, value),
            5000,
        )
        self._on_refresh()
        self._apply_factors_to_instrument()


class DoctorTab(_MonetTab):
    """Read-only diagnostics: where monet reads its configuration and whether
    the calibration server is reachable + authenticated.

    Pure inspection — it never connects a microscope or actuates hardware, so it
    works on an unconfigured first-run machine too (the point: debugging a fresh
    install). The server probe runs in a background thread so the UI stays
    responsive while the network call is outstanding.
    """

    status = pyqtSignal(str, int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._worker = None
        self._server_status = None
        self._server_url = None
        self._probed = False
        self._pc = None
        self._build_ui()
        self._render()

    def set_pc(self, pc):
        """Track the connected control so the transmission-factor diagnostics
        reflect the live instrument. Pure inspection — never actuates.

        ``MonetWidget.set_pc`` fans this out to every tab without per-tab
        isolation, so a render failure here must not abort binding the rest.
        """
        self._pc = pc
        try:
            self._render()
        except Exception:
            logger.debug("Doctor render failed on set_pc", exc_info=True)

    def showEvent(self, event):
        # Probe the server lazily — the first time the tab is actually shown,
        # not eagerly on construction. A standalone GUI launch where the user
        # never opens the Doctor tab then pays no unsolicited network probe (and
        # no timeout on an offline/slow-LAN rig).
        super().showEvent(event)
        if not self._probed:
            self._probed = True
            QTimer.singleShot(0, self._recheck)

    def _build_ui(self):
        layout = QVBoxLayout(self)
        intro = QLabel(
            "Diagnostics for support: where monet reads its configuration, "
            "and whether the calibration server is reachable."
        )
        intro.setWordWrap(True)
        layout.addWidget(intro)

        self._view = QTextEdit()
        self._view.setReadOnly(True)
        self._view.setFont(QFont("Monospace"))
        self._view.setLineWrapMode(QTextEdit.LineWrapMode.NoWrap)
        layout.addWidget(self._view)

        row = QHBoxLayout()
        self._btn_recheck = QPushButton("Re-check server")
        self._btn_recheck.clicked.connect(self._recheck)
        row.addWidget(self._btn_recheck)
        btn_copy = QPushButton("Copy report")
        btn_copy.clicked.connect(self._copy)
        row.addWidget(btn_copy)
        row.addStretch()
        layout.addLayout(row)

    # ---- server probe (threaded) ---------------------------------------
    def _recheck(self):
        if self._worker is not None:
            return
        # Don't post to the shared status bar: this probe runs automatically on
        # startup, and its result would overwrite the "Connecting to <rig>…"
        # message a simultaneous connect is showing. The Doctor tab reports its
        # own result into its text view (and the button shows progress).
        self._btn_recheck.setEnabled(False)
        self._btn_recheck.setText("Checking…")
        from monet import setup_core as sc

        worker = GenericWorker(lambda: sc.detect_state(probe_server=True))
        worker.result.connect(self._on_state)
        worker.error.connect(self._on_probe_error)
        worker.finished.connect(self._probe_done)
        self._worker = worker
        worker.start()

    def _on_state(self, state):
        self._server_url = getattr(state, "server_url", None)
        self._server_status = getattr(state, "server_status", None)
        self._render()

    def _on_probe_error(self, msg):
        self._server_status = {"error": msg}
        self._render()

    def _probe_done(self):
        self._worker = None
        self._btn_recheck.setEnabled(True)
        self._btn_recheck.setText("Re-check server")

    # ---- report assembly ------------------------------------------------
    def _copy(self):
        from PyQt6.QtWidgets import QApplication

        QApplication.clipboard().setText(self._view.toPlainText())
        self.status.emit("Report copied to clipboard", 3000)

    @staticmethod
    def _log_path():
        # Single source of truth, shared with the logging setup, so the
        # reported path can't drift from where monet actually writes.
        import monet

        return monet.log_file_path()

    def report_text(self):
        """The full diagnostics report as plain text (also used by tests)."""
        import os
        import sys

        import monet
        from monet import setup_core as sc

        def row(label, value):
            return "  {:<22} {}".format(label, value)

        def flag(value):
            if value is None:
                return "unknown"
            return "yes" if value else "no"

        env_path = sc.default_env_path()
        lines = ["monet diagnostics", "=" * 48, ""]

        lines.append("[ Version & runtime ]")
        lines.append(row("monet version", monet.__version__))
        lines.append(
            row("frozen build", flag(bool(getattr(sys, "frozen", False))))
        )
        lines.append(row("python", sys.version.split()[0]))
        lines.append("")

        lines.append("[ Configuration files ]")
        lines.append(
            row("default microscope", monet.DEFAULT_MICROSCOPE or "(none set)")
        )
        lines.append(
            row(
                ".env file",
                env_path
                + ("" if os.path.isfile(env_path) else "   (not present)"),
            )
        )
        lines.append(
            row(
                "configs loaded",
                monet.CONFIGS_PATH or "(built-in defaults — no file loaded)",
            )
        )
        lines.append(
            row(
                "protocols loaded",
                monet.PROTOCOLS_PATH or "(built-in defaults — no file loaded)",
            )
        )
        lines.append(
            row(
                "config path list",
                os.environ.get("MONET_CONFIG_PATHS", "(unset)"),
            )
        )
        lines.append(
            row(
                "protocol path list",
                os.environ.get("MONET_PROTOCOL_PATHS", "(unset)"),
            )
        )
        lines.append(row("user data dir", sc.user_config_dir()))
        lines.append(row("log file", self._log_path()))
        lines.append(
            row("microscopes", ", ".join(sorted(monet.CONFIGS)) or "(none)")
        )
        lines.append("")

        lines.extend(self._transmission_lines(row))

        lines.append("[ Calibration server ]")
        if not self._server_url:
            lines.append(
                "  No server configured — microscopes use local database "
                "files."
            )
            return "\n".join(lines)
        lines.append(row("database url", self._server_url))
        st = self._server_status
        if st is None:
            lines.append("  (checking… click 'Re-check server')")
        elif st.get("error"):
            lines.append(row("reachable", "no"))
            lines.append(row("error", st["error"]))
        else:
            lines.append(row("reachable", flag(st.get("reachable"))))
            lines.append(row("auth enabled", flag(st.get("auth_enabled"))))
            lines.append(row("token present", flag(st.get("token_present"))))
            lines.append(row("authenticated", flag(st.get("authenticated"))))
            scope = st.get("scope")
            label = st.get("label")
            if scope or label:
                lines.append(
                    row("scope / label", "{} / {}".format(scope, label))
                )
            lines.append(row("verdict", "OK" if st.get("ok") else "NOT OK"))
            if st.get("detail"):
                lines.append(row("detail", st["detail"]))
        return "\n".join(lines)

    def _transmission_lines(self, row):
        """Diagnostics for the objective transmission factor.

        Shows, per laser, the stored calibration's power-meter position and the
        transmission factor actually *in effect* in the live control
        (``_factors`` — what the sample-plane power-setting uses, after the
        projection store and the local-pair fallback). A laser whose
        calibration is in the BFP but has no factor is the "set 40 mW sample,
        get ~32" gap: it is served with no sample-plane correction.

        Reads only in-memory control state — no network or disk — so it is safe
        to render on every connect and on the GUI thread (unlike the server
        probe, the factors are already loaded into the control).
        """
        lines = ["[ Transmission factors ]"]
        pc = self._pc
        instrument = getattr(pc, "instrument", None) if pc else None
        if instrument is None:
            lines.append("  No microscope connected.")
            lines.append("")
            return lines

        factors = getattr(instrument, "_factors", {}) or {}
        pm_types = getattr(instrument, "_powermeter_type", {}) or {}
        # Show every *configured* laser, not just the ones whose hardware
        # loaded this session — a laser that failed to open its COM port (so it
        # is absent from ``instrument.lasers``) still has a calibration and a
        # transmission factor worth inspecting for support.
        lasers = set(factors) | set(pm_types)
        try:
            lasers |= set(instrument._all_laser_keys())
        except Exception:
            lasers |= set(getattr(instrument, "lasers", {}).keys())
        loaded = set(getattr(instrument, "lasers", {}).keys())
        for laser in sorted(lasers, key=lambda x: (not isinstance(x, int), x)):
            pm = pm_types.get(laser, "(default: sample)")
            if laser in factors:
                factor = "{:.4f}".format(factors[laser])
            else:
                factor = "none (→ 1.0, no sample-plane correction)"
            note = "" if laser in loaded else "  [laser not loaded]"
            lines.append(
                row(
                    "{} nm".format(laser),
                    "cal={}  factor={}{}".format(pm, factor, note),
                )
            )
        lines.append("")
        return lines

    def _render(self):
        self._view.setPlainText(self.report_text())


# ---------------------------------------------------------------------------
# Main window
# ---------------------------------------------------------------------------


class MonetWidget(QWidget):
    """The Monet GUI as a single embeddable ``QWidget``.

    Drop this into any host Qt application — a tab in a host ``QTabWidget``,
    the central widget of a host ``QMainWindow``, anywhere a ``QWidget``
    fits. The host can drive connection programmatically (``set_pc`` or
    ``connect_microscope``) and hide the built-in toolbar.

    Signals
    -------
    status_changed (str, int)
        Bubbled-up status from any tab. ``timeout_ms == 0`` means persistent.
    connected (object)
        Emitted with the calibration-protocol object after a successful
        connection (either via the built-in toolbar or via ``set_pc``).
    connect_error (str)
        Emitted when the built-in ``connect_microscope`` flow fails.
    calibration_started / calibration_finished
        Forwarded from the embedded ``CalibrateTab``.

    Parameters
    ----------
    parent : QWidget, optional
        Standard Qt parent.
    show_toolbar : bool
        If True (default), include the microscope picker + Connect button at
        the top. Pass False to hide them and drive connection from the host.
    tabs : tuple[str, ...]
        Which tabs to include, in display order. Keys: ``'set_power'``,
        ``'calibrate'``, ``'database'``, ``'adjust'``.
    initial_microscope : str, optional
        If given (and ``show_toolbar=True``), select that microscope and
        auto-connect once the widget is shown.
    """

    status_changed = pyqtSignal(str, int)
    connected = pyqtSignal(object)
    connect_error = pyqtSignal(str)
    calibration_started = pyqtSignal()
    calibration_finished = pyqtSignal()

    # Tab key -> (display label, class)
    _TAB_CATALOG = {
        "set_power": ("Set Power", SetPowerTab),
        "calibrate": ("Calibrate", CalibrateTab),
        "database": ("Database", DatabaseTab),
        "adjust": ("Adjust", AdjustTab),
        "doctor": ("Doctor", DoctorTab),
    }

    def __init__(
        self,
        parent=None,
        *,
        show_toolbar=True,
        tabs=("set_power", "calibrate", "database"),
        initial_microscope=None,
    ):
        super().__init__(parent)
        self._pc = None
        self._connect_worker = None
        self._tab_keys = tuple(tabs)
        self._tab_widgets = {}
        self._scope_combo = None
        self._btn_connect = None
        self._expert_cb = None
        self._build_ui(show_toolbar)
        if initial_microscope and self._scope_combo is not None:
            idx = self._scope_combo.findText(initial_microscope)
            if idx >= 0:
                self._scope_combo.setCurrentIndex(idx)
                # Auto-connect after the event loop starts and widget is shown
                QTimer.singleShot(100, self._on_connect)

    def _build_ui(self, show_toolbar):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)

        if show_toolbar:
            tb_row = QHBoxLayout()
            tb_row.addWidget(QLabel("Microscope: "))
            self._scope_combo = QComboBox()
            for name in sorted(CONFIGS.keys()):
                self._scope_combo.addItem(name)
            tb_row.addWidget(self._scope_combo)
            self._btn_connect = QPushButton("Connect")
            self._btn_connect.clicked.connect(self._on_connect)
            tb_row.addWidget(self._btn_connect)
            tb_row.addStretch()
            self._expert_cb = QCheckBox("Expert view")
            self._expert_cb.setToolTip(
                "Show advanced controls (backlash check, direct hardware "
                "state / attenuator / laser power)."
            )
            self._expert_cb.toggled.connect(self.set_expert_view)
            tb_row.addWidget(self._expert_cb)
            layout.addLayout(tb_row)

        self._tabs = QTabWidget()
        layout.addWidget(self._tabs)

        # Build tabs in requested order; each tab's status signal is
        # re-emitted as the widget's status_changed.
        for key in self._tab_keys:
            if key not in self._TAB_CATALOG:
                raise ValueError(
                    "Unknown tab key {!r}; choose from {}".format(
                        key, list(self._TAB_CATALOG)
                    )
                )
            label, cls = self._TAB_CATALOG[key]
            w = cls()
            w.status.connect(self.status_changed)
            self._tab_widgets[key] = w
            self._tabs.addTab(w, label)

        # Forward calibration lifecycle if CalibrateTab is included.
        cal = self._tab_widgets.get("calibrate")
        if cal is not None:
            cal.calibration_started.connect(self._on_calibration_started)
            cal.calibration_finished.connect(self._on_calibration_finished)

        # When the Database tab changes the objective transmission factors,
        # refresh the Set Power tab so its range/conversion reflect the new
        # factor (the live control was already reloaded in place).
        db = self._tab_widgets.get("database")
        if db is not None:
            db.factors_changed.connect(self._on_factors_changed)

        # Matplotlib backend safety: must happen before any Qt-backed figure
        # is created. Non-fatal if matplotlib isn't installed.
        try:
            import matplotlib.pyplot as _plt

            _plt.switch_backend("agg")
        except Exception:
            pass

    # ---- public API ----------------------------------------------------

    def tab(self, key):
        """Return the embedded tab widget for ``key``, or ``None``."""
        return self._tab_widgets.get(key)

    @property
    def current_microscope(self):
        """Name of the microscope currently selected in the toolbar, or
        ``None`` if the toolbar is hidden / nothing selected."""
        if self._scope_combo is None:
            return None
        return self._scope_combo.currentText() or None

    @property
    def pc(self):
        """The currently-bound calibration-protocol object, or ``None``."""
        return self._pc

    def set_microscope(self, name):
        """Select ``name`` in the toolbar combo (needs ``show_toolbar``)."""
        if self._scope_combo is None:
            raise RuntimeError(
                "Toolbar is hidden; construct with show_toolbar=True or "
                "use set_pc() to inject a protocol object directly."
            )
        idx = self._scope_combo.findText(name)
        if idx >= 0:
            self._scope_combo.setCurrentIndex(idx)

    def connect_microscope(self, name=None):
        """Start a ``ConnectWorker`` for ``name`` (or the currently selected
        microscope). Emits ``connect_error`` on failure."""
        # Ignore a re-entrant request while a connect is already running:
        # rebinding self._connect_worker would drop the only reference to the
        # still-running QThread (now longer-lived, since it also probes the
        # power meter), and Qt aborts if a running QThread is garbage-collected.
        # The toolbar disables its button during connect, but this guards the
        # programmatic entry point (hosts / tests) too.
        if (
            self._connect_worker is not None
            and self._connect_worker.isRunning()
        ):
            logger.debug(
                "connect already in progress; ignoring re-entrant call"
            )
            return
        if name is not None and self._scope_combo is not None:
            self.set_microscope(name)
        if name is None:
            name = self.current_microscope
        if not name:
            self.connect_error.emit("No microscope selected.")
            return

        import copy

        try:
            config = copy.deepcopy(CONFIGS[name])
            protocol = copy.deepcopy(PROTOCOLS.get(name))
        except KeyError as exc:
            self.connect_error.emit(str(exc))
            return

        if self._btn_connect is not None:
            self._btn_connect.setEnabled(False)
        if self._scope_combo is not None:
            self._scope_combo.setEnabled(False)
        self.status_changed.emit("Connecting to {}…".format(name), 0)

        self._connect_worker = ConnectWorker(
            name, config, protocol, old_pc=self._pc
        )
        self._connect_worker.connected.connect(self._on_connected)
        self._connect_worker.powermeter_resolved.connect(
            self._on_powermeter_resolved
        )
        self._connect_worker.error.connect(self._on_connect_error)
        self._connect_worker.finished.connect(self._on_connect_finished)
        self._connect_worker.start()

    def set_expert_view(self, expert):
        """Toggle advanced controls across tabs (see SetPowerTab)."""
        expert = bool(expert)
        if self._expert_cb is not None and self._expert_cb.isChecked() != (
            expert
        ):
            self._expert_cb.setChecked(expert)
        for w in self._tab_widgets.values():
            if hasattr(w, "set_expert_view"):
                w.set_expert_view(expert)

    def set_pc(self, pc):
        """Bind an externally-built calibration-protocol object.

        Use this when the host application manages the hardware connection
        itself and just wants Monet's UI bound to an existing object
        exposing ``.instrument`` (an ``IlluminationLaserControl``),
        ``.powermeter``, and ``.protocol``. Skips the in-widget
        ``ConnectWorker``.

        The ``pc`` must be *fully built* — in particular its power meter must
        already be opened (``powermeter_available`` is ``True``/``False``, not
        ``None``). Unlike the toolbar path, ``set_pc`` does no background probe,
        so a pc built with ``load_powermeter=False`` would leave the Calibrate
        tab greyed with nothing to ever re-enable it. Call
        ``pc.load_powermeter()`` before binding.
        """
        self._pc = pc
        # Tag the pc with its CONFIGS key (if known) so the Calibrate tab can
        # persist model changes; ConnectWorker sets this on the toolbar path,
        # but a host-built pc bound via set_pc would otherwise lack it.
        if pc is not None and getattr(pc, "_microscope_name", None) is None:
            try:
                pc._microscope_name = self.current_microscope
            except Exception:
                pass
        for w in self._tab_widgets.values():
            w.set_pc(pc)
        powermeter_ok = getattr(pc, "powermeter_available", True)
        self._apply_powermeter_state(powermeter_ok)
        self.connected.emit(pc)

    def shutdown(self):
        """Cancel any running calibration and disable all lasers. Call this
        from the host's close handler when the widget is being torn down."""
        cal = self._tab_widgets.get("calibrate")
        if cal is not None:
            try:
                cal.cancel_worker_and_wait()
            except Exception:
                pass
        if self._pc is not None:
            # disconnect() disables every laser and releases all hardware
            # (serial ports, SDK sessions); fall back to just disabling the
            # lasers if a custom pc object has no disconnect().
            try:
                self._pc.disconnect()
            except AttributeError:
                try:
                    for laser in self._pc.instrument.lasers:
                        self._pc.instrument.lasers[laser].enabled = False
                except Exception:
                    pass
            except Exception:
                pass

    # ---- internal handlers --------------------------------------------

    def _on_connect(self):
        name = self.current_microscope
        if not name:
            QMessageBox.warning(
                self, "No microscope", "Select a microscope first."
            )
            return
        self.connect_microscope(name)

    def _on_connected(self, pc):
        self._pc = pc
        name = self.current_microscope or ""
        self.status_changed.emit("Loading data for {}…".format(name), 0)
        for key, w in self._tab_widgets.items():
            # Isolate each tab: a failure binding one tab (e.g. a driver quirk
            # on a rig with no power meter) must not abort the whole connect.
            try:
                w.set_pc(pc)
            except Exception:
                logger.exception("Tab %r failed to bind the connection", key)
        # powermeter_available is None here on the toolbar path: the meter is
        # probed in the background (ConnectWorker) and resolved in
        # _on_powermeter_resolved. A host-built pc bound via set_pc already has
        # a concrete True/False.
        available = getattr(pc, "powermeter_available", True)
        self._apply_powermeter_state(available)
        if available is None:
            status = "Connected to {} — checking power meter…".format(name)
        else:
            status = "Connected to {}.".format(name)
            if not available:
                status += "  [PowerMeter unavailable]"
        self.status_changed.emit(status, 0)
        self.connected.emit(pc)

    def _on_powermeter_resolved(self, pc, available, msg):
        """Background power-meter probe finished — enable/grey the dependent
        controls and, if it's unavailable, say so (once)."""
        if pc is not self._pc:
            return  # a newer connection superseded this probe
        self._apply_powermeter_state(available)
        name = self.current_microscope or ""
        status = "Connected to {}.".format(name)
        if not available:
            status += "  [PowerMeter unavailable]"
        self.status_changed.emit(status, 0)
        if not available and msg:
            QMessageBox.warning(self, "PowerMeter unavailable", msg)

    def _apply_powermeter_state(self, available):
        """Grey out calibrate tab and feedback controls when no powermeter.

        ``available`` is tri-state and passed through to the tabs unchanged:
        ``True`` (meter ready), ``False`` (probed, absent) or ``None`` (not yet
        probed — the deferred window). Both ``None`` and ``False`` disable the
        controls, but only ``False`` is a *confirmed* failure the tabs should
        announce; ``None`` must stay quiet so a normal connect doesn't flash a
        spurious "not available" warning before the probe resolves."""
        cal = self._tab_widgets.get("calibrate")
        if cal is not None:
            self._tabs.setTabEnabled(self._tabs.indexOf(cal), bool(available))
            cal.set_powermeter_available(available)
        sp = self._tab_widgets.get("set_power")
        if sp is not None:
            sp.set_powermeter_available(available)

    def _on_connect_error(self, msg):
        self.connect_error.emit(msg)
        QMessageBox.critical(self, "Connection error", msg)
        self.status_changed.emit("Connection failed: {}".format(msg), 8000)

    def _on_connect_finished(self):
        if self._btn_connect is not None:
            self._btn_connect.setEnabled(True)
        if self._scope_combo is not None:
            self._scope_combo.setEnabled(True)

    def _on_calibration_started(self):
        sp = self._tab_widgets.get("set_power")
        if sp is not None:
            self._tabs.setTabEnabled(self._tabs.indexOf(sp), False)
        self.calibration_started.emit()

    def _on_calibration_finished(self):
        sp = self._tab_widgets.get("set_power")
        if sp is not None:
            self._tabs.setTabEnabled(self._tabs.indexOf(sp), True)
            # The run reloaded the shared instrument's calibration; refresh the
            # Set Power tab so its range display reflects the new calibration
            # instead of staying stuck on "not calibrated".
            if hasattr(sp, "refresh_calibration_state"):
                sp.refresh_calibration_state()
            # A run leaves every laser switched off; re-sync the on/off button
            # so it doesn't keep showing the selected laser as on.
            if hasattr(sp, "refresh_laser_toggle"):
                sp.refresh_laser_toggle()
        self.calibration_finished.emit()

    def _on_factors_changed(self):
        """Refresh the Set Power tab after the transmission factors changed.

        The Database tab already reloaded the shared control's factor cache in
        place; here we only re-sync the dependent UI (accessible-range label),
        which is computed from the (now projected) calibration ranges.
        """
        sp = self._tab_widgets.get("set_power")
        if sp is not None and hasattr(sp, "refresh_calibration_state"):
            sp.refresh_calibration_state()
        doc = self._tab_widgets.get("doctor")
        if doc is not None and hasattr(doc, "_render"):
            doc._render()

    def closeEvent(self, event):
        # Only fires when this widget is the top-level window; when embedded,
        # the host's close handler is responsible for calling ``shutdown()``.
        self.shutdown()
        super().closeEvent(event)


class MonetMainWindow(QMainWindow):
    """Standalone top-level Monet window — a thin wrapper around
    :class:`MonetWidget`. Used by ``python -m monet gui``. Hosts wanting to
    embed Monet should use :class:`MonetWidget` directly."""

    def __init__(self, initial_microscope=None):
        super().__init__()
        # Turn an unhandled exception in any slot into a logged, visible error
        # instead of a silent PyQt6 process abort (e.g. a hardware-connect
        # handler hitting an unexpected rig error).
        install_excepthook()
        self.setWindowTitle("{} — Laser Power Calibration".format(_TITLE_BASE))
        icon = app_icon()
        if icon is not None:
            self.setWindowIcon(icon)
        self.resize(1200, 850)
        # The standalone app includes the Doctor (diagnostics) tab; embedders
        # keep MonetWidget's slimmer default tab set.
        self._widget = MonetWidget(
            self,
            tabs=("set_power", "calibrate", "database", "doctor"),
            initial_microscope=initial_microscope,
        )
        self.setCentralWidget(self._widget)
        self._widget.status_changed.connect(self.statusBar().showMessage)
        self._widget.connected.connect(self._on_connected_title)
        self.statusBar().showMessage("Not connected")
        self._build_menu()
        # Offer the onboarding wizard on a fresh, unconfigured machine. Deferred
        # to the event loop so the main window is up first; a no-op otherwise.
        QTimer.singleShot(0, self._maybe_run_setup)

    def _build_menu(self):
        setup_menu = self.menuBar().addMenu("&Setup")
        action = QAction("Setup Wizard…", self)
        action.triggered.connect(self._run_setup_wizard)
        setup_menu.addAction(action)
        act_edit = QAction("Edit configuration…", self)
        act_edit.triggered.connect(self._run_edit_config)
        setup_menu.addAction(act_edit)
        act_migrate = QAction("Migrate Excel database → server…", self)
        act_migrate.triggered.connect(self._run_migrate_dialog)
        setup_menu.addAction(act_migrate)
        act_update_srv = QAction("Update monet server (SSH)…", self)
        act_update_srv.triggered.connect(self._run_update_server)
        setup_menu.addAction(act_update_srv)
        act_admin = QAction("Admin console (SSH)…", self)
        act_admin.triggered.connect(self._open_admin_console)
        setup_menu.addAction(act_admin)

        help_menu = self.menuBar().addMenu("&Help")
        act_update = QAction("Check for Updates…", self)
        act_update.triggered.connect(self._check_for_updates)
        help_menu.addAction(act_update)
        act_tokens = QAction("Server tokens (mint / rotate / revoke)…", self)
        act_tokens.triggered.connect(self._show_token_help)
        help_menu.addAction(act_tokens)
        help_menu.addSeparator()
        act_license = QAction("License", self)
        act_license.triggered.connect(self._show_license)
        help_menu.addAction(act_license)
        act_about = QAction("About Monet", self)
        act_about.triggered.connect(self._show_about)
        help_menu.addAction(act_about)

    # ---- Setup menu ----------------------------------------------------
    def _open_admin_console(self):
        """Open the SSH admin console for the deployed (containerized) server.

        The console (monet/admin/qt.py) is a thin SSH client: it drives the
        server-side ``monet-admin`` wrapper on the central host — it touches no
        hardware and needs no local server. paramiko is lazy-imported (only on
        connect), so opening the window here needs only PyQt6 (already loaded).
        """
        try:
            from monet.admin.qt import AdminWindow
        except Exception as exc:  # pragma: no cover - import-time env guard
            QMessageBox.warning(
                self,
                "Admin console",
                "Could not open the admin console: {}\n\n"
                "Install the admin extra:  pip install 'monet[admin]'".format(
                    exc
                ),
            )
            return
        # Keep a reference so the window isn't garbage-collected when it falls
        # out of scope; reuse a single instance across invocations.
        win = getattr(self, "_admin_window", None)
        if win is None:
            win = AdminWindow(self)
            self._admin_window = win
        win.show()
        win.raise_()
        win.activateWindow()

    # ---- Help menu -----------------------------------------------------
    def _check_for_updates(self):
        """Query GitHub for the latest release (threaded) and report back."""
        if getattr(self, "_update_worker", None) is not None:
            return
        self.statusBar().showMessage("Checking for updates…")
        worker = GenericWorker(updates.check_for_update)
        worker.result.connect(self._on_update_result)
        worker.error.connect(
            lambda msg: self._on_update_result({"error": msg})
        )
        worker.finished.connect(self._update_check_done)
        self._update_worker = worker
        worker.start()

    def _update_check_done(self):
        self._update_worker = None

    def _message_with_links(self, title, html, icon=None):
        """Show a rich-text message box whose ``<a href>`` links open in the
        browser.

        QMessageBox renders rich text, but its text labels don't follow
        external links by default — enable it on the labels so a URL in the
        message is actually clickable.
        """
        box = QMessageBox(self)
        box.setIcon(icon or QMessageBox.Icon.Information)
        box.setWindowTitle(title)
        box.setTextFormat(Qt.TextFormat.RichText)
        box.setText(html)
        for label in box.findChildren(QLabel):
            label.setOpenExternalLinks(True)
        box.exec()

    def _on_update_result(self, result):
        self.statusBar().showMessage("Update check complete", 4000)
        url = result.get("url") or updates.RELEASES_URL
        link = '<a href="{0}">{0}</a>'.format(url)
        if result.get("error"):
            self._message_with_links(
                "Check for Updates",
                "Could not check for updates:<br><br>{}<br><br>"
                "See the releases page:<br>{}".format(result["error"], link),
                icon=QMessageBox.Icon.Warning,
            )
            return
        if result.get("update_available"):
            self._message_with_links(
                "Update available",
                "A newer version of Monet is available.<br><br>"
                "Installed: <b>{}</b><br>Latest: <b>{}</b><br><br>"
                "Download the new installer from:<br>{}".format(
                    result["current"], result["latest"], link
                ),
            )
        else:
            QMessageBox.information(
                self,
                "Check for Updates",
                "Monet is up to date (version {}).".format(result["current"]),
            )

    def _show_license(self):
        dlg = QDialog(self)
        dlg.setWindowTitle("Monet — License")
        dlg.resize(640, 480)
        lay = QVBoxLayout(dlg)
        view = QTextEdit()
        view.setReadOnly(True)
        view.setFont(QFont("Monospace"))
        view.setPlainText(_license_text())
        lay.addWidget(view)
        btn = QPushButton("Close")
        btn.clicked.connect(dlg.accept)
        lay.addWidget(btn)
        dlg.exec()

    def _show_token_help(self):
        from monet import setup_core as sc

        try:
            server_url = sc.detect_state(probe_server=False).server_url
        except Exception:
            server_url = None
        dlg = QDialog(self)
        dlg.setWindowTitle("Monet — Server tokens")
        dlg.resize(720, 520)
        lay = QVBoxLayout(dlg)
        view = QTextEdit()
        view.setReadOnly(True)
        view.setFont(QFont("Monospace"))
        view.setLineWrapMode(QTextEdit.LineWrapMode.NoWrap)
        view.setPlainText(sc.server_token_help(server_url))
        lay.addWidget(view)
        btn = QPushButton("Close")
        btn.clicked.connect(dlg.accept)
        lay.addWidget(btn)
        dlg.exec()

    def _show_about(self):
        self._message_with_links(
            "About Monet",
            "<b>Monet</b> — laser-power calibration &amp; control<br>"
            "Version {}<br><br>"
            "© Jungmann Lab, Max Planck Institute of Biochemistry.<br>"
            "Author: Heinrich Grabmayr.<br><br>"
            '<a href="https://github.com/jungmannlab/monet">'
            "github.com/jungmannlab/monet</a>".format(_monet_version),
        )

    def _maybe_run_setup(self):
        try:
            from monet.setup_wizard_qt import maybe_run_setup

            maybe_run_setup(self)
        except Exception:
            logger.debug("setup wizard auto-launch skipped", exc_info=True)

    def _run_setup_wizard(self):
        from monet.setup_wizard_qt import maybe_run_setup

        maybe_run_setup(self, force=True)

    def _run_migrate_dialog(self):
        from monet.setup_wizard_qt import open_migrate_dialog

        open_migrate_dialog(self)

    def _run_update_server(self):
        from monet.setup_wizard_qt import open_update_server

        open_update_server(self)

    def _run_edit_config(self):
        from monet.setup_wizard_qt import open_edit_config

        # Pre-select the microscope the GUI is connected to (falls back to the
        # .env default inside the dialog).
        open_edit_config(self, current=self._widget.current_microscope)

    def set_status(self, msg, timeout_ms=0):
        """Back-compat shim: forward to the status bar."""
        self.statusBar().showMessage(msg, timeout_ms)

    def _on_connected_title(self, pc):
        name = self._widget.current_microscope
        if name:
            self.setWindowTitle("{} — {}".format(_TITLE_BASE, name))

    def closeEvent(self, event):
        self._widget.shutdown()
        event.accept()
