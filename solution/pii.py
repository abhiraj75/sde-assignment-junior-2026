"""PII at rest: keyed hash for matching, encryption for recovery."""
from __future__ import annotations

import base64
import hashlib
import hmac
import os
import sys
from functools import cache

from cryptography.fernet import Fernet

DEV_SECRET = "au-dev-secret-not-for-production"


@cache  # derive both keys once, from AU_SECRET
def _keys() -> tuple[bytes, Fernet]:
    secret = os.environ.get("AU_SECRET")
    if not secret:
        print("warning: AU_SECRET not set, using the dev secret", file=sys.stderr)
        secret = DEV_SECRET
    hmac_key = hashlib.sha256(b"hmac:" + secret.encode()).digest()
    fernet_key = base64.urlsafe_b64encode(hashlib.sha256(b"fernet:" + secret.encode()).digest())
    return hmac_key, Fernet(fernet_key)


def phone_hash(phone: str) -> str:
    """Keyed hash of the phone: matches leads, can't be reversed."""
    return hmac.new(_keys()[0], phone.encode(), hashlib.sha256).hexdigest()


def encrypt(value: str) -> bytes:
    return _keys()[1].encrypt(value.encode())


def decrypt(token: bytes) -> str:
    return _keys()[1].decrypt(token).decode()
