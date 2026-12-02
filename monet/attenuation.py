#!/usr/bin/env python
"""
monet/attenuation.py
~~~~~~~~~~~~~~~~~~~~

Device communication for power attenuation.
Specifically, this module provides functionality to rotate the half-wave
plate in front of the polarizing beam splitter.

:authors: Heinrich Grabmayr, 2022
:copyright: Copyright (c) 2022 Jungmann Lab, MPI of Biochemistry
"""

import abc
import logging
import os
import re
import time

import pandas as pd
import serial
from icecream import ic

# `msl.equipment` and `nidaqmx` are imported lazily inside the device-
# specific _connect() methods (KinesisAttenuator, NIdaqmxAOAttenuator) so
# the rest of the package is usable on machines without those SDKs.


logger = logging.getLogger(__name__)
ic.configureOutput(outputFunction=logger.debug)


class AbstractAttenuator(abc.ABC):
    """An abstract class for laser power attenuation.
    Both device communication and power curve fitting analysis are
    taken care of in this class
    """

    def __init__(self, attenuation_config):
        """Initialize the class and connect to the attenuation device.

        Parameters
        ----------
        attenuation_config : dict
            Parameters for device communication and measurement settings.
        """
        self.config = attenuation_config
        self.device = self._connect()

    @abc.abstractmethod
    def _connect(self):
        return None

    @abc.abstractmethod
    def set(self, val):
        pass

    @abc.abstractmethod
    def curr_pos(self):
        pass

    @abc.abstractmethod
    def home(self):
        pass

    def set_wavelength(self, wvl):
        """Set the wavelength, for wavelength-sensitive attenuators."""
        pass


class TestAttenuator(AbstractAttenuator):
    """Implementation of a Attenuator for testing purposes"""

    def __init__(self, attenuation_config):
        super().__init__(attenuation_config)

    def _connect(self):
        """Simulate connecting to the device."""
        logger.debug("Simulate connecting.")
        return None

    def _wait(self):
        """Wait for the Kinesis to have moved."""
        logger.debug("simulate waiting.")

    def home(self):
        """Home the device."""
        logger.debug("Simulate homing...")

    def _log_pos(self):
        """Log the current position."""
        pass

    def curr_pos(self):
        return 0

    def _move_absolute(self, pos):
        """Move to an absolute position.

        Parameters
        ----------
        pos : int
            The position to move to in internal steps.
        """
        logger.debug("Simulate moving to {:d}...".format(pos))
        self._log_pos()

    def _move_relative(self, step):
        """Move by a relative step.

        Parameters
        ----------
        step : int
            The step in internal units.
        """
        logger.debug("Simulate moving by {:d}...".format(step))

    def set(self, val):
        """Set a value. Called from outside, calls a specific function.

        Parameters
        ----------
        val : float
            The value to set to.
        """
        logger.debug("simulate setting value {:f}".format(val))

    def __del__(self):
        pass


