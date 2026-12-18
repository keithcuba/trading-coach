"""Envelope encryption: AES-256-GCM under a data key, the data key wrapped by a
KeyWrapper (a master key from env in dev/test; KMS later)."""

import base64

import pytest
from cryptography.exceptions import InvalidTag

from crypto import Envelope, LocalKeyWrapper, MasterKeyError

SECRET = b'{"account":"QUOKKA-LEDGER-73104","price":"5001.25"}'


def test_round_trip_and_not_plaintext():
    env = Envelope(LocalKeyWrapper(b"m" * 32))
    blob = env.encrypt(SECRET, b"fill:t1")
    assert SECRET not in blob and b"QUOKKA" not in blob and b"5001.25" not in blob
    assert env.decrypt(blob, b"fill:t1") == SECRET


def test_fresh_envelope_with_same_master_key_decrypts():
    blob = Envelope(LocalKeyWrapper(b"m" * 32)).encrypt(SECRET, b"a")
    assert Envelope(LocalKeyWrapper(b"m" * 32)).decrypt(blob, b"a") == SECRET


def test_nonces_differ():
    env = Envelope(LocalKeyWrapper(b"m" * 32))
    assert env.encrypt(SECRET, b"a") != env.encrypt(SECRET, b"a")


def test_wrong_aad_or_key_or_tamper_fails():
    env = Envelope(LocalKeyWrapper(b"m" * 32))
    blob = env.encrypt(SECRET, b"fill:t1")
    with pytest.raises(InvalidTag):
        env.decrypt(blob, b"fill:t2")
    with pytest.raises(InvalidTag):
        Envelope(LocalKeyWrapper(b"n" * 32)).decrypt(blob, b"fill:t1")
    bad = bytearray(blob)
    bad[-1] ^= 1
    with pytest.raises(InvalidTag):
        env.decrypt(bytes(bad), b"fill:t1")


def test_unwrap_is_cached():
    calls = []

    class Counting(LocalKeyWrapper):
        def unwrap(self, wrapped: bytes) -> bytes:
            calls.append(1)
            return super().unwrap(wrapped)

    writer = Envelope(LocalKeyWrapper(b"m" * 32))
    blobs = [writer.encrypt(SECRET, b"a") for _ in range(5)]  # one data key for the batch
    reader = Envelope(Counting(b"m" * 32))
    assert all(reader.decrypt(b, b"a") == SECRET for b in blobs)
    assert len(calls) == 1


def test_master_key_from_env(monkeypatch):
    monkeypatch.setenv("WORKER_MASTER_KEY", base64.b64encode(b"z" * 32).decode())
    assert LocalKeyWrapper.from_env().unwrap(LocalKeyWrapper(b"z" * 32).wrap(b"d" * 32)) == b"d" * 32
    monkeypatch.setenv("WORKER_MASTER_KEY", base64.b64encode(b"short").decode())
    with pytest.raises(MasterKeyError):
        LocalKeyWrapper.from_env()
    monkeypatch.delenv("WORKER_MASTER_KEY")
    with pytest.raises(MasterKeyError):
        LocalKeyWrapper.from_env()
