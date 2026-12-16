"""Tests for ble_setup_session.py.  Run with: python3 -m unittest test_ble_setup_session"""

import unittest

import ble_setup_session as s


class FakeSystem:
  def __init__(self, current=None, wifi_ok=True, internet=True, cloud=None, online_before=False, sees=True):
    self._current = current or s.Current()
    self.wifi_ok = wifi_ok
    self.sees = sees
    self._internet = internet
    self.online_before = online_before
    self.tried = False
    self.cloud = cloud or {}
    self.calls = []
    self.saved = None
    self.servers_checked = []

  def current(self):
    return self._current

  def try_wifi(self, ssid, password):
    self.calls.append(('try_wifi', ssid, password))
    self.tried = True
    return self.wifi_ok

  def sees_wifi(self, ssid):
    self.calls.append(('sees_wifi', ssid))
    return self.sees

  def forget_tried_wifi(self):
    self.calls.append(('forget_tried_wifi',))

  def check_with_simpleaq(self, device_id, token):
    self.calls.append(('check', device_id, token))
    return self.cloud.get((device_id, token), 403)

  def internet(self, server=None):
    self.servers_checked.append(server)
    return self._internet if self.tried else self.online_before

  def save(self, **values):
    self.saved = values


GOOD = {s.SSID: 'Home Network', s.PASSWORD: 'correct horse', s.TOKEN: 'new-token', s.DEVICE_ID: 'new-device'}
OWNED = s.Current(device_id='old-device', token='old-token', server='https://www.simpleaq.org/api/dataupload')


def values(**changes):
  v = dict(GOOD)
  v.update(changes)
  return {k: x for k, x in v.items() if x is not None}


class AttemptTest(unittest.TestCase):

  def test_the_server_it_is_given_is_the_one_checked(self):
    # A SimpleAQ server of the owner's own: reaching it is what counts, not www.simpleaq.org.
    own = 'http://192.168.1.10:3000/api/dataupload'
    system = FakeSystem()
    self.assertEqual(s.attempt(values(**{s.SERVER: own}), system), s.CONNECTED)
    self.assertEqual(system.servers_checked, [own])
    self.assertEqual(system.saved['server'], own)

  def test_without_a_server_the_one_it_had_is_checked(self):
    system = FakeSystem(current=OWNED)
    self.assertEqual(s.attempt(values(**{s.TOKEN: 'old-token', s.DEVICE_ID: 'old-device'}), system), s.CONNECTED)
    self.assertEqual(system.servers_checked, [OWNED.server])

  def test_online_means_its_own_server_can_be_reached(self):
    # Before leaving its network, a device set up as someone's asks the server it reports to.
    own = s.Current(device_id='old-device', token='old-token', server='https://aq.example.org/api/dataupload')
    system = FakeSystem(current=own, online_before=True, cloud={('old-device', 'new-token'): 403})
    self.assertEqual(s.attempt(values(), system), s.LOCKED)
    self.assertEqual(system.servers_checked, ['https://aq.example.org/api/dataupload'])
    self.assertFalse(system.tried)

  def test_a_new_device_joins_and_saves(self):
    system = FakeSystem()
    self.assertEqual(s.attempt(values(**{s.SERVER: 'https://www.simpleaq.org/api/dataupload'}), system), s.CONNECTED)
    self.assertEqual(system.saved, {'ssid': 'Home Network', 'password': 'correct horse', 'device_id': 'new-device',
                                    'token': 'new-token', 'server': 'https://www.simpleaq.org/api/dataupload'})

  def test_no_internet_still_saves(self):
    system = FakeSystem(internet=False)
    self.assertEqual(s.attempt(values(), system), s.NO_INTERNET)
    self.assertIsNotNone(system.saved)

  def test_wrong_wifi_saves_nothing(self):
    system = FakeSystem(wifi_ok=False)
    self.assertEqual(s.attempt(values(), system), s.WIFI_FAILED)
    self.assertIsNone(system.saved)

  def test_a_network_it_cannot_see_is_not_found(self):
    # Out of range, on 5 GHz only, or a typo: told apart from a wrong password.
    system = FakeSystem(wifi_ok=False, sees=False)
    self.assertEqual(s.attempt(values(), system), s.WIFI_NOT_FOUND)
    self.assertIn(('sees_wifi', 'Home Network'), system.calls)
    self.assertIsNone(system.saved)

  def test_a_network_that_joins_is_not_looked_for(self):
    system = FakeSystem(sees=False)
    self.assertEqual(s.attempt(values(), system), s.CONNECTED)
    self.assertNotIn('sees_wifi', [c[0] for c in system.calls])

  def test_open_network(self):
    system = FakeSystem()
    self.assertEqual(s.attempt(values(**{s.PASSWORD: None}), system), s.CONNECTED)
    self.assertEqual(system.calls[0], ('try_wifi', 'Home Network', ''))

  def test_refused_values_touch_nothing(self):
    for bad in [{s.SSID: 'a\nb'}, {s.SSID: ''}, {s.SSID: 'x' * 33}, {s.PASSWORD: 'short'}, {s.PASSWORD: 'x' * 64},
                {s.TOKEN: ''}, {s.TOKEN: 'tok\nen'}, {s.SERVER: 'ftp://x'}, {s.SERVER: 'https://x/$(reboot)'},
                {s.DEVICE_ID: 'id\r'}]:
      with self.subTest(bad=bad):
        system = FakeSystem()
        self.assertEqual(s.attempt(values(**bad), system), s.INVALID)
        self.assertEqual(system.calls, [])

  def test_a_64_digit_hex_key_is_a_password(self):
    self.assertEqual(s.attempt(values(**{s.PASSWORD: 'a' * 64}), FakeSystem()), s.CONNECTED)

  def test_keeps_the_device_id_and_server_it_has_when_none_are_sent(self):
    system = FakeSystem(current=OWNED)
    self.assertEqual(s.attempt(values(**{s.DEVICE_ID: None, s.TOKEN: 'old-token'}), system), s.CONNECTED)
    self.assertEqual(system.saved['device_id'], 'old-device')
    self.assertEqual(system.saved['server'], 'https://www.simpleaq.org/api/dataupload')