class KinesisAttenuator(AbstractAttenuator):
    """Implementation of the AbstractAttenuator using a Thorlabs Kinesis
    rotation mount, rotating a half-wave plate followed in the beam path
    by a polarizing beam splitter cube to modulate the laser power output.
    """

    def __init__(self, attenuation_config, wait_after_move=0.5):
        super().__init__(attenuation_config)
        self.wait_after_move = wait_after_move

    def _connect(self):
        """Connect to a Thorlabs Kinesis rotary stage.

        For now, KDC101 with servo motor is supported. For different
        versions, add more ConnectionRecord possibilities.

        Returns
        -------
        motor : msl Equipment
            Interface to move the Kinesis rotator.

        Notes
        -----
        Uses ``self.config`` (dict, as saved in
        ``AbstractAttenuator.__init__``) for attenuation device
        communication and analysis parameters.
        """
        # ensure that the Kinesis folder is available on PATH
        kinesis_path = "C:/Program Files/Thorlabs/Kinesis"
        if kinesis_path not in os.environ["PATH"]:
            os.environ["PATH"] += os.pathsep + kinesis_path

        from msl.equipment import Backend, ConnectionRecord, EquipmentRecord
        from msl.equipment.resources.thorlabs import MotionControl

        record = EquipmentRecord(
            manufacturer="Thorlabs",
            model="KDC101",
            serial=self.config["serial"],
            connection=ConnectionRecord(
                backend=Backend.MSL,
                address="SDK::Thorlabs.MotionControl.KCube.DCServo.dll",
            ),
        )

        # avoid the FT_DeviceNotFound error
        MotionControl.build_device_list()

        # connect to the KCube Stepper Motor
        motor = record.connect()
        logger.debug("Connected to {}".format(motor))

        # load the configuration settings (so that we can use the
        # get_real_value_from_device_unit() method)
        motor.load_settings()
        # start polling at 200 ms
        motor.start_polling(200)

        # ic(motor.settings)

        return motor

    def _wait(self):
        """Wait for the Kinesis to have moved."""
        self.device.clear_message_queue()
        while True:
            status = self.device.convert_message(
                *self.device.wait_for_message()
            )["id"]
            if status == "Homed" or status == "Moved":
                break
            # time.sleep(.2)

    def home(self):
        """Home the device."""
        logger.debug("Homing...")
        self.device.home()
        self._wait()
        logger.debug(
            "Homing done. At position {} [device units]".format(
                self.device.get_position()
            )
        )

    def _log_pos(self):
        """Log the current position."""
        pos = self.device.get_position()
        pdevu = "At position {} [device units]".format(pos)
        pnatu = "At position {} [natural units]".format(
            self.device.get_real_value_from_device_unit(pos, "DISTANCE")
        )
        logger.debug(pdevu + pnatu)

    def curr_pos(self):
        """Return the current position."""
        pos = self.device.get_position()
        return self.device.get_real_value_from_device_unit(pos, "DISTANCE")

    def _move_absolute(self, pos):
        """Move to an absolute position.

        Parameters
        ----------
        pos : float
            The position in real-world units (degrees). Wrapped into the
            mount's ``[0, 360)`` travel range before moving, so a control
            value the calibration inverse produces just below the range
            (e.g. ``-4`` deg) maps to the mechanically identical ``356``
            deg instead of being rejected by the Kinesis stage (its
            configured position range starts at 0). ``-4`` and ``356`` are
            the same physical orientation, so this is exact regardless of
            the attenuation model.
            ``get_device_unit_from_real_value`` converts this to encoder
            steps.
        """
        pos = pos % 360.0
        pos_devu = self.device.get_device_unit_from_real_value(pos, "DISTANCE")
        self.device.move_to_position(pos_devu)
        self._wait()
        time.sleep(self.wait_after_move)
        # logger.debug('Moving done.')
        # self._log_pos()

    def _move_relative(self, step):
        """Move by a relative step.

        Parameters
        ----------
        step : int
            The step in internal units.
        """
        # logger.debug('Moving by {:d}...'.format(step))
        step_devu = self.device.get_device_unit_from_real_value(
            step, "DISTANCE"
        )
        self.device.move_relative(step_devu)
        self._wait()
        time.sleep(self.wait_after_move)
        # logger.debug('Moving done.')
        # self._log_pos()

    def set(self, val):
        """Set a value. Called from outside, calls a specific function.

        Parameters
        ----------
        val : float
            The value to set to.
        """
        self._move_absolute(val)

    def __del__(self):
        # __init__ may have failed before self.device was assigned
        # (e.g. _connect() raised FT_DeviceNotFound); guard against it.
        device = getattr(self, "device", None)
        if device is not None:
            device.stop_polling()
            device.disconnect()


