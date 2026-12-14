"""Regression tests for the main loop's timing."""
import os
import sys
import unittest

# The repository root, not this folder: tests/devices must not be found as
# the firmware's `devices` package.
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tests.simpleaq_stubs import SIMPLEAQ_PY, import_simpleaq


class TestSimpleaqTiming(unittest.TestCase):

  def setUp(self):
    self.next_cycle_start = import_simpleaq().next_cycle_start

  def starts(self, durations, interval=60):
    """When each cycle starts, for cycles taking `durations` seconds."""
    start, starts = 0.0, [0.0]
    for duration in durations:
      start = self.next_cycle_start(start, interval, start + duration)
      starts.append(start)
    return starts

  def test_the_time_a_cycle_takes_does_not_add_up(self):
    # Sleeping a whole interval after each 2 s cycle would start them at 62, 124, ...
    self.assertEqual(self.starts([2] * 5), [0, 60, 120, 180, 240, 300])

  def test_a_long_cycle_is_not_followed_by_a_burst(self):
    # A 150 s cycle (a slow upload): the next one starts as it ends, then the
    # schedule goes on from there, never two cycles less than an interval apart.
    starts = self.starts([150, 2, 2])
    self.assertEqual(starts, [0, 150, 210, 270])
    self.assertTrue(all(b - a >= 60 for a, b in zip(starts, starts[1:])))

  def test_the_loop_uses_it(self):
    with open(SIMPLEAQ_PY, encoding='utf-8') as f:
      source = f.read()
    # The old drift-prone pattern.
    self.assertNotIn('time.sleep(interval)', source)
    self.assertIn('cycle_start = next_cycle_start(cycle_start, interval, time.time())', source)


if __name__ == '__main__':
  unittest.main()
