"""Import simpleaq.py with its hardware drivers stubbed out.

The stubs are only in sys.modules while simpleaq is imported, so other tests
in the same run still get the real modules.
"""
import contextlib
import importlib
import os
import sys
import types
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SIMPLEAQ_PY = os.path.join(ROOT, 'simpleaq.py')

_SUBMODULES = [
    'devices.system', 'devices.bme688', 'devices.bmp3xx', 'devices.gps',
    'devices.pm25', 'devices.sen5x', 'devices.sen6x',
    'devices.dfrobot_multigassensor', 'devices.pcbartists_decibel',
    'devices.uartnmeagps', 'devices.scd4x', 'devices.lps28',
    'localstorage.localdummy', 'localstorage.localsqlite',
    'remotestorage.dummystorage', 'remotestorage.influxstorage',
    'remotestorage.simpleaqstorage',
    'timesources.systemtimesource', 'timesources.synctimesource',
    'home_assistant',
]


def import_simpleaq():
  stubs = {}
  for name in ['devices', 'localstorage', 'remotestorage', 'timesources']:
    package = types.ModuleType(name)
    package.__path__ = []
    stubs[name] = package
  for name in _SUBMODULES:
    stubs[name] = mock.MagicMock()
  stubs['RPi'] = mock.MagicMock()
  stubs['RPi.GPIO'] = stubs['RPi'].GPIO
  stubs['sensirion_i2c_driver'] = mock.MagicMock()
  if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
  with mock.patch.dict(sys.modules, stubs):
    sys.modules.pop('simpleaq', None)
    return importlib.import_module('simpleaq')
