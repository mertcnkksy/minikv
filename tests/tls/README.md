# Test-only TLS files

**Never use these files outside the MiniKV test suite.** The private keys are public: they are
committed to this repository so that the tests run anywhere without generating certificates.

| File | Purpose |
|------|---------|
| `ca.pem` | Test certificate authority the tests trust |
| `server.pem`, `server.key` | Server certificate for `localhost`, `127.0.0.1` and `::1`, signed by `ca.pem` |
| `wrong-host.pem`, `wrong-host.key` | Signed by `ca.pem` but only for `wrong-host.invalid` (host name mismatch) |
| `untrusted-server.pem`, `untrusted-server.key` | For `localhost`, signed by a CA nobody trusts |
| `encrypted.key` | `server.key` encrypted with the passphrase `test-only-passphrase` (MiniKV refuses encrypted keys) |

The CA private keys were deleted after signing, so these files cannot be used to issue new
certificates. The certificates are valid for about 50 years from 2026-12-01. To regenerate
them (OpenSSL 1.1.1+): `bash tests/tls/generate.sh`.
