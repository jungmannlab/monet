"""
monet/tests/test_hardware_reference.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Drift guard for docs/examples/hardware_reference.yaml: it must stay an
accurate, complete catalogue of every hardware driver monet ships. Each
listed classpath must resolve, and every concrete driver class must be
listed. Adding a driver without cataloguing it here fails this test.

:authors: Heinrich Grabmayr, 2026
:copyright: Copyright (c) 2026 Jungmann Lab, MPI of Biochemistry
"""

import importlib
import os
import re
import unittest

import yaml

_REPO_ROOT = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "..", "..")
)
_REFERENCE = os.path.join(
    _REPO_ROOT, "docs", "examples", "hardware_reference.yaml"
)

# Concrete driver classes intentionally NOT catalogued:
#   Toptica_Old            — legacy, superseded by Toptica
#   TestFW102CFilterWheel  — test-only sim variant of FW102CFilterWheel
_EXCLUDED = {"Toptica_Old", "TestFW102CFilterWheel"}
_DRIVER_MODULES = (
    "laser",
    "attenuation",
    "powermeter",
    "beampath",
    "analysis",
)


def _listed_classpaths():
    with open(_REFERENCE) as f:
        doc = yaml.safe_load(f)
    return [
        spec["classpath"]
        for entries in doc.values()
        for spec in entries.values()
    ]


def _concrete_driver_classes(module_short):
    """Driver classes defined in ``monet.<module_short>``.

    Excludes abstract bases, ``*_lowlevel`` serial helpers and the ``BeamPath``
    container — none of which are selectable drivers.
    """
    with open(os.path.join(_REPO_ROOT, "monet", module_short + ".py")) as f:
        src = f.read()
    classes = set(re.findall(r"^class ([A-Za-z0-9_]+)", src, re.M))
    return {
        c
        for c in classes
        if not c.startswith("Abstract")
        and not c.endswith("_lowlevel")
        and c != "BeamPath"
    }


class TestHardwareReference(unittest.TestCase):

    def test_every_listed_classpath_resolves(self):
        for cp in _listed_classpaths():
            mod, cls = cp.rsplit(".", 1)
            m = importlib.import_module(mod)
            self.assertTrue(
                hasattr(m, cls),
                "hardware_reference.yaml lists {!r}, which does not "
                "exist".format(cp),
            )

    def test_every_driver_class_is_catalogued(self):
        listed = {cp.rsplit(".", 1)[1] for cp in _listed_classpaths()}
        for module_short in _DRIVER_MODULES:
            concrete = _concrete_driver_classes(module_short)
            missing = concrete - listed - _EXCLUDED
            self.assertEqual(
                missing,
                set(),
                "monet.{} defines driver class(es) {} not catalogued in "
                "docs/examples/hardware_reference.yaml — add them there (or, "
                "if intentionally omitted, to _EXCLUDED in this test).".format(
                    module_short, sorted(missing)
                ),
            )
