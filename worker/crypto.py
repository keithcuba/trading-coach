"""Envelope encryption for fills and engine results (AES-256-GCM).

Each blob is sealed under a 256-bit data key; the data key is wrapped by a
KeyWrapper and stored in the blob, so every blob is self-contained:

    b"CE1" | u16 len(wrapped) | wrapped data key | 12-byte nonce | ciphertext+tag

One Envelope makes one data key and reuses it for every blob it seals (a batch of
fills, one wrap call); readers cache unwrapped keys, so a KMS-backed wrapper costs
one call per batch, not per row. The AAD binds a blob to its use and owner
("fill:<trader id>", "engine_result:<trader id>"), so a blob copied to another
trader's row or column fails to open.

LocalKeyWrapper (AES-256-GCM under a master key from env WORKER_MASTER_KEY) is for
dev and tests. Production should wrap with a KMS key: implement KeyWrapper with the
cloud SDK (wrap = Encrypt, unwrap = Decrypt) — not done yet.
"""

from __future__ import annotations

import base64
import binascii
import os
import struct
from typing import Protocol

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

MAGIC = b"CE1"
NONCE = 12
MASTER_KEY_ENV = "WORKER_MASTER_KEY"


class MasterKeyError(RuntimeError):
    """WORKER_MASTER_KEY is missing or not base64 of 32 bytes."""


class KeyWrapper(Protocol):
    def wrap(self, data_key: bytes) -> bytes: ...

    def unwrap(self, wrapped: bytes) -> bytes: ...


class LocalKeyWrapper:
    """Wraps data keys with AES-256-GCM under a local master key (dev/test only)."""

    _AAD = b"coach-worker data key"

    def __init__(self, master_key: bytes):
        if len(master_key) != 32:
            raise MasterKeyError("the master key must be 32 bytes")
        self._aead = AESGCM(master_key)

    @classmethod
    def from_env(cls) -> LocalKeyWrapper:
        raw = os.environ.get(MASTER_KEY_ENV)
        if not raw:
            raise MasterKeyError(f"{MASTER_KEY_ENV} is not set (base64 of 32 random bytes)")
        try:
            key = base64.b64decode(raw, validate=True)
        except binascii.Error:
            raise MasterKeyError(f"{MASTER_KEY_ENV} is not valid base64") from None
        return cls(key)

    def wrap(self, data_key: bytes) -> bytes:
        nonce = os.urandom(NONCE)
        return nonce + self._aead.encrypt(nonce, data_key, self._AAD)

    def unwrap(self, wrapped: bytes) -> bytes:
        return self._aead.decrypt(wrapped[:NONCE], wrapped[NONCE:], self._AAD)


class Envelope:
    def __init__(self, wrapper: KeyWrapper):
        self._wrapper = wrapper
        self._sealing: tuple[AESGCM, bytes] | None = None  # (data key cipher, wrapped key)
        self._opened: dict[bytes, AESGCM] = {}

    def encrypt(self, plaintext: bytes, aad: bytes) -> bytes:
        if self._sealing is None:
            key = AESGCM.generate_key(bit_length=256)
            self._sealing = (AESGCM(key), self._wrapper.wrap(key))
        aead, wrapped = self._sealing
        nonce = os.urandom(NONCE)
        return MAGIC + struct.pack(">H", len(wrapped)) + wrapped + nonce + aead.encrypt(nonce, plaintext, aad)

    def decrypt(self, blob: bytes, aad: bytes) -> bytes:
        if blob[:3] != MAGIC or len(blob) < 5:
            raise ValueError("not an encrypted payload")
        (n,) = struct.unpack(">H", blob[3:5])
        wrapped = blob[5:5 + n]
        rest = blob[5 + n:]
        aead = self._opened.get(wrapped)
        if aead is None:
            aead = AESGCM(self._wrapper.unwrap(wrapped))
            self._opened[wrapped] = aead
        return aead.decrypt(rest[:NONCE], rest[NONCE:], aad)


def default_envelope() -> Envelope:
    return Envelope(LocalKeyWrapper.from_env())
