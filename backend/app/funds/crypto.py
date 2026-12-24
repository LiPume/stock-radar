"""Zero-dependency authenticated encryption (SHA-256 CTR + HMAC-SHA256) for user notification secrets.

Encrypts per-user Server酱 SendKeys at rest in `fund_radar.db` without adding external dependencies.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import os
from pathlib import Path
import secrets

PREFIX = "enc:v1:"


def _derive_subkeys(master: bytes) -> tuple[bytes, bytes]:
    enc_key = hmac.new(master, b"fund-radar:enc:v1", hashlib.sha256).digest()
    mac_key = hmac.new(master, b"fund-radar:mac:v1", hashlib.sha256).digest()
    return enc_key, mac_key


def _keystream(enc_key: bytes, nonce: bytes, length: int) -> bytes:
    chunks = []
    counter = 0
    total = 0
    while total < length:
        block = hmac.new(enc_key, nonce + counter.to_bytes(4, "big"), hashlib.sha256).digest()
        chunks.append(block)
        total += len(block)
        counter += 1
    return b"".join(chunks)[:length]


def resolve_master_key(db_file: str | None = None) -> bytes:
    """Resolve a stable 32-byte master key from FUND_SECRET_KEY or a 0600 sidecar key file."""
    env_secret = os.getenv("FUND_SECRET_KEY", "").strip()
    if env_secret:
        return hashlib.sha256(env_secret.encode("utf-8")).digest()
    if db_file and db_file != ":memory:":
        key_path = Path(db_file).parent / ".fund_secret.key"
        try:
            if key_path.is_file():
                raw = key_path.read_text(encoding="utf-8").strip()
                if len(raw) >= 32:
                    return hashlib.sha256(raw.encode("utf-8")).digest()
            key_path.parent.mkdir(parents=True, exist_ok=True)
            generated = secrets.token_urlsafe(48)
            key_path.write_text(generated + "\n", encoding="utf-8")
            key_path.chmod(0o600)
            return hashlib.sha256(generated.encode("utf-8")).digest()
        except OSError:
            pass
    # Fallback for ephemeral in-memory test databases.
    return hashlib.sha256(b"fund-radar-ephemeral-memory-key").digest()


def encrypt_secret(plaintext: str, master: bytes) -> str:
    value = (plaintext or "").strip()
    if not value:
        return ""
    enc_key, mac_key = _derive_subkeys(master)
    nonce = secrets.token_bytes(16)
    raw = value.encode("utf-8")
    stream = _keystream(enc_key, nonce, len(raw))
    ciphertext = bytes(a ^ b for a, b in zip(raw, stream))
    tag = hmac.new(mac_key, nonce + ciphertext, hashlib.sha256).digest()
    token = base64.urlsafe_b64encode(nonce + ciphertext + tag).decode("ascii")
    return PREFIX + token


def decrypt_secret(stored: str | None, master: bytes) -> str:
    if not stored:
        return ""
    text = stored.strip()
    if not text:
        return ""
    if not text.startswith(PREFIX):
        return text
    try:
        blob = base64.urlsafe_b64decode(text[len(PREFIX) :].encode("ascii"))
    except (ValueError, UnicodeError):
        return ""
    if len(blob) < 48:
        return ""
    nonce, ciphertext, tag = blob[:16], blob[16:-32], blob[-32:]
    enc_key, mac_key = _derive_subkeys(master)
    expected = hmac.new(mac_key, nonce + ciphertext, hashlib.sha256).digest()
    if not hmac.compare_digest(tag, expected):
        return ""
    stream = _keystream(enc_key, nonce, len(ciphertext))
    try:
        return bytes(a ^ b for a, b in zip(ciphertext, stream)).decode("utf-8")
    except UnicodeDecodeError:
        return ""


def mask_secret(plaintext: str | None) -> str:
    raw = (plaintext or "").strip()
    if not raw:
        return ""
    if len(raw) <= 8:
        return raw[:2] + "***" + raw[-2:]
    return raw[:4] + "***" + raw[-4:]


def mask_phone(phone: str | None) -> str:
    raw = (phone or "").strip()
    if len(raw) == 11 and raw.isdigit():
        return f"{raw[:3]}****{raw[-4:]}"
    return raw or "未绑定"
