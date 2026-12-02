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
