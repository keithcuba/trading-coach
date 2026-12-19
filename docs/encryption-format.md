# Encryption format (envelope v1)

Fill and order payloads (`fills.payload_enc`, `orders.payload_enc`) and engine results
(`reports.engine_result_enc`) are stored as **envelopes**. The web app
(`web/lib/crypto.ts`) and the Python worker must read and write the same
bytes. This document is the contract between them. Change it only by adding a
new version byte; never change the meaning of version `0x01`.

## Algorithms

- Payload cipher: **AES-256-GCM**, 12-byte nonce, 16-byte tag.
- Every record gets its own random 32-byte **data key** (DEK).
- The DEK is **wrapped** (encrypted) by a master key-encryption key (KEK).
  The KEK never touches the database. It comes from the
  `ENCRYPTION_MASTER_KEY` env var (a host secret, the same value on the web
  app and the worker) until the reserved KMS wrapper (`0x02`) is built.
- Every envelope is bound to its owner: the associated data ends with the
  **context** `"<table>:<trader_id>"` (see below).
- All nonces and DEKs come from a CSPRNG (`crypto.randomBytes` in Node,
  `os.urandom` / `secrets` in Python). A nonce is never reused with the same
  key; since each DEK encrypts exactly one payload, this holds by
  construction.

## Byte layout

All integers are unsigned big-endian.

| Offset     | Length   | Field                                   |
|------------|----------|-----------------------------------------|
| 0          | 1        | `version` = `0x01`                      |
| 1          | 1        | `wrapper_id` (see below)                |
| 2          | 2        | `L` = length of `wrapped_key` (uint16)  |
| 4          | `L`      | `wrapped_key`                           |
| 4 + L      | 12       | `nonce` for the payload                 |
| 16 + L     | n + 16   | `ciphertext` ‖ `tag` (16-byte GCM tag)  |

`n` is the plaintext length; `n = 0` is allowed. The minimum envelope length
is `4 + L + 12 + 16`.

**Associated data.** The payload is encrypted with

```
AAD = envelope[0 : 4 + L] ‖ UTF-8("<table>:<trader_id>")
```

i.e. the version byte, the wrapper id, the length and the wrapped key,
followed by the **context**: the name of the table that holds the envelope,
a colon, and the owning trader's id.

- `table` is the table name exactly as in the schema (`^[a-z][a-z0-9_]*$`):
  `fills` for `fills.payload_enc`, `orders` for `orders.payload_enc`, `reports` for `reports.engine_result_enc`
  and `reports.report_enc`, `plans` for `plans.plan_enc` and `plans.progress_enc`.
- `trader_id` is the trader's uuid in canonical form: lowercase hex with
  hyphens, 36 characters, exactly as Postgres prints a `uuid`
  (`str(uuid.UUID(...))` in Python). Writers and readers must reject any
  other spelling rather than normalise it.
- The context is **not stored** in the envelope. The reader rebuilds it from
  the row it read (its table and its `trader_id`) and passes it in.

Changing any header byte therefore fails authentication, a wrapped key cannot
be moved onto another ciphertext, and an envelope copied into another table
or another trader's row fails to decrypt. Accepted residual risk: the two
encrypted columns of one `reports` row share a context, and so do all rows of
one trader in one table, so someone with database write access could swap
envelopes *within* one trader's own records of one table. That cannot leak
data across traders.

## Wrapper ids

| `wrapper_id` | Name             | `wrapped_key`                                   |
|--------------|------------------|-------------------------------------------------|
| `0x01`       | `local-aes-gcm`  | see below; `L` = 60                             |
| `0x02`       | `kms` (reserved) | the KMS ciphertext blob, as returned by the KMS |

### `0x01` local-aes-gcm

The KEK is 32 bytes, supplied base64-encoded in `ENCRYPTION_MASTER_KEY`.

```
wrap_nonce  = 12 random bytes
wrapped_key = wrap_nonce ‖ AES-256-GCM-Encrypt(key = KEK,
                                              nonce = wrap_nonce,
                                              plaintext = DEK (32 bytes),
                                              aad = b"tc-dek-v1")
            # = 12 + 32 + 16 = 60 bytes (ciphertext ‖ tag)
```

### `0x02` kms (reserved)

Not implemented yet. The KMS (e.g. AWS KMS `Encrypt` / `Decrypt` with an
encryption context of `{"purpose": "tc-dek-v1"}`) wraps the DEK; its
ciphertext blob is stored verbatim as `wrapped_key`. Readers that do not
support `0x02` must fail closed.

## Decryption rules

A reader must reject (raise, never return partial data) when:

- the envelope is shorter than 4 bytes, or than `4 + L + 12 + 16`;
- `version` is not a version it supports;
- `wrapper_id` is not the id of the key wrapper it was given;
- unwrapping the DEK fails, or the unwrapped DEK is not 32 bytes;
- the context is malformed (table or trader id not in the form above);
- payload GCM authentication fails (wrong key, tampered bytes, or a context
  that differs from the one used to seal).

## Python reference (worker)

