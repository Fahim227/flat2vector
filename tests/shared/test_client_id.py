from app.shared.http.client_id import hash_client_id
from app.shared.http.client_ip import hash_ip

SECRET = "a" * 32
CLIENT_ID = "abcdefghijklmnopqrstuv"


def test_hash_client_id_is_deterministic_hex() -> None:
    first = hash_client_id(CLIENT_ID, SECRET)
    assert first == hash_client_id(CLIENT_ID, SECRET)
    assert len(first) == 64
    int(first, 16)


def test_hash_client_id_differs_by_secret_and_value() -> None:
    base = hash_client_id(CLIENT_ID, SECRET)
    assert base != hash_client_id(CLIENT_ID, "b" * 32)
    assert base != hash_client_id(CLIENT_ID + "x", SECRET)


def test_hash_client_id_never_equals_the_ip_hash_of_the_same_string() -> None:
    assert hash_client_id(CLIENT_ID, SECRET) != hash_ip(CLIENT_ID, SECRET)


def test_hash_does_not_contain_the_id() -> None:
    assert CLIENT_ID not in hash_client_id(CLIENT_ID, SECRET)