class OwnershipTest(unittest.TestCase):

  def test_the_same_token_needs_no_check(self):
    system = FakeSystem(current=OWNED)
    self.assertEqual(s.attempt(values(**{s.DEVICE_ID: 'old-device', s.TOKEN: 'old-token'}), system), s.CONNECTED)
    self.assertFalse([c for c in system.calls if c[0] == 'check'])

  def test_a_newer_token_for_the_same_device(self):
    system = FakeSystem(current=OWNED, cloud={('old-device', 'newer-token'): 200})
    self.assertEqual(s.attempt(values(**{s.DEVICE_ID: 'old-device', s.TOKEN: 'newer-token'}), system), s.CONNECTED)

  def test_a_deleted_device_frees_it(self):
    system = FakeSystem(current=OWNED, cloud={('old-device', 'new-token'): 404})
    self.assertEqual(s.attempt(values(), system), s.CONNECTED)
    self.assertEqual(system.saved['device_id'], 'new-device')

  def test_anyone_else_is_locked_out(self):
    system = FakeSystem(current=OWNED, cloud={('old-device', 'new-token'): 403})
    self.assertEqual(s.attempt(values(), system), s.LOCKED)
    self.assertIsNone(system.saved)
    self.assertIn(('forget_tried_wifi',), system.calls)

  def test_an_online_device_asks_before_leaving_its_network(self):
    system = FakeSystem(current=OWNED, cloud={('old-device', 'new-token'): 403}, online_before=True)
    self.assertEqual(s.attempt(values(), system), s.LOCKED)
    self.assertFalse([c for c in system.calls if c[0] == 'try_wifi'])

  def test_an_online_device_lets_its_owner_move_it(self):
    system = FakeSystem(current=OWNED, cloud={('old-device', 'new-token'): 404}, online_before=True)
    self.assertEqual(s.attempt(values(), system), s.CONNECTED)
    self.assertEqual(len([c for c in system.calls if c[0] == 'check']), 1)   # not asked again on the new network

  def test_the_owner_needs_no_check_even_online(self):
    system = FakeSystem(current=OWNED, online_before=True)
    self.assertEqual(s.attempt(values(**{s.DEVICE_ID: 'old-device', s.TOKEN: 'old-token'}), system), s.CONNECTED)
    self.assertFalse([c for c in system.calls if c[0] == 'check'])

  def test_a_valid_token_does_not_move_it_to_another_device(self):
    system = FakeSystem(current=OWNED, cloud={('old-device', 'new-token'): 200})
    self.assertEqual(s.attempt(values(), system), s.LOCKED)

  def test_no_answer_is_a_refusal_after_two_tries(self):
    system = FakeSystem(current=OWNED, cloud={('old-device', 'new-token'): -1})
    self.assertEqual(s.attempt(values(), system), s.LOCKED)
    self.assertEqual(len([c for c in system.calls if c[0] == 'check']), 2)


