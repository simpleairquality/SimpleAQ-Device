"""Opens the settings a phone or computer sends sealed (docs/ble_setup.md).

The settings include the wifi password and the device's token, so they are
encrypted by the sender rather than relying on Bluetooth pairing, which leaves
keys behind on both sides that get out of step (a phone that forgot the device,
or a device that was reflashed) and then makes phones ask to pair, or fail.

The scheme: the device offers a P-256 public key (read from the Key
characteristic).  The sender makes a key pair of its own, derives a shared
secret by ECDH, and from it an AES-256-GCM key with HKDF-SHA256, salted with
both public keys.  It writes one message to the Sealed characteristic:

  version (1 byte, 1) | length of the whole message (2 bytes, big-endian)
  | sender's public key (65 bytes, uncompressed point)
  | nonce (12 bytes) | ciphertext with its 16-byte tag

The plaintext is a UTF-8 JSON object with any of the keys in
ble_setup_session.VALUE_NAMES.  Like Bluetooth's "just works" pairing, this
keeps the settings from anyone listening; it can't prove which device the
sender is talking to, as neither the device nor the sender has a screen to
compare a code on.  Each key pair of the device opens one message: a new one
is made after every message and every disconnection.

Uses the cryptography package (Debian's python3-cryptography on the image).
"""

import json
import os
import threading

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

VERSION = 1
INFO = b'SimpleAQ setup v1'
PUBLIC_KEY_BYTES = 65
NONCE_BYTES = 12
TAG_BYTES = 16
HEADER_BYTES = 3
MIN_MESSAGE_BYTES = HEADER_BYTES + PUBLIC_KEY_BYTES + NONCE_BYTES + TAG_BYTES + 2   # "{}"
MAX_MESSAGE_BYTES = 512   # the most a Bluetooth attribute can hold


class Unreadable(ValueError):
  """A sealed message that can't be opened: malformed, made for another key,
  or changed on the way."""


def expected_length(data):
  """The length a message says it has, once its header has arrived; else None."""
  if len(data) < HEADER_BYTES:
    return None
  return int.from_bytes(data[1:HEADER_BYTES], 'big')


def public_bytes(public_key):
  return public_key.public_bytes(Encoding.X962, PublicFormat.UncompressedPoint)


def derive_key(private_key, peer_public_bytes, device_public, sender_public):
  """The AES key both sides derive.  `device_public` and `sender_public` are
  the encoded public keys, in that order whichever side calls."""
  try:
    peer = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), peer_public_bytes)
  except ValueError as error:
    raise Unreadable('not a P-256 public key') from error
  shared = private_key.exchange(ec.ECDH(), peer)
  return HKDF(algorithm=hashes.SHA256(), length=32, salt=device_public + sender_public,
              info=INFO).derive(shared)


def seal(device_public_bytes, values, private_key=None, nonce=None):
  """What a sender does, for tests (the website does the same in JavaScript)."""
  private_key = private_key or ec.generate_private_key(ec.SECP256R1())
  sender_public = public_bytes(private_key.public_key())
  key = derive_key(private_key, device_public_bytes, device_public_bytes, sender_public)
  nonce = nonce or os.urandom(NONCE_BYTES)
  plaintext = json.dumps(values, separators=(',', ':')).encode('utf-8')   # as JSON.stringify writes it
  ciphertext = AESGCM(key).encrypt(nonce, plaintext, None)
  length = HEADER_BYTES + PUBLIC_KEY_BYTES + NONCE_BYTES + len(ciphertext)
  return bytes([VERSION]) + length.to_bytes(2, 'big') + sender_public + nonce + ciphertext


class KeyPair:
  """The device's current key pair.  Safe to use from several threads."""

  def __init__(self, private_key=None):
    self._lock = threading.Lock()
    self._private = private_key or ec.generate_private_key(ec.SECP256R1())

  def public_key(self):
    """The public key to offer, 65 bytes."""
    with self._lock:
      return public_bytes(self._private.public_key())

  def renew(self):
    """Make a new key pair; messages sealed for the old one no longer open."""
    with self._lock:
      self._private = ec.generate_private_key(ec.SECP256R1())

  def open(self, message):
    """The settings in a sealed message, as a dict of strings.  The key pair
    is renewed whether or not it opens.  Raises Unreadable."""
    with self._lock:
      private = self._private
      self._private = ec.generate_private_key(ec.SECP256R1())
    return open_with(private, message)


def open_with(private_key, message):
  message = bytes(message)
  if len(message) < MIN_MESSAGE_BYTES or len(message) > MAX_MESSAGE_BYTES:
    raise Unreadable('wrong length')
  if message[0] != VERSION:
    raise Unreadable('unknown version {}'.format(message[0]))
  if expected_length(message) != len(message):
    raise Unreadable('length does not match')
  sender_public = message[HEADER_BYTES:HEADER_BYTES + PUBLIC_KEY_BYTES]
  nonce = message[HEADER_BYTES + PUBLIC_KEY_BYTES:HEADER_BYTES + PUBLIC_KEY_BYTES + NONCE_BYTES]
  ciphertext = message[HEADER_BYTES + PUBLIC_KEY_BYTES + NONCE_BYTES:]
  device_public = public_bytes(private_key.public_key())
  key = derive_key(private_key, sender_public, device_public, sender_public)
  try:
    plaintext = AESGCM(key).decrypt(nonce, ciphertext, None)
  except InvalidTag as error:
    raise Unreadable('does not open with this key') from error
  try:
    values = json.loads(plaintext.decode('utf-8'))
  except (UnicodeDecodeError, ValueError) as error:
    raise Unreadable('not UTF-8 JSON') from error
  if not isinstance(values, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in values.items()):
    raise Unreadable('not an object of strings')
  return values
