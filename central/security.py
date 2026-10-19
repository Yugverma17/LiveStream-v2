"""Passwords, device tokens, API keys, signed session cookies and login throttling.

Standard library only:
  * passwords: scrypt with a random salt per password;
  * device tokens and API keys: 32 random bytes; tokens are stored only as SHA-256
    (they are random, so a fast hash is enough), shown to the admin once;
  * sessions: "<kind>.<subject>.<expiry>.<HMAC-SHA256>", signed with a key generated on
    first start and kept in the state folder (mode 600).
"""

import base64
import hashlib
import hmac
import os
import secrets
import threading
import time

SCRYPT_N, SCRYPT_R, SCRYPT_P = 2 ** 14, 8, 1
MIN_ADMIN_PASSWORD = 12


# ---------------------------------------------------------------------- passwords
def hash_password(password: str) -> str:
    salt = os.urandom(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=SCRYPT_N, r=SCRYPT_R, p=SCRYPT_P)
    return "scrypt${}${}${}${}${}".format(SCRYPT_N, SCRYPT_R, SCRYPT_P,
                                          base64.b64encode(salt).decode(), base64.b64encode(digest).decode())


def verify_password(password: str, stored) -> bool:
    try:
        algo, n, r, p, salt, digest = (stored or "").split("$")
        if algo != "scrypt":
            return False
        got = hashlib.scrypt(password.encode(), salt=base64.b64decode(salt), n=int(n), r=int(r), p=int(p))
        return hmac.compare_digest(got, base64.b64decode(digest))
    except (ValueError, TypeError):
        return False


# ---------------------------------------------------------------------- tokens / keys
def new_device_token() -> str:
    return "agd_" + secrets.token_urlsafe(32)


def new_device_nonce() -> str:
    return secrets.token_hex(16)


def device_token(key: bytes, nonce: str) -> str:
    """A device's token, made again from central's key and the device's stored nonce, so a
    client can re-download their drone PC setup later. Only the token's hash is stored."""
    digest = hmac.new(key, f"agrocast-device:{nonce}".encode(), hashlib.sha256).digest()
    return "agd_" + base64.urlsafe_b64encode(digest).decode().rstrip("=")


def new_pairing_code() -> str:
    """8 digits, easy to type on a remote: 1234-5678. Used once, expires in minutes."""
    n = secrets.randbelow(10 ** 8)
    return f"{n // 10000:04d}-{n % 10000:04d}"


def normalize_pairing_code(code) -> str:
    digits = "".join(ch for ch in str(code or "") if ch.isdigit())
    return f"{digits[:4]}-{digits[4:]}" if len(digits) == 8 else ""


def new_api_key() -> str:
    return "agk_" + secrets.token_urlsafe(32)


def new_publish_password() -> str:
    # goes into an RTMP stream key, so hex only: nothing to escape anywhere
    return secrets.token_hex(20)


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


# ---------------------------------------------------------------------- sessions
def load_or_create_key(path) -> bytes:
    try:
        with open(path, "rb") as f:
            key = f.read()
        if len(key) >= 32:
            return key
    except FileNotFoundError:
        pass
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    key = secrets.token_bytes(32)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(key)
    return key


class SessionSigner:
    def __init__(self, key: bytes, clock=time.time):
        self.key = key
        self.clock = clock

    def _sig(self, msg: str) -> str:
        return hmac.new(self.key, msg.encode(), hashlib.sha256).hexdigest()

    def issue(self, kind: str, subject: str, ttl_s: float) -> str:
        msg = f"{kind}.{_b64(subject)}.{int(self.clock() + ttl_s)}"
        return f"{msg}.{self._sig(msg)}"

    def verify(self, token, kind: str):
        """The subject, or None if the token is missing, forged, expired or of another kind."""
        try:
            got_kind, subject, expiry, sig = (token or "").split(".")
        except ValueError:
            return None
        msg = f"{got_kind}.{subject}.{expiry}"
        if got_kind != kind or not hmac.compare_digest(sig, self._sig(msg)):
            return None
        if int(expiry) < self.clock():
            return None
        return _unb64(subject)


def _b64(s: str) -> str:
    return base64.urlsafe_b64encode(s.encode()).decode().rstrip("=")


def _unb64(s: str) -> str:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4)).decode()


# ---------------------------------------------------------------------- throttling
class LoginThrottle:
    """After `max_failures` wrong passwords for one (ip, username) within `window_s`,
    refuse further tries for `lockout_s`. Slows guessing; never locks out other users."""

    def __init__(self, max_failures=5, window_s=300, lockout_s=300, clock=time.time):
        self.max_failures, self.window_s, self.lockout_s = max_failures, window_s, lockout_s
        self.clock = clock
        self._fails = {}
        self._locked_until = {}
        self._lock = threading.Lock()

    def blocked(self, key) -> bool:
        with self._lock:
            return self._locked_until.get(key, 0) > self.clock()

    def failed(self, key):
        now = self.clock()
        with self._lock:
            recent = [t for t in self._fails.get(key, []) if now - t < self.window_s] + [now]
            self._fails[key] = recent
            if len(recent) >= self.max_failures:
                self._locked_until[key] = now + self.lockout_s
                self._fails[key] = []

    def succeeded(self, key):
        with self._lock:
            self._fails.pop(key, None)
            self._locked_until.pop(key, None)
