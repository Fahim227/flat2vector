import secrets
import string

_ALPHABET = string.digits + string.ascii_uppercase + string.ascii_lowercase
_SUFFIX_LENGTH = 22


def new_id(prefix: str) -> str:
    """``<prefix>_`` followed by 22 base62 characters, e.g. ``new_id("req")``."""
    return f"{prefix}_" + "".join(secrets.choice(_ALPHABET) for _ in range(_SUFFIX_LENGTH))


class RandomIds:
    def new(self, prefix: str) -> str:
        return new_id(prefix)
