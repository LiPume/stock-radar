"""Single-user login with short-lived bearer tokens held only by this process."""
from collections import deque
from hashlib import sha256
from secrets import token_urlsafe
from threading import Lock
from time import monotonic

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError


class LoginDenied(Exception):
    def __init__(self, status: int, message: str):
        self.status = status
        super().__init__(message)


class Auth:
    ttl = 3600
    window = 300

    def __init__(self, password_hash: str, fund_password_hash: str = ""):
        self.password_hash = password_hash
        self.fund_password_hash = fund_password_hash
        self.attempts: deque[tuple[float, str]] = deque()
        self.tokens: dict[bytes, float] = {}
        self.token_roles: dict[bytes, str] = {}
        self.lock = Lock()
        self.hasher = PasswordHasher()

    def has_separate_fund_password(self) -> bool:
        return self.fund_password_hash.startswith("$argon2id$")

    def _match_role(self, password: str) -> str:
        has_stock = self.password_hash.startswith("$argon2id$")
        has_fund = self.has_separate_fund_password()
        if not has_stock and not has_fund:
            raise LoginDenied(503, "请先在后端初始化管理员密码")
        candidates: list[tuple[str, str]] = []
        if has_stock:
            candidates.append(("stock", self.password_hash))
        if has_fund:
            candidates.append(("fund", self.fund_password_hash))
        invalid_config = False
        for role, stored in candidates:
            try:
                self.hasher.verify(stored, password)
                return role
            except InvalidHashError:
                invalid_config = True
            except VerificationError:
                continue
        if invalid_config:
            raise LoginDenied(503, "管理员密码配置无效") from None
        raise LoginDenied(401, "密码错误") from None

    def login_with_role(self, password: str, client: str) -> tuple[str, str]:
        if not self.password_hash.startswith("$argon2id$") and not self.has_separate_fund_password():
            raise LoginDenied(503, "请先在后端初始化管理员密码")
        # Reserve a slot before Argon2 runs to bound parallel verification work.
        with self.lock:
            now = monotonic()
            while self.attempts and self.attempts[0][0] <= now - self.window:
                self.attempts.popleft()
            if len(self.attempts) >= 25 or sum(ip == client for _, ip in self.attempts) >= 5:
                raise LoginDenied(429, "登录尝试过多，请在五分钟后重试")
            attempt = (now, client)
            self.attempts.append(attempt)
        role = self._match_role(password)
        token = token_urlsafe(32)
        with self.lock:
            if attempt in self.attempts:
                self.attempts.remove(attempt)
            now_after = monotonic()
            self.tokens = {key: expiry for key, expiry in self.tokens.items() if expiry > now_after}
            self.token_roles = {key: r for key, r in self.token_roles.items() if key in self.tokens}
            digest = self.digest(token)
            self.tokens[digest] = now_after + self.ttl
            self.token_roles[digest] = role
        return token, role

    def login(self, password: str, client: str) -> str:
        token, _role = self.login_with_role(password, client)
        return token

    @staticmethod
    def digest(token: str) -> bytes:
        return sha256(token.encode()).digest()

    def role_of(self, token: str) -> str | None:
        digest = self.digest(token)
        with self.lock:
            if self.tokens.get(digest, 0) > monotonic():
                return self.token_roles.get(digest, "stock")
            return None

    def valid(self, token: str) -> bool:
        return self.role_of(token) is not None

    def revoke(self, token: str) -> None:
        digest = self.digest(token)
        with self.lock:
            self.tokens.pop(digest, None)
            self.token_roles.pop(digest, None)
