#!/usr/bin/env bash
# Regenerate the TEST-ONLY TLS files in this directory (see README.md).
#
#   bash tests/tls/generate.sh
#
# The CA private keys are created in a temporary directory and deleted, so the
# committed files can sign nothing new. Requires OpenSSL 1.1.1 or later.
set -euo pipefail
cd "$(dirname "$0")"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
DAYS=18250   # about 50 years: the tests must not start failing on an expiry date

ca() {  # ca <name> <common name>
    openssl req -x509 -newkey rsa:2048 -nodes -sha256 -days "$DAYS" \
        -keyout "$WORK/$1.key" -out "$1.pem" -subj "/O=MiniKV tests/CN=$2" \
        -addext "basicConstraints=critical,CA:TRUE" \
        -addext "keyUsage=critical,keyCertSign,cRLSign" \
        -addext "subjectKeyIdentifier=hash" 2>/dev/null
}

leaf() {  # leaf <name> <ca> <subjectAltName>
    openssl req -new -newkey rsa:2048 -nodes -sha256 -keyout "$1.key" -out "$WORK/$1.csr" \
        -subj "/O=MiniKV tests/CN=$1" 2>/dev/null
    cat > "$WORK/$1.ext" <<CONF
basicConstraints=critical,CA:FALSE
keyUsage=critical,digitalSignature,keyEncipherment
extendedKeyUsage=serverAuth
subjectAltName=$3
subjectKeyIdentifier=hash
authorityKeyIdentifier=keyid,issuer
CONF
    openssl x509 -req -in "$WORK/$1.csr" -CA "$2.pem" -CAkey "$WORK/$2.key" \
        -CAcreateserial -CAserial "$WORK/$2.srl" -days "$DAYS" -sha256 \
        -extfile "$WORK/$1.ext" -out "$1.pem" 2>/dev/null
    chmod 644 "$1.key" "$1.pem"
}

ca ca "MiniKV Test CA (not for production)"
ca untrusted-ca "MiniKV Untrusted Test CA (not for production)"
leaf server ca "DNS:localhost,IP:127.0.0.1,IP:::1"
leaf wrong-host ca "DNS:wrong-host.invalid"
leaf untrusted-server untrusted-ca "DNS:localhost,IP:127.0.0.1,IP:::1"
rm -f untrusted-ca.pem   # only its signature matters; nothing should trust it
# The same key as server.key, encrypted: MiniKV must refuse it without prompting.
openssl pkey -in server.key -aes256 -passout pass:test-only-passphrase -out encrypted.key
chmod 644 encrypted.key
echo "Regenerated test-only certificates in $(pwd)"
