from app.providers.signature import is_valid_signature, sign

SECRET = "callback-secret"
BODY = b'{"media_id": "m-1", "frames": []}'


def test_signature_over_the_raw_body_is_accepted() -> None:
    assert is_valid_signature(SECRET, BODY, sign(SECRET, BODY))
    assert is_valid_signature(SECRET, BODY, f"sha256={sign(SECRET, BODY)}")


def test_missing_wrong_or_tampered_signatures_are_rejected() -> None:
    assert not is_valid_signature(SECRET, BODY, None)
    assert not is_valid_signature(SECRET, BODY, "")
    assert not is_valid_signature(SECRET, BODY, sign("another-secret", BODY))
    assert not is_valid_signature(SECRET, BODY + b" ", sign(SECRET, BODY))
    assert not is_valid_signature(SECRET, BODY, "é" * 64)
