"""detect_devices looks for the I2C GPS before a UART GPS, and tells each
device what it has found so far."""
import ast
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tests.simpleaq_stubs import ROOT, SIMPLEAQ_PY, import_simpleaq


class Recorder(object):
  """A device class that records how it was made, and is found or not."""

  def __init__(self, name, found, made):
    self.name, self.found, self.made = name, found, made

  def __call__(self, **kwargs):
    self.made.append((self.name, kwargs))
    if not self.found:
      raise OSError('not here')
    return mock.Mock(publish=mock.Mock(return_value=False))


class TestDetectDevices(unittest.TestCase):

  def setUp(self):
    self.simpleaq = import_simpleaq()

  def test_the_i2c_gps_is_looked_for_before_a_uart_gps(self):
    names = list(self.simpleaq.device_map)
    self.assertLess(names.index('gps'), names.index('uartnmeagps'))

  def test_each_device_is_told_what_was_found_before_it(self):
    made = []
    device_map = {'system': Recorder('system', True, made),
                  'gps': Recorder('gps', True, made),
                  'uartnmeagps': Recorder('uartnmeagps', False, made)}
    with mock.patch.object(self.simpleaq, 'device_map', device_map), \
         mock.patch.dict(os.environ, {'detected_devices': 'system,gps'}):
      self.simpleaq.detect_devices(None)
    told = dict((name, kwargs['detected']) for name, kwargs in made)
    self.assertEqual(told['system'], frozenset())
    self.assertEqual(told['gps'], frozenset({'system'}))
    self.assertEqual(told['uartnmeagps'], frozenset({'system', 'gps'}))


class TestDeviceClassesTakeExtraArguments(unittest.TestCase):
  """detect_devices passes every device the same arguments, `detected` among
  them; a device class that refused one would never be detected."""

  def test_every_device_class_takes_keyword_arguments(self):
    tree = ast.parse(open(SIMPLEAQ_PY).read())
    device_map = next(node.value for node in ast.walk(tree)
                      if isinstance(node, ast.Assign) and getattr(node.targets[0], 'id', None) == 'device_map')
    wanted = {value.id for value in device_map.values}
    classes = {}
    folder = os.path.join(ROOT, 'devices')
    for name in os.listdir(folder):
      if name.endswith('.py'):
        for node in ast.walk(ast.parse(open(os.path.join(folder, name)).read())):
          if isinstance(node, ast.ClassDef):
            classes[node.name] = node
    for name in sorted(wanted):
      init = next((item for item in classes[name].body
                   if isinstance(item, ast.FunctionDef) and item.name == '__init__'), None)
      self.assertIsNotNone(init, name)
      self.assertIsNotNone(init.args.kwarg, '{}.__init__ takes no **kwargs'.format(name))


if __name__ == '__main__':
  unittest.main()
