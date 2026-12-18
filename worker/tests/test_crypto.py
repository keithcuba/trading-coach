"""Envelope v1 (docs/encryption-format.md), byte for byte against the shared
known-answer vectors in web/lib/crypto.vectors.json, and the keyed fill
fingerprint (docs/worker-contract.md)."""

import base64
import json
from pathlib import Path

import pytest

from crypto import (
    Envelope,
    EnvelopeError,
    FingerprintKeyError,
    LocalKeyWrapper,
    MasterKeyError,
    fingerprint_key_from_env,
    keyed_fingerprint,
)

VECTORS = json.loads((Path(__file__).resolve().parents[2] / "web" / "lib" / "crypto.vectors.json").read_text())
TRADER = "3f2b8c1e-7d4a-4b6e-9a01-5c8d2e7f6a10"
OTHER = "a1b2c3d4-e5f6-4789-8abc-def012345678"
SECRET = b'{"account":"QUOKKA-LEDGER-73104","price":"5001.25"}'


def _fixed(*chunks: bytes):
    """A random source that hands out the given bytes in order (dek, wrap nonce, nonce)."""
    queue = list(chunks)

    def rnd(n: int) -> bytes:
        out = queue.pop(0)
        assert len(out) == n
        return out
    return rnd


def _env(kek: bytes = b"m" * 32) -> Envelope:
    return Envelope(LocalKeyWrapper(kek))


@pytest.mark.parametrize("v", VECTORS["valid"], ids=lambda v: v["name"])
def test_valid_vectors_seal_byte_for_byte_and_open(v):
    kek = base64.b64decode(v["kek_b64"])
    rnd = _fixed(bytes.fromhex(v["dek"]), bytes.fromhex(v["wrap_nonce"]), bytes.fromhex(v["nonce"]))
    env = Envelope(LocalKeyWrapper(kek, random=rnd), random=rnd)
    sealed = env.seal(bytes.fromhex(v["plaintext"]), v["table"], v["trader_id"])
    assert sealed.hex() == v["envelope"]
    assert _env(kek).open(bytes.fromhex(v["envelope"]), v["table"], v["trader_id"]) == bytes.fromhex(v["plaintext"])


@pytest.mark.parametrize("v", VECTORS["invalid"], ids=lambda v: v["reason"])
def test_invalid_vectors_are_rejected(v):
    kek = base64.b64decode(v["kek_b64"])
    with pytest.raises(EnvelopeError):
        _env(kek).open(bytes.fromhex(v["envelope"]), v["table"], v["trader_id"])


def test_round_trip_not_plaintext_and_one_data_key_per_record():
    env = _env()
    a = env.seal(SECRET, "fills", TRADER)
    b = env.seal(SECRET, "fills", TRADER)
    assert SECRET not in a and b"QUOKKA" not in a and b"5001.25" not in a
    assert env.open(a, "fills", TRADER) == SECRET
    # header = version, wrapper id, L, wrapped key: a fresh wrapped DEK per record
    assert a[:2] == b"\x01\x01" and a[2:4] == b"\x00\x3c"
    assert a[4:64] != b[4:64]


def test_context_binds_table_and_trader():
    env = _env()
    blob = env.seal(SECRET, "fills", TRADER)
    with pytest.raises(EnvelopeError):
        env.open(blob, "fills", OTHER)
    with pytest.raises(EnvelopeError):
        env.open(blob, "reports", TRADER)


@pytest.mark.parametrize("table,trader", [
    ("Fills", TRADER), ("fills;x", TRADER), ("", TRADER),
    ("fills", TRADER.upper()), ("fills", TRADER.replace("-", "")), ("fills", "{" + TRADER + "}"),
])
def test_malformed_context_is_refused_on_both_sides(table, trader):
    env = _env()
    with pytest.raises(EnvelopeError):
        env.seal(SECRET, table, trader)
    blob = env.seal(SECRET, "fills", TRADER)
    with pytest.raises(EnvelopeError):
        env.open(blob, table, trader)


def test_short_and_garbage_envelopes_fail_closed():
    env = _env()
    for bad in (b"", b"\x01", b"\x01\x01\x00", b"\x01\x01\x00\x3c" + b"\x00" * 60, b"CE1" + b"\x00" * 100):
        with pytest.raises(EnvelopeError):
            env.open(bad, "fills", TRADER)


def test_master_key_from_env(monkeypatch):
    monkeypatch.setenv("ENCRYPTION_MASTER_KEY", base64.b64encode(b"z" * 32).decode())
    blob = Envelope(LocalKeyWrapper.from_env()).seal(SECRET, "fills", TRADER)
    assert _env(b"z" * 32).open(blob, "fills", TRADER) == SECRET
    for bad in (base64.b64encode(b"short").decode(), "not base64!!"):
        monkeypatch.setenv("ENCRYPTION_MASTER_KEY", bad)
        with pytest.raises(MasterKeyError):
            LocalKeyWrapper.from_env()
    monkeypatch.delenv("ENCRYPTION_MASTER_KEY")
    with pytest.raises(MasterKeyError):
        LocalKeyWrapper.from_env()


def test_old_env_name_is_not_read(monkeypatch):
    monkeypatch.delenv("ENCRYPTION_MASTER_KEY", raising=False)
    monkeypatch.setenv("WORKER_MASTER_KEY", base64.b64encode(b"z" * 32).decode())
    with pytest.raises(MasterKeyError):
        LocalKeyWrapper.from_env()


# --- fills.fingerprint ---------------------------------------------------------

def test_keyed_fingerprint_known_answer():
    # docs/worker-contract.md and web/lib/fingerprint.test.ts
    key = bytes(range(32))
    msg = "9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08"
    assert keyed_fingerprint(msg, key) == "899b80d4f5dd4f7e0febf0715dc7716176c274cf655704989002030cd3ea01cb"


def test_fingerprint_key_from_env(monkeypatch):
    monkeypatch.setenv("FINGERPRINT_KEY", base64.b64encode(bytes(range(32))).decode())
    assert fingerprint_key_from_env() == bytes(range(32))
    monkeypatch.setenv("FINGERPRINT_KEY", base64.b64encode(b"x" * 16).decode())
    with pytest.raises(FingerprintKeyError):
        fingerprint_key_from_env()
    monkeypatch.delenv("FINGERPRINT_KEY")
    with pytest.raises(FingerprintKeyError):
        fingerprint_key_from_env()
