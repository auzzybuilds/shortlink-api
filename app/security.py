import hashlib
import re
import secrets
import uuid

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

# OWASP-recommended minimum Argon2id settings: 19 MiB memory, 2 iterations, 1 lane.
_password_hasher = PasswordHasher(time_cost=2, memory_cost=19456, parallelism=1)
_DUMMY_HASH = _password_hasher.hash("dummy-password-that-is-never-used")

SLUG_ALPHABET = "abcdefghijkmnpqrstuvwxyz23456789"
SLUG_PATTERN = re.compile(r"^[a-z0-9][a-z0-9-]{0,30}[a-z0-9]$")
RESERVED_SLUGS = frozenset(
    {"api", "docs", "redoc", "healthz", "readyz", "openapi.json", "favicon.ico", "metrics"}
)


def new_id() -> uuid.UUID:
    return uuid.uuid4()


def hash_password(password: str) -> str:
    return _password_hasher.hash(password)


def verify_password(password: str, password_hash: str | None) -> bool:
    """Verify a password. Missing users still pay the Argon2 cost."""
    candidate_hash = password_hash or _DUMMY_HASH
    try:
        return _password_hasher.verify(candidate_hash, password) and password_hash is not None
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def password_needs_rehash(password_hash: str) -> bool:
    try:
        return _password_hasher.check_needs_rehash(password_hash)
    except InvalidHashError:
        return False


def generate_token() -> str:
    return f"slk_{secrets.token_urlsafe(32)}"


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def generate_slug(length: int = 7) -> str:
    return "".join(secrets.choice(SLUG_ALPHABET) for _ in range(length))
