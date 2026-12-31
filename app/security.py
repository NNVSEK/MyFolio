"""Recovery codes and authenticator codes (TOTP, RFC 6238)."""
import base64
import hashlib
import hmac
import re
import secrets
import struct
import time
from urllib.parse import quote

ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"  # no 0/O, 1/I/L


def new_recovery_code():
    """About 118 bits, so a fast hash is enough to store it safely."""
    raw = "".join(secrets.choice(ALPHABET) for _ in range(24))
    return "-".join(raw[i:i + 4] for i in range(0, 24, 4))


def recovery_hash(code):
    return hashlib.sha256(re.sub(r"[^A-Z0-9]", "", (code or "").upper()).encode()).hexdigest()


def new_totp_secret():
    return base64.b32encode(secrets.token_bytes(20)).decode()


def totp(secret, step):
    digest = hmac.new(base64.b32decode(secret), struct.pack(">Q", step), hashlib.sha1).digest()
    at = digest[-1] & 15
    return f"{(struct.unpack('>I', digest[at:at + 4])[0] & 0x7FFFFFFF) % 1_000_000:06d}"


def check_totp(secret, code, last_step=0):
    """Returns the matching time step, or None. A step already used is refused."""
    code = re.sub(r"\s", "", code or "")
    now = int(time.time() // 30)
    for step in (now, now - 1, now + 1):
        if step > last_step and hmac.compare_digest(totp(secret, step).encode(), code.encode()):
            return step
    return None


def totp_uri(secret, user):
    return f"otpauth://totp/MyFolio:{quote(user)}?secret={secret}&issuer=MyFolio"
