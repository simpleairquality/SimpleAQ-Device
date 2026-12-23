"""The UART GPS waits for gpsd after the Pi starts, and without a GPS the
program goes on without it, the clock then set by NTP alone."""
import importlib
import json
import socket
import sys
import threading
import time
import unittest
from unittest import mock

NOT_ACTIVE = UserWarning('GPS not active')


class FakeGpsd(object):
    """Stands in for gpsd-py3: each call answers with the next outcome."""

    def __init__(self, connects=(), polls=()):
        self.connects = list(connects)
        self.polls = list(polls)
        self.gpsd_socket = None
        self.gpsd_stream = None
        self.connections = []

    def connect(self):
        outcome = self.connects.pop(0) if self.connects else None
        if isinstance(outcome, Exception):
            raise outcome
        self.gpsd_socket = mock.Mock()
        self.gpsd_stream = mock.Mock()
        self.connections.append(self.gpsd_socket)

    def get_current(self):
        outcome = self.polls.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


class BootClock(object):
    """Seconds since the Pi started; sleeping moves it on."""

    def __init__(self, now):
        self.now = now
        self.sleeps = []

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


def no_fix():
    return mock.Mock(mode=1)


class GpsdTest(unittest.TestCase):

    def load(self, fake):
        patcher = mock.patch.dict(sys.modules, {'gpsd': fake})
        patcher.start()
        self.addCleanup(patcher.stop)
        sys.modules.pop('devices.uartnmeagps', None)
        self.module = importlib.import_module('devices.uartnmeagps')
        # By default gpsd has no port it hasn't recognised a GPS on.
        self.ports = self.patch('unrecognised_ports', return_value=[])
        self.give = self.patch('give_gpsd_port_at_gps_speed', return_value=None)
        return self.module

    def patch(self, name, **kwargs):
        patcher = mock.patch.object(self.module.gps_speed, name, **kwargs)
        self.addCleanup(patcher.stop)
        return patcher.start()


