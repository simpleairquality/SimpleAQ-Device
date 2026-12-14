"""Regression test for the main loop interval timing fix."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from simpleaq_stubs import SIMPLEAQ_PY, import_simpleaq


class TestSimpleaqTiming(unittest.TestCase):

  def test_sleep_computes_target_time_to_avoid_drift(self):
    """The main loop must sleep until the next target time, not just interval seconds."""
    import_simpleaq()
    with open(SIMPLEAQ_PY, encoding='utf-8') as f:
      source = f.read()
    # The old buggy code called time.sleep(interval).
    self.assertNotIn('time.sleep(interval)', source)
    # The fixed code computes a sleep_for target.
    self.assertIn('sleep_for = max(0.0, next_time - time.time())', source)
    self.assertIn('time.sleep(sleep_for)', source)


if __name__ == '__main__':
  unittest.main()