class AAAOTF_lowlevel(serial.Serial):
    """Low-level implementation of AA AOTF communication via serial
    communication
    https://gitlab.com/nanooptics-code/hyperion/-/blob/master/hyperion/controller/aa/aa_modd18012.py

    Parameters
    ----------
    port : str
        The serial port used for the communication. Defaults to
        '/dev/ttyDAQ' (docker renamed); on a bare system use something
        like /dev/ttyACM0, on Windows COM.
    baudrate : int
        The baud rate for serial communication. Defaults to 115200.
    bytesize : int
        The byte size for serial communication. Defaults to 8.
    parity : one of ['N', 'E', 'O', 'M', 'S']
        Parity for serial communication. N: None, E: Even, O: Odd,
        M: Mark, S: Space. Defaults to N.
    stopbits : int
        The number of stop bits for serial communication. Defaults to 1.
    timeout : float
        The timeout for serial communication (in seconds). Defaults to 0.2.
    """

    def __init__(
        self,
        port="COM10",
        baudrate=57600,
        bytesize=8,
        parity="N",
        stopbits=1,
        timeout=1,
    ):
        paritydict = {
            "N": serial.PARITY_NONE,
            "E": serial.PARITY_EVEN,
            "O": serial.PARITY_ODD,
            "M": serial.PARITY_MARK,
            "S": serial.PARITY_SPACE,
        }
        bytesizedict = {
            5: serial.FIVEBITS,
            6: serial.SIXBITS,
            7: serial.SEVENBITS,
            8: serial.EIGHTBITS,
        }
        stopbitsdict = {
            1: serial.STOPBITS_ONE,
            2: serial.STOPBITS_TWO,
            1.5: serial.STOPBITS_ONE_POINT_FIVE,
        }
        super().__init__(
            port=port,
            baudrate=baudrate,
            bytesize=bytesizedict[bytesize],
            parity=paritydict[parity],
            stopbits=stopbitsdict[stopbits],
            timeout=timeout,
        )

    def main_enabled(self, value):
        """Enable the main output."""
        self.query("I{}".format(value))

    def enable(self, channel, value):
        """Enable single channels.

        Parameters
        ----------
        channel : int
            Channel to use (can be from 1 to 8 inclusive).
        value : bool
            True for on and False for off.
        """
        if value:
            value = 1
        else:
            value = 0

        self.query("L{}O{}".format(channel, value))

    def store(self):
        """Store current parameters into EEPROM."""
        self.query("E")

    def blanking(self, state, mode):
        """Define the blanking state.

        If True (False), all channels are on (off). It can be set to
        'internal' or 'external', where external means that the modulation
        voltage of the channel will be used to define the channel output.

        Parameters
        ----------
        state : bool
            Blanking state: True -> channels on.
        mode : str
            'external' or 'internal'. 'external' is used to follow TTL
            external modulation.
        """
        if mode == "internal":
            if state:
                self.query("L0I1O1")
            else:
                self.query("L0I1O0")
        elif mode == "external":
            if state:
                self.query("L0I0O1")
            else:
                self.query("L0I0O0")
        else:
            raise Warning("Blanking type not known.")

    def get_states(self):
        """Get the status of all the channels.

        Returns
        -------
        states : str
            Message from the driver describing all channel states.
        """
        return self.query("S")

    def frequency(self, channel, value):
        """Set the RF frequency for a given channel.

        Parameters
        ----------
        channel : int
            Channel to set the frequency.
        value : float
            Frequency to set in MHz (the accepted range depends on the
            channel).
        """
        self.query("L{}F{}".format(channel, value))

    def powerdb(self, channel, value):
        """Set the power for a given channel (in dB).

        Range: (0, 22) dBm.

        Parameters
        ----------
        channel : int
            Channel to use.
        value : float
            Power value in dBm.
        """
        self.query("L{}D{}".format(channel, value))

    # def power(self, channel, value):
    #     """Power for a given channel (in digital units).
    #     """
    #     self.query("L{}P{:04d}".format(channel, value), expectanswer=False)

    def query(self, cmd, values=None, expectanswer=True):
        """Send a command and receive the answer.

        Parameters
        ----------
        cmd : byte string
            The command to send. Necessary end-of-command syntax will be
            appended.
        values : dict
            Conversion of possible return values. Keys are the required
            outputs of this query function and values the expected serial
            answers.
        expectanswer : bool
            Whether to wait for an answer.
        """
        if self.in_waiting:
            self.reset_input_buffer()
        self.write(cmd.encode() + b"\r")
        time.sleep(0.1)

        if expectanswer:
            answer = self.read_until()
            answer = answer.decode().split("\rD")[0]

            if values is not None:
                valrev = {v: k for k, v in values.items()}
                answer = valrev[answer]
            return answer


