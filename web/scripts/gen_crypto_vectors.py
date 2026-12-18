"""Regenerate web/lib/crypto.vectors.json from the Python reference in
docs/encryption-format.md, using the `cryptography` package (independent of
Node's crypto). Usage: python3 web/scripts/gen_crypto_vectors.py
"""
import base64
import json
import re
import struct
from pathlib import Path

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

ROOT = Path(__file__).resolve().parents[2]
doc = (ROOT / "docs" / "encryption-format.md").read_text()
ref: dict = {}
exec(re.search(r"```python\n(.*?)```", doc, re.S).group(1), ref)

kek = bytes(range(32))
kek_b64 = base64.b64encode(kek).decode()
T1 = "3f2b8c1e-7d4a-4b6e-9a01-5c8d2e7f6a10"
T2 = "a1b2c3d4-e5f6-4789-8abc-def012345678"

# The reference itself round-trips and refuses the wrong context.
assert ref["open_"](ref["seal"](b"hello", kek, "fills", T1), kek, "fills", T1) == b"hello"


def seal_fixed(pt, dek, wn, nonce, table, trader_id):
    wrapped = wn + AESGCM(kek).encrypt(wn, dek, b"tc-dek-v1")
    header = bytes([1, 1]) + struct.pack(">H", len(wrapped)) + wrapped
    return header + nonce + AESGCM(dek).encrypt(nonce, pt, header + ref["context"](table, trader_id))


fill = {"account": "TEST-0001", "symbol": "MESH6", "side": "buy", "qty": 1, "price": "5012.25",
        "ts": "2026-03-02T09:31:07-05:00"}
cases = [
    ("empty plaintext", b"", bytes(0xA0 + i % 16 for i in range(32)), bytes(range(0x10, 0x1C)),
     bytes(range(0x20, 0x2C)), "fills", T1),
    ("fill payload json", json.dumps(fill, separators=(",", ":")).encode(), bytes(range(0x40, 0x60)),
     bytes(range(0x60, 0x6C)), bytes(range(0x70, 0x7C)), "fills", T1),
    ("multi-byte utf-8 report", "Not investment advice — 1R ≈ $17.50 ✓".encode(), bytes(range(0x80, 0xA0)),
     bytes([0xFF] * 12), bytes([0x00] * 11 + [0x01]), "reports", T2),
]
valid = []
for name, pt, dek, wn, nonce, table, trader in cases:
    env = seal_fixed(pt, dek, wn, nonce, table, trader)
    assert ref["open_"](env, kek, table, trader) == pt
    valid.append(dict(name=name, kek_b64=kek_b64, dek=dek.hex(), wrap_nonce=wn.hex(), nonce=nonce.hex(),
                      table=table, trader_id=trader, plaintext=pt.hex(), envelope=env.hex()))

base = bytes.fromhex(valid[1]["envelope"])
L = 60


def flip(b, i):
    b = bytearray(b)
    b[i] ^= 1
    return bytes(b)


other_kek = base64.b64encode(bytes(range(1, 33))).decode()
invalid = [
    ("tag byte flipped", flip(base, len(base) - 1), kek_b64, "fills", T1),
    ("ciphertext byte flipped", flip(base, 16 + L), kek_b64, "fills", T1),
    ("payload nonce byte flipped", flip(base, 4 + L), kek_b64, "fills", T1),
    ("wrapped key byte flipped", flip(base, 4 + 20), kek_b64, "fills", T1),
    ("unknown version", bytes([2]) + base[1:], kek_b64, "fills", T1),
    ("unknown wrapper id", base[:1] + bytes([0x7F]) + base[2:], kek_b64, "fills", T1),
    ("length field changed", base[:2] + struct.pack(">H", 59) + base[4:], kek_b64, "fills", T1),
    ("truncated", base[: 4 + L + 12 + 15], kek_b64, "fills", T1),
    ("wrong master key", base, other_kek, "fills", T1),
    ("context: another trader", base, kek_b64, "fills", T2),
    ("context: another table", base, kek_b64, "reports", T1),
    ("context: trader id not lowercase", base, kek_b64, "fills", T1.upper()),
]
inv = []
for reason, env, k, table, trader in invalid:
    try:
        ref["open_"](env, base64.b64decode(k), table, trader)
    except Exception:
        pass
    else:
        raise SystemExit("should fail: " + reason)
    inv.append(dict(reason=reason, kek_b64=k, table=table, trader_id=trader, envelope=env.hex()))

out = dict(format="tc envelope v1 with context AAD, see docs/encryption-format.md",
           warning="Test-only keys. Never use for real data.", valid=valid, invalid=inv)
(ROOT / "web" / "lib" / "crypto.vectors.json").write_text(json.dumps(out, indent=2) + "\n")
print(f"wrote {len(valid)} valid and {len(inv)} invalid vectors")
