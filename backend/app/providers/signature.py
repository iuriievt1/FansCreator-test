import hashlib
import hmac

SIGNATURE_PREFIX = "sha256="


def sign(secret: str, body: bytes) -> str:
    return hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def is_valid_signature(secret: str, body: bytes, header_value: str | None) -> bool:
    if not header_value:
        return False
    received = header_value.strip().removeprefix(SIGNATURE_PREFIX).lower()
    return hmac.compare_digest(received.encode(), sign(secret, body).encode())