class AAAOTFAttenuator(AbstractAttenuator):
    """Implementation of the AbstractAttenuator using an AOTF
    from AA.

    """

    CHANNELS = list(range(8))

    def __init__(self, attenuation_config, wait_after_move=0.5):
        """Initialize the AOTF attenuator.

        Parameters
        ----------
        attenuation_config : dict
            Keys for connection (at most ``port``, ``baudrate``,
            ``bytesize``, ``parity``, ``stopbits``, ``timeout``) and for
            the channel definition ``channeldef_loc`` (path to the csv file
            specifying channels and frequencies).
        wait_after_move : float
            Seconds to wait after a move.
        """
        super().__init__(attenuation_config)
        self.wait_after_move = wait_after_move
        self.currval = None
        self.wavelength = None

        self.channeldef = pd.read_csv(
            attenuation_config["channeldef_loc"], index_col=0
        )

    def _connect(self):
        """Connect to the device.

        Notes
        -----
        Uses at most these keys from the attenuation config: ``port``,
        ``baudrate``, ``bytesize``, ``parity``, ``stopbits``, ``timeout``.
        """
        pot_pars = [
            "port",
            "baudrate",
            "bytesize",
            "parity",
            "stopbits",
            "timeout",
        ]
        connection_pars = {
            k: v for k, v in self.config.items() if k in pot_pars
        }
        self.lowlvl = AAAOTF_lowlevel(**connection_pars)

    def set(self, val):
        self.currval = val
        # print('setting power dB to ', val)
        self.lowlvl.powerdb(self.channel, val)
        time.sleep(0.1)
        # print('set power of channel ', self.channel, ' to ', val)

    def curr_pos(self):
        return self.currval

    def home(self):
        pass

    def set_wavelength(self, wvl):
        """Set the wavelength, for wavelength-sensitive attenuators."""
        wvl = int(wvl)
        self.wavelength = wvl

        matches = self.channeldef.loc[self.channeldef["wavelength"] == wvl]
        if matches.empty:
            available = sorted(self.channeldef["wavelength"].tolist())
            raise ValueError(
                "Wavelength {} nm not found in AOTF channel definitions. "
                "Available wavelengths: {}. "
                "Check the channel definition file.".format(wvl, available)
            )
        self.channel = int(matches["channel"].values[0])
        self.lowlvl.enable(self.channel, True)
        # time.sleep(0.05)
        freq = matches["frequency"].values[0]
        self.lowlvl.frequency(self.channel, freq)
        # time.sleep(0.05)


class NIdaqmxAOAttenuator(AbstractAttenuator):
    """Implementation of the AbstractAttenuator using NIDAQmx analog output."""

    CHANNELS = list(range(8))

    def __init__(self, attenuation_config, wait_after_move=0.5):
        """Initialize the NIDAQmx analog-output attenuator.

        Parameters
        ----------
        attenuation_config : dict
            Must contain ``lines``, a dict mapping wavelength (int) to the
            analog-output line (e.g. 'Dev1/ao0').
        wait_after_move : float
            Seconds to wait after a move.
        """
        super().__init__(attenuation_config)
        self.wait_after_move = wait_after_move
        self.currval = None
        self.wavelength = None

    def _connect(self):
        """Connect to the device.

        Notes
        -----
        Uses at most these keys from the attenuation config: ``port``,
        ``baudrate``, ``bytesize``, ``parity``, ``stopbits``, ``timeout``.
        """
        import nidaqmx

        self.tasks = {}
        for wavelength, line in self.config["lines"].items():
            self.tasks[wavelength] = nidaqmx.Task()
            self.tasks[wavelength].ao_channels.add_ao_voltage_chan(line)

    def set(self, val):
        self.currval = val
        self.tasks[self.wavelength].write(val, auto_start=True)
        self.tasks[self.wavelength].stop()

    def curr_pos(self):
        return self.currval

    def home(self):
        pass

    def set_wavelength(self, wvl):
        """Set the wavelength, for wavelength-sensitive attenuators."""
        wvl = int(wvl)
        self.wavelength = wvl

    def __del__(self):
        if hasattr(self, "tasks"):
            for t in self.tasks.values():
                try:
                    t.close()
                except Exception:
                    pass