class SessionTest(unittest.TestCase):

  def setUp(self):
    self.later = []
    self.background = []
    self.system = FakeSystem()
    self.statuses = []
    self.session = s.SetupSession(self.system, lambda seconds, f: self.later.append(f), self.background.append,
                                  on_status=self.statuses.append)

  def run_pending(self):
    for f in self.later:
      f()
    self.later.clear()
    for f in self.background:
      f()
    self.background.clear()

  def test_reports_each_status_change(self):
    self.session.write(s.SSID, b'Home Network')
    self.session.write(s.TOKEN, b'new-token')
    self.assertEqual(self.statuses, [])
    self.run_pending()
    self.assertEqual(self.statuses, [s.CONNECTING, s.CONNECTED])

  def test_starts_once_ssid_and_token_are_written_whatever_the_order(self):
    self.session.write(s.TOKEN, b'new-token')
    self.assertEqual(self.later, [])
    self.session.write(s.SSID, b'Home Network')
    self.assertEqual(len(self.later), 1)
    self.session.write(s.PASSWORD, b'correct horse')   # within the grace period
    self.run_pending()
    self.assertEqual(self.session.read_status(), s.CONNECTED)
    self.assertEqual(self.system.saved['password'], 'correct horse')

  def test_long_values_arrive_in_parts(self):
    self.session.write(s.SSID, b'Home Network')
    self.session.write(s.TOKEN, b'abcdefghij')
    self.session.write(s.TOKEN, b'klmnop', offset=10)
    self.run_pending()
    self.assertEqual(self.system.saved['token'], 'abcdefghijklmnop')

  def test_busy_while_an_attempt_runs(self):
    self.session.write(s.SSID, b'Home Network')
    self.session.write(s.TOKEN, b'new-token')
    self.later.pop()()
    self.assertEqual(self.session.read_status(), s.CONNECTING)
    with self.assertRaises(s.Busy):
      self.session.write(s.SSID, b'Other')
    self.background.pop()()
    self.assertEqual(self.session.read_status(), s.CONNECTED)
    self.session.write(s.SSID, b'Other')   # free again

  def test_a_disconnect_forgets_an_unfinished_request(self):
    self.session.write(s.SSID, b'Home Network')
    self.session.disconnected()
    self.session.write(s.TOKEN, b'new-token')
    self.assertEqual(self.later, [])

  def test_bad_utf8_is_invalid(self):
    self.session.write(s.SSID, b'\xff\xfe')
    self.session.write(s.TOKEN, b'new-token')
    self.run_pending()
    self.assertEqual(self.session.read_status(), s.INVALID)

  def test_an_unexpected_error_ends_the_attempt(self):
    def broken(*a):
      raise RuntimeError('nmcli vanished')
    self.system.try_wifi = broken
    self.session.write(s.SSID, b'Home Network')
    self.session.write(s.TOKEN, b'new-token')
    self.run_pending()
    self.assertEqual(self.session.read_status(), s.FAILED)
    self.session.write(s.SSID, b'Home Network')   # not stuck busy

  def test_values_too_long_are_refused(self):
    with self.assertRaises(ValueError):
      self.session.write(s.TOKEN, b'x' * (s.MAX_VALUE_BYTES + 1))