class TestWaitForGpsd(GpsdTest):

    def test_it_waits_for_gpsd_to_start_and_see_the_gps(self):
        packet = no_fix()
        fake = FakeGpsd(connects=[ConnectionRefusedError(), ConnectionRefusedError()],
                        polls=[NOT_ACTIVE, NOT_ACTIVE, packet])
        module = self.load(fake)
        clock = BootClock(40)
        self.assertIs(module.wait_for_gpsd(since_boot=clock, sleep=clock.sleep), packet)
        self.assertEqual(clock.sleeps, [module.GPSD_RETRY_SEC] * 4)
        # It stays connected while gpsd looks for the GPS.
        self.assertEqual(len(fake.connections), 1)
        fake.gpsd_socket.settimeout.assert_called_once_with(module.GPSD_TIMEOUT_SEC)

    def test_it_gives_up_once_the_pi_has_been_up_long_enough(self):
        fake = FakeGpsd(connects=[ConnectionRefusedError()] * 1000)
        module = self.load(fake)
        clock = BootClock(40)
        with self.assertRaises(ConnectionRefusedError):
            module.wait_for_gpsd(since_boot=clock, sleep=clock.sleep)
        self.assertLessEqual(clock.now, module.GPSD_BOOT_WAIT_SEC)
        self.assertGreater(clock.now, module.GPSD_BOOT_WAIT_SEC - 2 * module.GPSD_RETRY_SEC)

    def test_gpsd_that_never_sees_a_gps_is_given_up_too(self):
        fake = FakeGpsd(polls=[NOT_ACTIVE] * 1000)
        module = self.load(fake)
        clock = BootClock(40)
        with self.assertRaises(UserWarning):
            module.wait_for_gpsd(since_boot=clock, sleep=clock.sleep)
        self.assertLessEqual(clock.now, module.GPSD_BOOT_WAIT_SEC)
        self.assertIsNone(fake.gpsd_socket)
        fake.connections[0].close.assert_called_once_with()

    def test_it_finds_the_speed_of_a_gps_gpsd_has_not_recognised(self):
        packet = no_fix()
        fake = FakeGpsd(polls=[NOT_ACTIVE] * 5 + [packet])
        module = self.load(fake)
        self.ports.return_value = ['/dev/ttyS0']
        self.give.return_value = 38400
        clock = BootClock(40)
        self.assertIs(module.wait_for_gpsd(since_boot=clock, sleep=clock.sleep), packet)
        self.give.assert_called_once_with('/dev/ttyS0')
        # gpsd had a few seconds to recognise the GPS first, and the wait
        # went on with a new connection, which sees the port gpsd got back.
        self.assertGreaterEqual(clock.sleeps.count(module.GPSD_RETRY_SEC), module.GPSD_RECOGNISE_SEC // module.GPSD_RETRY_SEC)
        self.assertEqual(len(fake.connections), 2)
        self.assertLess(clock.now, 60)

    def test_no_speed_with_nmea_means_no_gps_at_once(self):
        fake = FakeGpsd(polls=[NOT_ACTIVE] * 1000)
        module = self.load(fake)
        self.ports.return_value = ['/dev/ttyS0']
        clock = BootClock(40)
        with self.assertRaises(module.NoGpsError):
            module.wait_for_gpsd(since_boot=clock, sleep=clock.sleep)
        self.assertLess(clock.now, 60)
        self.give.assert_called_once_with('/dev/ttyS0')

    def test_if_it_cannot_look_for_the_speed_it_waits_as_before(self):
        fake = FakeGpsd(polls=[NOT_ACTIVE] * 1000)
        module = self.load(fake)
        self.ports.side_effect = OSError('no control socket')
        clock = BootClock(40)
        with self.assertLogs('absl', level='WARNING'), self.assertRaises(UserWarning):
            module.wait_for_gpsd(since_boot=clock, sleep=clock.sleep)
        self.assertGreater(clock.now, module.GPSD_BOOT_WAIT_SEC - 2 * module.GPSD_RETRY_SEC)
        self.assertEqual(self.ports.call_count, 1)

    def test_a_gps_gpsd_recognises_in_time_is_left_alone(self):
        packet = no_fix()
        module = self.load(FakeGpsd(polls=[NOT_ACTIVE, NOT_ACTIVE, packet]))
        self.ports.return_value = ['/dev/ttyS0']
        clock = BootClock(40)
        self.assertIs(module.wait_for_gpsd(since_boot=clock, sleep=clock.sleep), packet)
        self.ports.assert_not_called()

    def test_well_after_the_pi_started_it_looks_for_the_speed_at_once(self):
        packet = no_fix()
        fake = FakeGpsd(polls=[NOT_ACTIVE, NOT_ACTIVE, packet])
        module = self.load(fake)
        self.ports.return_value = ['/dev/ttyS0']
        self.give.return_value = 38400
        clock = BootClock(600)
        self.assertIs(module.wait_for_gpsd(since_boot=clock, sleep=clock.sleep), packet)
        self.give.assert_called_once_with('/dev/ttyS0')
        self.assertLessEqual(clock.now, 600 + module.GPSD_RECOGNISE_SEC)

    def test_well_after_the_pi_started_it_asks_once(self):
        fake = FakeGpsd(connects=[ConnectionRefusedError()])
        module = self.load(fake)
        clock = BootClock(600)
        with self.assertRaises(ConnectionRefusedError):
            module.wait_for_gpsd(since_boot=clock, sleep=clock.sleep)
        self.assertEqual(clock.sleeps, [])

    def test_a_gps_that_is_there_costs_no_wait(self):
        packet = no_fix()
        module = self.load(FakeGpsd(polls=[packet]))
        clock = BootClock(600)
        self.assertIs(module.wait_for_gpsd(since_boot=clock, sleep=clock.sleep), packet)
        self.assertEqual(clock.sleeps, [])


class TestUartNmeaGps(GpsdTest):

    def make(self, fake, since_boot=600, **kwargs):
        module = self.load(fake)
        patcher = mock.patch.object(module, 'seconds_since_boot', return_value=since_boot)
        patcher.start()
        self.addCleanup(patcher.stop)
        return module.UartNmeaGps(remotestorage=None, localstorage=mock.Mock(), timesource=mock.Mock(), **kwargs)

    def test_without_a_gps_it_is_left_out_and_ntp_sets_the_clock(self):
        with self.assertLogs('absl', level='WARNING') as logs, self.assertRaises(Exception):
            self.make(FakeGpsd(connects=[ConnectionRefusedError()]))
        self.assertTrue(any('NTP' in line for line in logs.output))

    def test_with_the_i2c_gps_it_asks_once_and_never_looks_for_a_speed(self):
        fake = FakeGpsd(polls=[NOT_ACTIVE] * 10)
        module = self.load(fake)
        self.ports.return_value = ['/dev/ttyS0']
        patcher = mock.patch.object(module, 'seconds_since_boot', return_value=40)
        patcher.start()
        self.addCleanup(patcher.stop)
        with mock.patch.object(module.time, 'sleep') as sleep, \
             self.assertLogs('absl', level='INFO') as logs, self.assertRaises(Exception):
            module.UartNmeaGps(remotestorage=None, localstorage=mock.Mock(), timesource=mock.Mock(),
                               detected=frozenset({'system', 'gps'}))
        sleep.assert_not_called()
        self.ports.assert_not_called()
        self.assertTrue(any('PA1010D' in line for line in logs.output))
        self.assertFalse(any('NTP' in line for line in logs.output))

    def test_with_the_i2c_gps_a_uart_gps_gpsd_sees_is_still_found(self):
        gps = self.make(FakeGpsd(polls=[no_fix(), no_fix()]), since_boot=40, detected=frozenset({'gps'}))
        self.assertFalse(gps.publish())

    def test_after_gpsd_goes_away_it_connects_afresh(self):
        fake = FakeGpsd(polls=[no_fix(), BrokenPipeError(), no_fix()])
        gps = self.make(fake)
        first = fake.gpsd_socket
        self.assertEqual(gps.publish(), 'UARTNMEAGPS')
        first.close.assert_called_once_with()
        self.assertFalse(gps.publish())
        self.assertEqual(len(fake.connections), 2)

    def test_while_gpsd_is_down_each_reading_tries_again(self):
        fake = FakeGpsd(polls=[no_fix(), BrokenPipeError(), no_fix()])
        gps = self.make(fake)
        self.assertEqual(gps.publish(), 'UARTNMEAGPS')
        fake.connects = [ConnectionRefusedError(), ConnectionRefusedError()]
        self.assertEqual(gps.publish(), 'UARTNMEAGPS')
        self.assertEqual(gps.publish(), 'UARTNMEAGPS')
        self.assertFalse(gps.publish())


class StuckGpsd(object):
    """A gpsd on localhost that greets a client and then never answers it."""

    def __init__(self):
        self.server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.server.bind(('127.0.0.1', 0))
        self.server.listen(4)
        self.port = self.server.getsockname()[1]
        self.clients = []
        threading.Thread(target=self.serve, daemon=True).start()

    def serve(self):
        while True:
            try:
                client, _ = self.server.accept()
            except OSError:
                return
            self.clients.append(client)
            for message in ({'class': 'VERSION'}, {'class': 'DEVICES', 'devices': [{'path': '/dev/ttyS0'}]},
                            {'class': 'WATCH', 'enable': True}):
                client.sendall((json.dumps(message) + '\n').encode())

    def close(self):
        self.server.close()
        for client in self.clients:
            client.close()


class TestStuckGpsd(unittest.TestCase):
    """With the real gpsd-py3: a gpsd that stops answering can't hold up the readings."""

    def test_a_stuck_gpsd_times_out(self):
        try:
            gpsd = importlib.import_module('gpsd')
        except ImportError:
            self.skipTest('gpsd-py3 is not installed')
        sys.modules.pop('devices.uartnmeagps', None)
        module = importlib.import_module('devices.uartnmeagps')
        self.addCleanup(module._disconnect)
        stuck = StuckGpsd()
        self.addCleanup(stuck.close)
        connect = gpsd.connect
        with mock.patch.object(gpsd, 'connect', lambda: connect(port=stuck.port)), \
             mock.patch.object(module, 'GPSD_TIMEOUT_SEC', 0.5):
            started = time.monotonic()
            with self.assertRaises(OSError):
                module.wait_for_gpsd(since_boot=lambda: 600)
            self.assertLess(time.monotonic() - started, 5)


if __name__ == '__main__':
    unittest.main()
