"""Tests for ble_seal.py: python3 -m pytest test_ble_seal.py

test_ble_seal_vector.json is shared with SimpleAQ-Frontend (lib/deviceBle.js),
so a message sealed by the website is known to open here."""

import json
import os
import unittest

from cryptography.hazmat.primitives.asymmetric import ec

import ble_seal

VECTOR = json.load(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'test_ble_seal_vector.json')))


def private_key(jwk):
  d = int.from_bytes(__import__('base64').urlsafe_b64decode(jwk['d'] + '=='), 'big')
  return ec.derive_private_key(d, ec.SECP256R1())


VALUES = {'ssid': 'Home', 'password': 'secret', 'token': 't' * 36, 'device_id': 'd'}


class SealTest(unittest.TestCase):

  def test_a_sealed_message_opens(self):
    keys = ble_seal.KeyPair()
    self.assertEqual(keys.open(ble_seal.seal(keys.public_key(), VALUES)), VALUES)

  def test_the_shared_vector_opens(self):
    device = private_key(VECTOR['device_jwk'])
    self.assertEqual(ble_seal.public_bytes(device.public_key()).hex(), VECTOR['device_public'])
    self.assertEqual(ble_seal.open_with(device, bytes.fromhex(VECTOR['message'])), VECTOR['values'])

  def test_sealing_matches_the_shared_vector(self):
    message = ble_seal.seal(bytes.fromhex(VECTOR['device_public']), VECTOR['values'],
                            private_key=private_key(VECTOR['page_jwk']), nonce=bytes.fromhex(VECTOR['nonce']))
    self.assertEqual(message.hex(), VECTOR['message'])

  def test_each_key_opens_one_message(self):
    keys = ble_seal.KeyPair()
    public = keys.public_key()
    first = ble_seal.seal(public, VALUES)
    second = ble_seal.seal(public, VALUES)
    keys.open(first)
    self.assertNotEqual(keys.public_key(), public)
    with self.assertRaises(ble_seal.Unreadable):
      keys.open(second)

  def test_a_failed_message_also_uses_up_the_key(self):
    keys = ble_seal.KeyPair()
    public = keys.public_key()
    with self.assertRaises(ble_seal.Unreadable):
      keys.open(b'\x01\x00\x05xx')
    self.assertNotEqual(keys.public_key(), public)

  def test_renew(self):
    keys = ble_seal.KeyPair()
    message = ble_seal.seal(keys.public_key(), VALUES)
    keys.renew()
    with self.assertRaises(ble_seal.Unreadable):
      keys.open(message)

  def test_a_changed_message_does_not_open(self):
    keys = ble_seal.KeyPair()
    message = bytearray(ble_seal.seal(keys.public_key(), VALUES))
    message[-1] ^= 1
    with self.assertRaises(ble_seal.Unreadable):
      keys.open(bytes(message))

  def test_malformed_messages(self):
    device = ec.generate_private_key(ec.SECP256R1())
    good = ble_seal.seal(ble_seal.public_bytes(device.public_key()), VALUES)
    bad = {
        'too short': good[:40],
        'too long': good + b'x' * 600,
        'unknown version': b'\x02' + good[1:],
        'length does not match': good[:1] + (len(good) + 1).to_bytes(2, 'big') + good[3:],
        'not a public key': good[:3] + b'\x04' + b'\x00' * 64 + good[68:],
    }
    for why, message in bad.items():
      with self.assertRaises(ble_seal.Unreadable, msg=why):
        ble_seal.open_with(device, message)

  def test_only_an_object_of_strings(self):
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    device = ec.generate_private_key(ec.SECP256R1())
    device_public = ble_seal.public_bytes(device.public_key())
    for plaintext in (b'[1,2]', b'{"ssid":1}', b'not json', b'\xff\xfe'):
      sender = ec.generate_private_key(ec.SECP256R1())
      sender_public = ble_seal.public_bytes(sender.public_key())
      key = ble_seal.derive_key(sender, device_public, device_public, sender_public)
      ciphertext = AESGCM(key).encrypt(b'\x00' * 12, plaintext, None)
      length = 3 + 65 + 12 + len(ciphertext)
      message = b'\x01' + length.to_bytes(2, 'big') + sender_public + b'\x00' * 12 + ciphertext
      with self.assertRaises(ble_seal.Unreadable, msg=plaintext):
        ble_seal.open_with(device, message)

  def test_expected_length(self):
    self.assertIsNone(ble_seal.expected_length(b'\x01\x01'))
    self.assertEqual(ble_seal.expected_length(b'\x01\x01\x0f'), 271)


if __name__ == '__main__':
  unittest.main()
