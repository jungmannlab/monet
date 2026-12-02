"""
monet/tests/test_attenuation.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Test the attenuation module of monet.

:authors: Heinrich Grabmayr, 2022
:copyright: Copyright (c) 2022 Jungmann Lab, MPI of Biochemistry
"""

import unittest
from unittest import mock

import monet.attenuation as mat


class TestAttenuation(unittest.TestCase):

    def setUp(self):
        pass

    def tearDown(self):
        pass

    def test_basics_01_TestAttenuator(self):
        config = {
            "test": "config",
        }
        att = mat.TestAttenuator(config)

        att._connect()
        att._wait()
        att.home()
        att._log_pos()
        att._move_absolute(5)
        att._move_relative(5)
        att.set(5)


class TestKinesisWrap(unittest.TestCase):
    """KinesisAttenuator wraps angles into the mount's [0, 360) range.

    The Thorlabs rotation stage rejects negative absolute moves (its
    configured position range starts at 0), but it is a continuous 360 deg
    rotator, so a control value just below the range maps to the
    mechanically identical angle in [0, 360).
    """

    def _att(self):
        # Build without connecting to real hardware: skip __init__/_connect
        # and inject a device that records the commanded position.
        att = mat.KinesisAttenuator.__new__(mat.KinesisAttenuator)
        att.wait_after_move = 0.0
        att.device = mock.Mock()
        att.device.get_device_unit_from_real_value.side_effect = (
            lambda pos, unit: pos  # pass the (already wrapped) angle through
        )
        att._wait = mock.Mock()  # don't block on hardware messages
        return att

    def test_negative_angle_wraps_into_range(self):
        att = self._att()
        with mock.patch.object(mat.time, "sleep"):
            att.set(-4.0)
        commanded = att.device.get_device_unit_from_real_value.call_args[0][0]
        self.assertAlmostEqual(commanded, 356.0)
        att.device.move_to_position.assert_called_once_with(356.0)

    def test_over_360_wraps_into_range(self):
        att = self._att()
        with mock.patch.object(mat.time, "sleep"):
            att._move_absolute(370.0)
        commanded = att.device.get_device_unit_from_real_value.call_args[0][0]
        self.assertAlmostEqual(commanded, 10.0)

    def test_in_range_angle_unchanged(self):
        att = self._att()
        with mock.patch.object(mat.time, "sleep"):
            att._move_absolute(123.5)
        commanded = att.device.get_device_unit_from_real_value.call_args[0][0]
        self.assertAlmostEqual(commanded, 123.5)


class TestFW102CDriver(unittest.TestCase):
    """The Thorlabs FW102C filter-wheel driver (secondary attenuator)."""

    def test_last_number_parses_trailing_int(self):
        # The wheel echoes the (digit-free) query, then the value + prompt.
        self.assertEqual(mat.FW102C_lowlevel._last_number("pos?\r3\r>"), 3)
        self.assertEqual(
            mat.FW102C_lowlevel._last_number("pcount?\r12\r>"), 12
        )
        with self.assertRaises(ValueError):
            mat.FW102C_lowlevel._last_number("> ")

    def test_wrapper_delegates_to_lowlevel(self):
        # Build without opening a serial port; inject a mock low-level link.
        att = mat.FW102CFilterWheel.__new__(mat.FW102CFilterWheel)
        att.config = {}
        att.wait_after_move = 0.0
        att.lowlvl = mock.Mock()
        att.lowlvl.get_position.return_value = 4
        att.lowlvl.get_poscount.return_value = 6
        att.set(3)
        att.lowlvl.set_position.assert_called_once_with(3)
        self.assertEqual(att.curr_pos(), 4)
        self.assertEqual(att.position_count(), 6)
        att.home()  # no-op, must not raise

    def test_connect_passes_only_serial_kwargs(self):
        # _connect must forward only the serial-connection keys, not the
        # control-level keys (mode/default_position/...) that share the dict.
        att = mat.FW102CFilterWheel.__new__(mat.FW102CFilterWheel)
        att.config = {
            "port": "COM9",
            "baudrate": 115200,
            "mode": "switchable",
            "default_position": 1,
        }
        with mock.patch.object(mat, "FW102C_lowlevel") as low:
            att._connect()
        low.assert_called_once_with(port="COM9", baudrate=115200)


class TestFW102CSim(unittest.TestCase):
    """The simulated FW102C used by the test suite."""

    def test_default_position_and_moves(self):
        fw = mat.TestFW102CFilterWheel({"default_position": 2})
        self.assertEqual(fw.curr_pos(), 2)
        fw.set(5)
        self.assertEqual(fw.curr_pos(), 5)
        self.assertEqual(fw.position_count(), 6)
        fw.home()  # no-op

    def test_default_position_defaults_to_one(self):
        fw = mat.TestFW102CFilterWheel({})
        self.assertEqual(fw.curr_pos(), 1)
