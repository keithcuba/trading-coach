# Encryption format (envelope v1)

Fill payloads (`fills.payload_enc`) and engine results
(`reports.engine_result_enc`) are stored as **envelopes**. The web app
(`web/lib/crypto.ts`) and the Python worker must read and write the same
bytes. This document is the contract between them. Change it only by adding a
new version byte; never change the meaning of version `0x01`.

## Algorithms

- Payload cipher: **AES-256-GCM**, 12-byte nonce, 16-byte tag.
- Every record gets its own random 32-byte **data key** (DEK).
- The DEK is **wrapped** (encrypted) by a master key-encryption key (KEK).
  The KEK never touches the database. In production it lives in a KMS; in
  development and tests it comes from the `ENCRYPTION_MASTER_KEY` env var.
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
`AAD = envelope[0 : 4 + L]`, i.e. the version byte, the wrapper id, the
length and the wrapped key. Changing any header byte therefore fails
authentication, and a wrapped key cannot be moved onto another ciphertext.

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
- payload GCM authentication fails.

## Python reference (worker)

```python
import os, struct
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

def seal(plaintext: bytes, kek: bytes) -> bytes:
    dek = os.urandom(32)
    wn = os.urandom(12)
    wrapped = wn + AESGCM(kek).encrypt(wn, dek, b"tc-dek-v1")
    header = bytes([0x01, 0x01]) + struct.pack(">H", len(wrapped)) + wrapped
    nonce = os.urandom(12)
    return header + nonce + AESGCM(dek).encrypt(nonce, plaintext, header)

def open_(env: bytes, kek: bytes) -> bytes:
    if len(env) < 4 or env[0] != 0x01 or env[1] != 0x01:
        raise ValueError("unsupported envelope")
    (l,) = struct.unpack(">H", env[2:4])
    if len(env) < 4 + l + 12 + 16:
        raise ValueError("envelope too short")
    header, wrapped = env[: 4 + l], env[4 : 4 + l]
    dek = AESGCM(kek).decrypt(wrapped[:12], wrapped[12:], b"tc-dek-v1")
    if len(dek) != 32:
        raise ValueError("bad data key")
    nonce = env[4 + l : 16 + l]
    return AESGCM(dek).decrypt(nonce, env[16 + l :], header)
```

## Known-answer vectors

`web/lib/crypto.vectors.json` holds fixed inputs (KEK, DEK, wrap nonce,
payload nonce, plaintext) and the exact envelope they must produce, plus
tampered envelopes that must fail to decrypt. Both implementations test
against this file. The vectors were generated with Python's `cryptography`
package (an implementation independent of Node's), and `web/lib/crypto.test.ts`
checks that the TypeScript code reproduces them byte for byte. The keys in the
file are test-only constants; never use them for real data.

Fields of each `valid` vector (hex unless named `_b64`):
`kek_b64`, `dek`, `wrap_nonce`, `nonce`, `plaintext`, `envelope`.
Each `invalid` vector has `kek_b64`, `envelope` and a `reason`.