def fake_sealed(values):
  """A message for fake_opener: the sealed format's header around plain JSON
  (the real encryption is tested in test_ble_seal.py)."""
  body = __import__('json').dumps(values).encode('utf-8')
  return b'\x01' + (3 + len(body)).to_bytes(2, 'big') + body


def fake_opener(message):
  if message[:1] != b'\x01':
    raise ValueError('does not open')
  return __import__('json').loads(message[3:].decode('utf-8'))


class SealedSessionTest(unittest.TestCase):

  def setUp(self):
    self.later = []
    self.background = []
    self.system = FakeSystem()
    self.statuses = []
    self.logged = []
    self.session = s.SetupSession(self.system, lambda seconds, f: self.later.append(f), self.background.append,
                                  log=self.logged.append, on_status=self.statuses.append, opener=fake_opener)

  def run_background(self):
    for f in self.background:
      f()
    self.background.clear()

  def test_a_sealed_message_starts_an_attempt_at_once(self):
    self.session.write_sealed(fake_sealed(dict(GOOD)))
    self.assertEqual(self.later, [])          # no grace period: everything came at once
    self.assertEqual(self.session.read_status(), s.CONNECTING)
    self.run_background()
    self.assertEqual(self.statuses, [s.CONNECTING, s.CONNECTED])
    self.assertEqual(self.system.saved['password'], 'correct horse')
    self.assertEqual(self.system.saved['device_id'], 'new-device')

  def test_a_long_message_arrives_in_parts(self):
    message = fake_sealed(dict(GOOD))
    self.session.write_sealed(message[:2])
    self.session.write_sealed(message[2:20], offset=2)
    self.assertEqual(self.background, [])
    self.session.write_sealed(message[20:], offset=20)
    self.run_background()
    self.assertEqual(self.session.read_status(), s.CONNECTED)

  def test_a_message_that_does_not_open_is_invalid(self):
    self.session.write_sealed(b'\x02\x00\x05xx')
    self.assertEqual(self.session.read_status(), s.INVALID)
    self.assertEqual(self.statuses, [s.INVALID])
    self.assertEqual(self.background, [])
    self.assertTrue(any('could not be opened' in line for line in self.logged))
    self.session.write_sealed(fake_sealed(dict(GOOD)))   # not stuck busy
    self.run_background()
    self.assertEqual(self.session.read_status(), s.CONNECTED)

  def test_a_wifi_network_and_a_token_are_needed(self):
    for missing in (s.SSID, s.TOKEN):
      held = dict(GOOD)
      del held[missing]
      self.session.write_sealed(fake_sealed(held))
      self.assertEqual(self.session.read_status(), s.INVALID, missing)
    self.assertEqual(self.system.calls, [])

  def test_unknown_names_are_left_out(self):
    self.session.write_sealed(fake_sealed(dict(GOOD, extra='x')))
    self.run_background()
    self.assertEqual(self.session.read_status(), s.CONNECTED)

  def test_busy_while_an_attempt_runs(self):
    self.session.write_sealed(fake_sealed(dict(GOOD)))
    with self.assertRaises(s.Busy):
      self.session.write_sealed(fake_sealed(dict(GOOD)))
    self.run_background()
    self.session.write_sealed(fake_sealed(dict(GOOD)))   # free again

  def test_a_disconnect_forgets_part_of_a_message(self):
    message = fake_sealed(dict(GOOD))
    self.session.write_sealed(message[:20])
    self.session.disconnected()
    self.session.write_sealed(message[20:], offset=20)   # its start is gone
    self.assertEqual(self.background, [])
    self.assertEqual(self.statuses, [])                  # dropped, not opened
    self.session.write_sealed(message)                   # sent again whole
    self.run_background()
    self.assertEqual(self.session.read_status(), s.CONNECTED)

  def test_too_long(self):
    with self.assertRaises(ValueError):
      self.session.write_sealed(b'x' * (s.MAX_SEALED_BYTES + 1))

  def test_without_an_opener_there_is_no_sealed_path(self):
    session = s.SetupSession(self.system, lambda seconds, f: None, lambda f: None)
    with self.assertRaises(KeyError):
      session.write_sealed(fake_sealed(dict(GOOD)))


if __name__ == '__main__':
  unittest.main()