class FW102C_lowlevel(serial.Serial):
    """Low-level serial communication with a Thorlabs FW102C/FW212C
    motorized filter wheel.

    The wheel speaks ASCII over a USB virtual COM port: each command is
    terminated with a carriage return, the device echoes the command, and
    the reply ends with a ``> `` prompt. Only the handful of commands monet
    needs are wrapped (``pos``, ``pcount``). See the FW102C manual for the
    full command set.

    Parameters
    ----------
    port : str
        Serial port (e.g. 'COM9' on Windows, '/dev/ttyUSB0' on Linux).
    baudrate : int
        Baud rate. The FW102C default is 115200.
    bytesize, parity, stopbits, timeout : as for :class:`serial.Serial`.
    """

    def __init__(
        self,
        port="COM1",
        baudrate=115200,
        bytesize=8,
        parity="N",
        stopbits=1,
        timeout=2,
    ):
        paritydict = {
            "N": serial.PARITY_NONE,
            "E": serial.PARITY_EVEN,
            "O": serial.PARITY_ODD,
            "M": serial.PARITY_MARK,
            "S": serial.PARITY_SPACE,
        }
        bytesizedict = {
            5: serial.FIVEBITS,
            6: serial.SIXBITS,
            7: serial.SEVENBITS,
            8: serial.EIGHTBITS,
        }
        stopbitsdict = {
            1: serial.STOPBITS_ONE,
            2: serial.STOPBITS_TWO,
            1.5: serial.STOPBITS_ONE_POINT_FIVE,
        }
        super().__init__(
            port=port,
            baudrate=baudrate,
            bytesize=bytesizedict[bytesize],
            parity=paritydict[parity],
            stopbits=stopbitsdict[stopbits],
            timeout=timeout,
        )

    def _query(self, command):
        """Send ``command`` and return the device's reply up to the prompt."""
        self.reset_input_buffer()
        self.write((command + "\r").encode())
        # The wheel ends every reply with a '>' prompt; read up to it.
        return self.read_until(b">").decode(errors="ignore")

    @staticmethod
    def _last_number(reply):
        """Parse the trailing integer the wheel returns in a query reply.

        The reply echoes the (digit-free) query — e.g. ``pos?`` — then the
        numeric value and the prompt, so the last integer in the reply is
        the value.
        """
        nums = re.findall(r"\d+", reply)
        if not nums:
            raise ValueError(
                "No numeric response from FW102C: {!r}".format(reply)
            )
        return int(nums[-1])

    def get_position(self):
        """Return the current filter-wheel position (1-based int)."""
        return self._last_number(self._query("pos?"))

    def set_position(self, position):
        """Rotate the wheel to ``position`` (1-based int)."""
        self._query("pos={:d}".format(int(position)))

    def get_poscount(self):
        """Return the number of positions on the wheel (6 or 12)."""
        return self._last_number(self._query("pcount?"))


class FW102CFilterWheel(AbstractAttenuator):
    """Thorlabs FW102C/FW212C motorized filter wheel as a secondary,
    discrete attenuator.

    Unlike the primary (continuous) attenuator, this exposes a small number
    of integer positions, each holding a fixed (ND/bandpass) filter;
    ``set(position)`` rotates to one of them. It is used either in a single
    fixed default position, or switched between positions each of which has
    its own calibration — see :class:`monet.control.IlluminationControl`
    and the ``secondary_attenuator`` config section.
    """

    def __init__(self, attenuation_config, wait_after_move=0.5):
        """Initialize the filter wheel.

        Parameters
        ----------
        attenuation_config : dict
            Serial-connection keys (a subset of ``port``, ``baudrate``,
            ``bytesize``, ``parity``, ``stopbits``, ``timeout``).
        wait_after_move : float
            Seconds to wait after a move so the wheel settles.
        """
        super().__init__(attenuation_config)
        self.wait_after_move = wait_after_move

    def _connect(self):
        """Open the serial connection to the filter wheel."""
        pot_pars = [
            "port",
            "baudrate",
            "bytesize",
            "parity",
            "stopbits",
            "timeout",
        ]
        connection_pars = {
            k: v for k, v in self.config.items() if k in pot_pars
        }
        self.lowlvl = FW102C_lowlevel(**connection_pars)
        return self.lowlvl

    def set(self, val):
        """Rotate the wheel to integer position ``val``."""
        self.lowlvl.set_position(int(val))
        time.sleep(self.wait_after_move)

    def curr_pos(self):
        """Return the current wheel position (1-based int)."""
        return self.lowlvl.get_position()

    def position_count(self):
        """Return the number of positions on the wheel."""
        return self.lowlvl.get_poscount()

    def home(self):
        """No-op: a filter wheel's positions are absolute (no homing)."""
        pass


class TestFW102CFilterWheel(AbstractAttenuator):
    """Simulated FW102C filter wheel for tests (no serial hardware)."""

    def __init__(self, attenuation_config):
        super().__init__(attenuation_config)
        self._pos = int(attenuation_config.get("default_position", 1))

    def _connect(self):
        logger.debug("Simulate connecting to FW102C filter wheel.")
        return None

    def set(self, val):
        self._pos = int(val)
        logger.debug("Simulate FW102C set to position %d", self._pos)

    def curr_pos(self):
        return self._pos

    def position_count(self):
        return int(self.config.get("position_count", 6))

    def home(self):
        logger.debug("Simulate FW102C home (no-op).")
