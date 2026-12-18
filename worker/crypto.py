"""Envelope v1 (docs/encryption-format.md) and the keyed fill fingerprint.

Byte layout (integers big-endian):

    0x01 version | wrapper_id | u16 L | wrapped_key (L bytes) | 12-byte nonce | ciphertext || 16-byte tag

Every record gets its own random 32-byte data key (DEK), which encrypts exactly
one payload with AES-256-GCM under

    AAD = envelope[0 : 4 + L] || UTF-8("<table>:<trader_id>")

so the header and wrapped key are authenticated, and an envelope copied into
another table or another trader's row fails to open. The context is not stored:
the reader rebuilds it from the row it read.

LocalKeyWrapper (wrapper_id 0x01) wraps the DEK with AES-256-GCM under the
master key from env ENCRYPTION_MASTER_KEY (base64 of 32 bytes; the same value
as the web app): wrapped = wrap_nonce || GCM(KEK, wrap_nonce, DEK, aad=b"tc-dek-v1"),
60 bytes. The KMS wrapper (0x02) is reserved and not implemented.

Tested byte for byte against web/lib/crypto.vectors.json.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import os
import re
import struct
import uuid
from collections.abc import Callable
from typing import Protocol

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

VERSION = 0x01
NONCE = 12
TAG = 16
DEK_LEN = 32
DEK_AAD = b"tc-dek-v1"
MASTER_KEY_ENV = "ENCRYPTION_MASTER_KEY"
FINGERPRINT_KEY_ENV = "FINGERPRINT_KEY"

_TABLE = re.compile(r"[a-z][a-z0-9_]*")
_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")

Random = Callable[[int], bytes]


class EnvelopeError(ValueError):
    """An envelope that can't be sealed or opened as given (never partial data)."""


class MasterKeyError(RuntimeError):
    """ENCRYPTION_MASTER_KEY is missing or not base64 of 32 bytes."""


class FingerprintKeyError(RuntimeError):
    """FINGERPRINT_KEY is missing or not base64 of 32 bytes."""


def _key_from_env(name: str, error: type[Exception]) -> bytes:
    raw = os.environ.get(name)
    if not raw:
        raise error(f"{name} is not set (base64 of 32 random bytes)")
    try:
        key = base64.b64decode(raw, validate=True)
    except binascii.Error:
        raise error(f"{name} is not valid base64") from None
    if len(key) != 32:
        raise error(f"{name} must decode to 32 bytes")
    return key


def context(table: str, trader_id: str | uuid.UUID) -> bytes:
    """UTF-8 "<table>:<trader_id>"; refuses any spelling but the canonical one."""
    if isinstance(trader_id, uuid.UUID):
        trader_id = str(trader_id)
    if not isinstance(table, str) or not isinstance(trader_id, str) \
            or not _TABLE.fullmatch(table) or not _UUID.fullmatch(trader_id):
        raise EnvelopeError("bad envelope context")
    return f"{table}:{trader_id}".encode("utf-8")


class KeyWrapper(Protocol):
    wrapper_id: int

    def wrap(self, dek: bytes) -> bytes: ...

    def unwrap(self, wrapped: bytes) -> bytes: ...


class LocalKeyWrapper:
    """wrapper_id 0x01, local-aes-gcm: the DEK sealed under the master key."""

    wrapper_id = 0x01
    WRAPPED_LEN = NONCE + DEK_LEN + TAG  # 60

    def __init__(self, kek: bytes, random: Random = os.urandom):
        if len(kek) != 32:
            raise MasterKeyError("the master key must be 32 bytes")
        self._aead = AESGCM(kek)
        self._random = random

    @classmethod
    def from_env(cls) -> LocalKeyWrapper:
        return cls(_key_from_env(MASTER_KEY_ENV, MasterKeyError))

    def wrap(self, dek: bytes) -> bytes:
        wn = self._random(NONCE)
        return wn + self._aead.encrypt(wn, dek, DEK_AAD)

    def unwrap(self, wrapped: bytes) -> bytes:
        if len(wrapped) != self.WRAPPED_LEN:
            raise EnvelopeError("bad wrapped key length")
        try:
            return self._aead.decrypt(wrapped[:NONCE], wrapped[NONCE:], DEK_AAD)
        except InvalidTag:
            raise EnvelopeError("data key unwrap failed") from None


class Envelope:
    """Seal and open envelope v1 records with one key wrapper."""

    def __init__(self, wrapper: KeyWrapper, random: Random = os.urandom):
        self._wrapper = wrapper
        self._random = random

    def seal(self, plaintext: bytes, table: str, trader_id: str | uuid.UUID) -> bytes:
        ctx = context(table, trader_id)
        dek = self._random(DEK_LEN)  # one data key per record, never reused
        wrapped = self._wrapper.wrap(dek)
        header = bytes([VERSION, self._wrapper.wrapper_id]) + struct.pack(">H", len(wrapped)) + wrapped
        nonce = self._random(NONCE)
        return header + nonce + AESGCM(dek).encrypt(nonce, plaintext, header + ctx)

    def open(self, env: bytes, table: str, trader_id: str | uuid.UUID) -> bytes:
        ctx = context(table, trader_id)
        env = bytes(env)
        if len(env) < 4:
            raise EnvelopeError("envelope too short")
        if env[0] != VERSION:
            raise EnvelopeError("unsupported envelope version")
        if env[1] != self._wrapper.wrapper_id:
            raise EnvelopeError("envelope uses another key wrapper")
        (n,) = struct.unpack(">H", env[2:4])
        if len(env) < 4 + n + NONCE + TAG:
            raise EnvelopeError("envelope too short")
        header, wrapped = env[: 4 + n], env[4: 4 + n]
        dek = self._wrapper.unwrap(wrapped)
        if len(dek) != DEK_LEN:
            raise EnvelopeError("bad data key")
        nonce = env[4 + n: 4 + n + NONCE]
        try:
            return AESGCM(dek).decrypt(nonce, env[4 + n + NONCE:], header + ctx)
        except InvalidTag:
            raise EnvelopeError("envelope authentication failed") from None


def default_envelope() -> Envelope:
    return Envelope(LocalKeyWrapper.from_env())


# --- fills.fingerprint ---------------------------------------------------------

def fingerprint_key_from_env() -> bytes:
    return _key_from_env(FINGERPRINT_KEY_ENV, FingerprintKeyError)


def keyed_fingerprint(engine_fingerprint: str, key: bytes) -> str:
    """Lowercase hex HMAC-SHA256(key, UTF-8 of coach_engine.ingest.fill_fingerprint(fill))."""
    if len(key) != 32:
        raise FingerprintKeyError("the fingerprint key must be 32 bytes")
    return hmac.new(key, engine_fingerprint.encode("utf-8"), hashlib.sha256).hexdigest()
