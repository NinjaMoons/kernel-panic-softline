from hashlib import sha256
from hmac import compare_digest
import os
import re
from secrets import token_urlsafe
from threading import Lock
from time import monotonic
from typing import Literal

from fastapi import HTTPException, Request, Response


AccessMode = Literal["local", "protected"]
CLIENT_COOKIE = "ik5_client"
MANAGER_COOKIE = "ik5_manager"
MANAGER_LIFETIME = 8 * 3600
CLIENT_LIFETIME = 30 * 24 * 3600
TOKEN = re.compile(r"[A-Za-z0-9_-]{43}")
_PRODUCTION = {"production", "prod"}


def _production() -> bool:
    value = os.getenv("IK5_ENV", os.getenv("IK5_DEPLOYMENT", "local")).strip().lower()
    return value in _PRODUCTION


def digest(value: str) -> str:
    return sha256(value.encode("utf-8")).hexdigest()


class Access:
    def __init__(self, mode: AccessMode = "local", password: str = ""):
        if mode not in ("local", "protected"):
            raise ValueError("IK5_ACCESS_MODE must be local or protected")
        if mode == "protected" and len(password) < 12:
            raise ValueError("IK5_MANAGER_PASSWORD must contain at least 12 characters")
        self.mode = mode
        self.password_hash = digest(password)
        self._lock = Lock()
        self._tokens: dict[str, float] = {}
        self._failures: dict[str, list[float]] = {}

    @classmethod
    def from_env(cls):
        mode = (os.getenv("IK5_ACCESS_MODE", "local") or "local").strip().lower()
        password = os.getenv("IK5_MANAGER_PASSWORD", "")
        # Production must not boot with anonymous manager authority.
        if _production() and mode != "protected":
            mode = "protected"
            if len(password) < 12:
                password = token_urlsafe(18)
        return cls(mode, password)

    def bind_client(self, request: Request, response: Response) -> str | None:
        """Return the client owner. In production, the first request receives the cookie."""
        owner = self.client_owner(request)
        if owner is not None or not self.protected or not _production():
            return owner
        token = token_urlsafe(32)
        self._set_cookie(response, request, CLIENT_COOKIE, token, CLIENT_LIFETIME)
        return digest(token)

    @property
    def protected(self) -> bool:
        return self.mode == "protected"

    def check_origin(self, request: Request):
        origin = request.headers.get("origin")
        if self.protected and request.method not in ("GET", "HEAD", "OPTIONS") and origin:
            if origin != f"{request.url.scheme}://{request.url.netloc}":
                raise HTTPException(403, "Запрос должен идти со страницы этого стенда.")

    @staticmethod
    def _set_cookie(response: Response, request: Request, name: str, token: str, lifetime: int):
        response.set_cookie(
            name, token, max_age=lifetime, httponly=True, samesite="strict",
            secure=request.url.scheme == "https",
        )

    @staticmethod
    def _cookie_hash(request: Request, name: str) -> str | None:
        token = request.cookies.get(name, "")
        return digest(token) if TOKEN.fullmatch(token) else None

    def bootstrap(self, request: Request, response: Response) -> dict:
        if self.protected and self._cookie_hash(request, CLIENT_COOKIE) is None:
            self._set_cookie(response, request, CLIENT_COOKIE, token_urlsafe(32), CLIENT_LIFETIME)
        return {"mode": self.mode, "manager_authenticated": self.manager_authenticated(request)}

    def client_owner(self, request: Request) -> str | None:
        if not self.protected:
            return None
        return self._cookie_hash(request, CLIENT_COOKIE)

    def manager_authenticated(self, request: Request) -> bool:
        if not self.protected:
            return True
        key = self._cookie_hash(request, MANAGER_COOKIE)
        with self._lock:
            return bool(key and self._tokens.get(key, 0) > monotonic())

    def require_manager(self, request: Request):
        if not self.manager_authenticated(request):
            raise HTTPException(401, "Войдите как менеджер.")

    def login(self, request: Request, response: Response, password: str):
        if not self.protected:
            return {"mode": self.mode, "manager_authenticated": True}

        peer = request.client.host if request.client else "unknown"
        current = monotonic()
        with self._lock:
            self._failures = {
                host: [stamp for stamp in history if stamp > current - 60]
                for host, history in self._failures.items() if history[-1] > current - 60
            }
            failures = self._failures.get(peer, [])
            if len(failures) >= 5:
                raise HTTPException(429, "Слишком много попыток. Повторите через минуту.")
            if not compare_digest(self.password_hash, digest(password)):
                self._failures[peer] = [*failures, current]
                raise HTTPException(401, "Пароль менеджера не подошёл.")

            token = token_urlsafe(32)
            previous = self._cookie_hash(request, MANAGER_COOKIE)
            self._tokens = {
                key: expires for key, expires in self._tokens.items()
                if expires > current and key != previous
            }
            self._tokens[digest(token)] = current + MANAGER_LIFETIME
            self._failures.pop(peer, None)

        self._set_cookie(response, request, MANAGER_COOKIE, token, MANAGER_LIFETIME)
        return {"mode": self.mode, "manager_authenticated": True}

    def logout(self, request: Request, response: Response):
        key = self._cookie_hash(request, MANAGER_COOKIE)
        if key:
            with self._lock:
                self._tokens.pop(key, None)
        response.delete_cookie(MANAGER_COOKIE, httponly=True, samesite="strict",
                               secure=request.url.scheme == "https")
        return {"mode": self.mode, "manager_authenticated": not self.protected}