```python
import os, re, struct
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

_TABLE = re.compile(r"[a-z][a-z0-9_]*")
_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")

def context(table: str, trader_id: str) -> bytes:
    if not _TABLE.fullmatch(table) or not _UUID.fullmatch(trader_id):
        raise ValueError("bad envelope context")
    return f"{table}:{trader_id}".encode("utf-8")

def seal(plaintext: bytes, kek: bytes, table: str, trader_id: str) -> bytes:
    ctx = context(table, trader_id)
    dek = os.urandom(32)  # one data key per record, never reused
    wn = os.urandom(12)
    wrapped = wn + AESGCM(kek).encrypt(wn, dek, b"tc-dek-v1")
    header = bytes([0x01, 0x01]) + struct.pack(">H", len(wrapped)) + wrapped
    nonce = os.urandom(12)
    return header + nonce + AESGCM(dek).encrypt(nonce, plaintext, header + ctx)

def open_(env: bytes, kek: bytes, table: str, trader_id: str) -> bytes:
    ctx = context(table, trader_id)
    if len(env) < 4 or env[0] != 0x01 or env[1] != 0x01:
        raise ValueError("unsupported envelope")
    (l,) = struct.unpack(">H", env[2:4])
    if len(env) < 4 + l + 12 + 16:
        raise ValueError("envelope too short")
    header, wrapped = env[: 4 + l], env[4 : 4 + l]
    if l != 60:
        raise ValueError("bad wrapped key length")
    dek = AESGCM(kek).decrypt(wrapped[:12], wrapped[12:], b"tc-dek-v1")
    if len(dek) != 32:
        raise ValueError("bad data key")
    nonce = env[4 + l : 16 + l]
    return AESGCM(dek).decrypt(nonce, env[16 + l :], header + ctx)
```

## Key limits and rotation

**Wraps per master key.** The local wrapper encrypts each data key under the
one KEK with a random 96-bit `wrap_nonce`. NIST SP 800-38D (§8.3) caps random
96-bit nonces at **2^32 encryptions per key**, which keeps the chance of a
nonce collision under 2^-32. Every record is one wrap (one DEK per record), so
the budget is about 4.29 billion envelopes written under one KEK, counting
re-encryptions. Data keys themselves encrypt exactly one payload, so the
payload nonces never approach any limit.

- Count: the number of envelopes ever written ≈ rows in `fills` and `orders` plus two per
  `reports` row, plus everything deleted or re-encrypted since the key was
  introduced. Track it as a monotonic counter (or a conservative estimate from
  row counts and deletes).
- Rotate well before the cap: at **2^31 wraps** (half the budget), once a year,
  or at once if the key may have leaked.

**Rotation plan (local wrapper).** The wrapped key is part of the payload's
AAD, so a DEK cannot simply be re-wrapped in place: rotation re-encrypts each
record.

1. Generate a new 32-byte KEK. Deploy web and worker with
   `ENCRYPTION_MASTER_KEY` = the new key and `ENCRYPTION_MASTER_KEY_PREVIOUS` =
   the old one. Writers use only the new key. Readers unwrap with the new key
   and, if that fails authentication, with the previous key (GCM tells them
   apart; no format change is needed).
2. A background job walks every encrypted column (`fills.payload_enc`, `orders.payload_enc`,
   `reports.engine_result_enc`, `reports.report_enc`, `plans.plan_enc`, `plans.progress_enc`), decrypts each envelope
   with its context and writes a fresh envelope (new DEK, new nonces) under the
   new key, in batches, each row in its own short transaction.
3. When a full pass finds nothing under the old key, remove
   `ENCRYPTION_MASTER_KEY_PREVIOUS` and destroy the old key.

The `ENCRYPTION_MASTER_KEY_PREVIOUS` fallback is not implemented yet; it ships
with the first rotation. The longer-term path is the reserved KMS wrapper
(`0x02`), whose ciphertext blob names its key version, so the KMS can rotate
without a re-encryption pass.

## Known-answer vectors

`web/lib/crypto.vectors.json` holds fixed inputs (KEK, DEK, wrap nonce,
payload nonce, plaintext) and the exact envelope they must produce, plus
tampered envelopes that must fail to decrypt. Both implementations test
against this file. The vectors were generated with Python's `cryptography`
package (an implementation independent of Node's), and `web/lib/crypto.test.ts`
checks that the TypeScript code reproduces them byte for byte. The keys in the
file are test-only constants; never use them for real data.

Fields of each `valid` vector (hex unless named `_b64`; `table` and
`trader_id` are plain strings): `kek_b64`, `dek`, `wrap_nonce`, `nonce`,
`table`, `trader_id`, `plaintext`, `envelope`. Each `invalid` vector has
`kek_b64`, `table`, `trader_id`, `envelope` and a `reason`; opening it with
that key and context must fail. Two invalid vectors are byte-identical to a
valid envelope and fail only because the context differs (another trader,
another table).

Regenerate with `python3 web/scripts/gen_crypto_vectors.py` (needs the
`cryptography` package). The script executes the Python reference above, so
the reference is known to run.
