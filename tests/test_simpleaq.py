"""Regression tests for simpleaq.py's subprocess handling."""
import ast
import os
import sys
import unittest
from unittest import mock

# The repository root, not this folder: tests/devices must not be found as
# the firmware's `devices` package.
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tests.simpleaq_stubs import SIMPLEAQ_PY, import_simpleaq


def completed(stdout='', returncode=0):
  return mock.MagicMock(stdout=stdout, returncode=returncode)


class TestSimpleaqDiagnostics(unittest.TestCase):

  def setUp(self):
    self.simpleaq = import_simpleaq()

  def test_collect_diagnostic_logs_uses_list_args_no_shell(self):
    """Diagnostic collection must run commands as list args, not shell strings."""
    with mock.patch.object(self.simpleaq.subprocess, 'run', return_value=completed("line1\nline2\n")) as run:
      logs = self.simpleaq._collect_diagnostic_logs()

    commands = [call.args[0] for call in run.call_args_list]
    for command in commands:
      self.assertIsInstance(command, list)
      self.assertNotIn('shell', run.call_args_list[commands.index(command)].kwargs)
      joined = ' '.join(command)
      for shell_syntax in ('|', '&&', '||', ';'):
        self.assertNotIn(shell_syntax, joined)

    self.assertIn(['dmesg'], commands)
    # journalctl is asked for the last lines, so it doesn't read the whole journal.
    self.assertIn(['journalctl', '-u', 'simpleaq.service', '-n', '100', '--no-pager'], commands)
    self.assertIn(['journalctl', '-u', 'NetworkManager', '-n', '100', '--no-pager'], commands)
    self.assertIn(['journalctl', '-t', 'wifi-watchdog', '-n', '50', '--no-pager'], commands)
    self.assertIn(['nmcli', 'device', 'show', 'wlan0'], commands)
    self.assertEqual(set(logs), {'dmesg', 'simpleaq', 'networkmanager', 'wifi-watchdog', 'network state'})

  def test_a_command_that_cannot_run_is_noted_not_raised(self):
    with mock.patch.object(self.simpleaq.subprocess, 'run', side_effect=FileNotFoundError(2, 'No such file')):
      logs = self.simpleaq._collect_diagnostic_logs()
    self.assertIn('could not run dmesg', logs['dmesg'])

  def test_tail_lines_returns_last_n_lines(self):
    """_tail_lines must return only the last n lines joined by newlines."""
    text = "\n".join("line{}".format(i) for i in range(150))
    lines = self.simpleaq._tail_lines(text, 100).splitlines()
    self.assertEqual(len(lines), 100)
    self.assertEqual(lines[0], "line50")
    self.assertEqual(lines[-1], "line149")

  def test_no_os_system_or_shell_true_after_cleanup(self):
    """simpleaq.py must no longer use os.system or subprocess.run(shell=True)."""
    with open(SIMPLEAQ_PY, encoding='utf-8') as f:
      tree = ast.parse(f.read())

    offenders = []
    for node in ast.walk(tree):
      if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
        if node.func.attr == 'run':
          for kw in node.keywords:
            if kw.arg == 'shell' and isinstance(kw.value, ast.Constant) and kw.value.value is True:
              offenders.append(('subprocess.run(shell=True)', node.lineno))
        if node.func.attr == 'system':
          offenders.append(('os.system call', node.lineno))

    self.assertEqual(offenders, [], "Found shell=True or os.system calls: {}".format(offenders))


class TestRestartSetupWifi(unittest.TestCase):
  """After new settings, the setup wifi is restarted if it's on (down, then up)."""

  def setUp(self):
    self.simpleaq = import_simpleaq()

  def run_with(self, active, down_returncode=0):
    def run(command, **kwargs):
      if command[:2] == ['nmcli', '-t']:
        return completed(active)
      if command[:3] == ['nmcli', 'connection', 'down']:
        return completed(returncode=down_returncode)
      return completed()
    with mock.patch.object(self.simpleaq.subprocess, 'run', side_effect=run) as mocked:
      self.simpleaq.restart_setup_wifi()
    return [call.args[0] for call in mocked.call_args_list]

  def test_the_setup_wifi_is_restarted_when_it_is_on(self):
    commands = self.run_with('Wifi\nSimpleAQ-AP\nlo\n')
    self.assertEqual(commands[1:], [['nmcli', 'connection', 'down', 'SimpleAQ-AP'],
                                    ['nmcli', 'connection', 'up', 'SimpleAQ-AP']])

  def test_nothing_is_done_when_it_is_off(self):
    self.assertEqual(len(self.run_with('Wifi\nlo\n')), 1)

  def test_it_is_not_brought_up_if_taking_it_down_failed(self):
    commands = self.run_with('SimpleAQ-AP\n', down_returncode=10)
    self.assertNotIn(['nmcli', 'connection', 'up', 'SimpleAQ-AP'], commands)


if __name__ == '__main__':
  unittest.main()
