"""Tests for the helper that imports simpleaq.py with stubbed drivers."""
import gc
import os
import sys
import unittest
import weakref

from absl import flags

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tests import simpleaq_stubs


class TestImportSimpleaq(unittest.TestCase):

  def test_an_earlier_import_is_not_freed(self):
    # If it were, the next import could get its id() and absl would raise
    # DuplicateFlagError for --env (a flake seen once in CI).
    earlier = weakref.ref(simpleaq_stubs.import_simpleaq())
    gc.collect()
    self.assertIsNotNone(earlier())
    self.assertIsNot(simpleaq_stubs.import_simpleaq(), earlier())

  def test_the_module_absl_names_for_env_is_alive(self):
    simpleaq_stubs.import_simpleaq()
    gc.collect()
    simpleaq_stubs.import_simpleaq()
    owner = flags.FLAGS.find_module_id_defining_flag('env')
    self.assertIn(owner, [id(m) for m in simpleaq_stubs._imported])


if __name__ == '__main__':
  unittest.main()
