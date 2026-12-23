"""gps_speed finds the speed a serial GPS talks at, and gives gpsd its port at
that speed."""
import json
import os
import pty
import socket
import tempfile
import termios
import threading
import time
import tty
import unittest
from unittest import mock

from devices import gps_speed


def sentence(body):
    check = 0
    for byte in body.encode():
        check ^= byte
    return ('$%s*%02X\r\n' % (body, check)).encode()


RMC = sentence('GNRMC,184501.00,V,,,,,,,231226,,,N')


class SerialGps(object):
    """A GPS on a pseudo-terminal that talks only while the port is at `speed`."""

    def __init__(self, test, speed, start=9600):
        self.master, self.slave = pty.openpty()
        tty.setraw(self.slave)
        attrs = termios.tcgetattr(self.slave)
        attrs[4] = attrs[5] = getattr(termios, 'B%d' % start)
        termios.tcsetattr(self.slave, termios.TCSANOW, attrs)
        os.set_blocking(self.master, False)
        self.port = os.ttyname(self.slave)
        self.speed = None if speed is None else getattr(termios, 'B%d' % speed)
        self.running = True
        threading.Thread(target=self.talk, daemon=True).start()
        test.addCleanup(self.close)

    def talk(self):
        while self.running:
            try:
                if termios.tcgetattr(self.slave)[4] == self.speed:
                    os.write(self.master, b'$GNGSA,A,1,,,*1E\r\n' + RMC)
            except (BlockingIOError, termios.error, OSError):
                pass
            time.sleep(0.1)

    def port_speed(self):
        return termios.tcgetattr(self.slave)[4]

    def close(self):
        self.running = False
        time.sleep(0.15)
        os.close(self.master)
        os.close(self.slave)


class TestIsNmea(unittest.TestCase):

    def test_a_sentence_with_a_good_checksum(self):
        self.assertTrue(gps_speed.is_nmea(b'\x00\xff' + RMC))

    def test_a_bad_checksum_is_not_nmea(self):
        self.assertFalse(gps_speed.is_nmea(RMC.replace(b'V', b'A')))

    def test_garbage_is_not_nmea(self):
        self.assertFalse(gps_speed.is_nmea(bytes(range(256)) * 4))


class TestFindSpeed(unittest.TestCase):

    def test_it_finds_the_speed_and_leaves_the_port_at_it(self):
        gps = SerialGps(self, speed=38400)
        self.assertEqual(gps_speed.find_speed(gps.port, listen_sec=0.5), 38400)
        self.assertEqual(gps.port_speed(), termios.B38400)

    def test_a_gps_at_the_usual_speed_is_found_first(self):
        gps = SerialGps(self, speed=9600)
        started = time.monotonic()
        self.assertEqual(gps_speed.find_speed(gps.port, listen_sec=0.5), 9600)
        self.assertLess(time.monotonic() - started, 0.6)

    def test_a_silent_port_has_no_speed_and_is_left_as_it_was(self):
        gps = SerialGps(self, speed=None, start=4800)
        self.assertIsNone(gps_speed.find_speed(gps.port, listen_sec=0.2))
        self.assertEqual(gps.port_speed(), termios.B4800)


class FakeControl(object):
    """gpsd's control socket: records commands and answers each."""

    def __init__(self, test, answer='OK'):
        folder = tempfile.TemporaryDirectory()
        test.addCleanup(folder.cleanup)
        self.path = os.path.join(folder.name, 'gpsd.sock')
        self.server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.server.bind(self.path)
        self.server.listen(4)
        test.addCleanup(self.server.close)
        self.answer = answer
        self.commands = []
        threading.Thread(target=self.serve, daemon=True).start()
        patcher = mock.patch.dict(os.environ, {'GPSD_SOCKET': self.path})
        patcher.start()
        test.addCleanup(patcher.stop)

    def serve(self):
        while True:
            try:
                client, _ = self.server.accept()
            except OSError:
                return
            with client:
                self.commands.append(client.recv(256).decode().strip())
                client.sendall((self.answer + '\n').encode())


class TestGpsdControl(unittest.TestCase):

    def test_it_sends_the_command(self):
        control = FakeControl(self)
        gps_speed.gpsd_control('-/dev/ttyS0')
        self.assertEqual(control.commands, ['-/dev/ttyS0'])

    def test_a_refusal_is_an_error(self):
        FakeControl(self, answer='ERROR')
        with self.assertRaises(OSError):
            gps_speed.gpsd_control('+/dev/ttyS0')


class TestGivePort(unittest.TestCase):

    def test_the_port_goes_back_to_gpsd_at_the_gps_speed(self):
        control = FakeControl(self)
        gps = SerialGps(self, speed=38400)
        with mock.patch.object(gps_speed, 'LISTEN_SEC', 0.5):
            self.assertEqual(gps_speed.give_gpsd_port_at_gps_speed(gps.port), 38400)
        self.assertEqual(control.commands, ['-' + gps.port, '+' + gps.port])

    def test_the_port_goes_back_to_gpsd_even_after_an_error(self):
        control = FakeControl(self)
        with mock.patch.object(gps_speed, 'find_speed', side_effect=OSError('busy')):
            with self.assertRaises(OSError):
                gps_speed.give_gpsd_port_at_gps_speed('/dev/ttyS0')
        self.assertEqual(control.commands, ['-/dev/ttyS0', '+/dev/ttyS0'])


class FakeGpsd(object):
    """gpsd on localhost answering ?DEVICES."""

    def __init__(self, test, devices):
        self.server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.server.bind(('127.0.0.1', 0))
        self.server.listen(4)
        test.addCleanup(self.server.close)
        self.devices = devices
        threading.Thread(target=self.serve, daemon=True).start()
        patcher = mock.patch.object(gps_speed, 'GPSD_ADDRESS', self.server.getsockname())
        patcher.start()
        test.addCleanup(patcher.stop)

    def serve(self):
        while True:
            try:
                client, _ = self.server.accept()
            except OSError:
                return
            with client:
                client.sendall(b'{"class":"VERSION"}\n')
                client.recv(64)
                client.sendall((json.dumps({'class': 'DEVICES', 'devices': self.devices}) + '\n').encode())


class TestUnrecognisedPorts(unittest.TestCase):

    def test_only_serial_ports_without_a_driver(self):
        FakeGpsd(self, [{'path': '/dev/ttyS0', 'bps': 9600},
                        {'path': '/dev/ttyUSB0', 'driver': 'NMEA0183'},
                        {'path': 'tcp://127.0.0.1:2000'}])
        self.assertEqual(gps_speed.unrecognised_ports(), ['/dev/ttyS0'])

    def test_none_when_gpsd_has_no_device(self):
        FakeGpsd(self, [])
        self.assertEqual(gps_speed.unrecognised_ports(), [])


if __name__ == '__main__':
    unittest.main()
