"""Shared FastAPI dependencies: AuthManager, MarketState, and AppContext."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import os
import secrets
import time
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pandas as pd
import yaml
from fastapi import HTTPException, Request

from src.agent.jobs import AgentJobManager
from src.agent.tools import AgentToolExecutor
from src.ingestion.pipeline import load_watchlist
from src.portfolio.core import PortfolioDB

logger = logging.getLogger("robo_advisor")

ROOT_DIR = Path(__file__).resolve().parents[1]
CONFIG_DIR = ROOT_DIR / "config"
CACHE_DIR = ROOT_DIR / "data" / "cache"
TEMPLATE_PATH = ROOT_DIR / "app" / "templates" / "index.html"
LOGIN_TEMPLATE_PATH = ROOT_DIR / "app" / "templates" / "login.html"
STATIC_DIR = ROOT_DIR / "app" / "static"
SECRET_PATH = ROOT_DIR / "data" / ".session_secret"


def _load_session_secret() -> bytes:
    env_sec = os.getenv("SESSION_SECRET", "").strip()
    if env_sec:
        return env_sec.encode("utf-8")
    SECRET_PATH.parent.mkdir(parents=True, exist_ok=True)
    if SECRET_PATH.exists():
        return SECRET_PATH.read_text(encoding="utf-8").strip().encode("utf-8")
    gen = secrets.token_hex(32)
    SECRET_PATH.write_text(gen, encoding="utf-8")
    try:
        os.chmod(SECRET_PATH, 0o600)
    except OSError:
        pass
    return gen.encode("utf-8")


def hash_secret_scrypt(raw: str) -> str:
    """Hash a password or PIN with a random 16-byte salt using scrypt."""
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(raw.encode("utf-8"), salt=salt, n=16384, r=8, p=1, dklen=32)
    return f"scrypt${salt.hex()}${digest.hex()}"


def _verify_password(password: str, expected_plain: str, expected_scrypt_hash: str) -> bool:
    if expected_scrypt_hash:
        parts = expected_scrypt_hash.split("$")
        if len(parts) == 3 and parts[0] == "scrypt":
            salt = bytes.fromhex(parts[1])
            expected_digest = bytes.fromhex(parts[2])
            derived = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=16384, r=8, p=1, dklen=len(expected_digest))
            return hmac.compare_digest(derived, expected_digest)
    return hmac.compare_digest(password.encode("utf-8"), expected_plain.encode("utf-8"))


class AuthManager:
    """Single-user 2-layer (Password + per-open PIN) HMAC-signed HttpOnly session auth with IP rate-limiting."""

    COOKIE_NAME = "aw_session"
    PIN_CHALLENGE_COOKIE = "aw_pin_challenge"
    PIN_FRESH_COOKIE = "aw_pin_fresh"
    PIN_HEADER = "x-pin-token"

    def __init__(self, auth_enabled: bool | None = None) -> None:
        env_auth = os.getenv("AUTH_ENABLED", "true").strip().lower() not in ("0", "false", "no")
        self.enabled = env_auth if auth_enabled is None else auth_enabled
        self.username = os.getenv("APP_USERNAME", "admin").strip()
        self.password_plain = os.getenv("APP_PASSWORD", "changeme")
        self.password_hash = os.getenv("APP_PASSWORD_HASH", "").strip()
        self.env_pin_plain = os.getenv("APP_PIN", "").strip()
        self.env_pin_hash = os.getenv("APP_PIN_HASH", "").strip()
        self.secret = _load_session_secret()
        self._failures: dict[str, list[float]] = defaultdict(list)

    def _client_ip(self, request: Request) -> str:
        fwd = request.headers.get("x-forwarded-for")
        if fwd:
            return fwd.split(",")[0].strip()
        return request.client.host if request.client else "unknown"

    def check_rate_limit(self, request: Request) -> None:
        now = time.time()
        # Prune stale entries across all IPs so dict never grows unbounded
        for stale_ip in [k for k, ts in self._failures.items() if not ts or now - ts[-1] >= 300]:
            del self._failures[stale_ip]
        ip = self._client_ip(request)
        recent = [t for t in self._failures.get(ip, []) if now - t < 300]
        if recent:
            self._failures[ip] = recent
        if len(recent) >= 10:
            raise HTTPException(status_code=429, detail="Too many failed login attempts. Try again in 5 minutes.")

    def record_failure(self, request: Request) -> None:
        self._failures[self._client_ip(request)].append(time.time())

    def authenticate(self, username: str, password: str) -> bool:
        if not hmac.compare_digest(username.strip().encode("utf-8"), self.username.encode("utf-8")):
            return False
        return _verify_password(password, self.password_plain, self.password_hash)

    def has_pin(self, db: PortfolioDB | None = None) -> bool:
        if db is not None and str(db.get_security_config().get("pin_hash") or "").strip():
            return True
        return bool(self.env_pin_hash or self.env_pin_plain)

    def pin_source(self, db: PortfolioDB | None = None) -> str:
        if db is not None and str(db.get_security_config().get("pin_hash") or "").strip():
            return "app_settings"
        if self.env_pin_hash or self.env_pin_plain:
            return "env"
        return "none"

    def verify_pin(self, pin: str, db: PortfolioDB | None = None) -> bool:
        clean = str(pin or "").strip()
        if not clean:
            return False
        if db is not None:
            db_hash = str(db.get_security_config().get("pin_hash") or "").strip()
            if db_hash:
                return _verify_password(clean, "", db_hash)
        if self.env_pin_hash:
            return _verify_password(clean, "", self.env_pin_hash)
        if self.env_pin_plain:
            return hmac.compare_digest(clean.encode("utf-8"), self.env_pin_plain.encode("utf-8"))
        return False

    def create_pin_challenge(self, username: str, ttl_seconds: int = 300) -> str:
        exp = int(time.time()) + ttl_seconds
        payload = f"pin:{username}:{exp}".encode("utf-8")
        sig = hmac.new(self.secret, payload, hashlib.sha256).hexdigest()
        return f"pin:{username}:{exp}:{sig}"

    def verify_pin_challenge(self, token: str | None) -> str | None:
        if not token or not token.startswith("pin:"):
            return None
        parts = token.split(":", 3)
        if len(parts) != 4:
            return None
        _, user, exp_s, sig = parts
        try:
            exp = int(exp_s)
        except ValueError:
            return None
        if exp < int(time.time()):
            return None
        expected = hmac.new(self.secret, f"pin:{user}:{exp}".encode("utf-8"), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(sig, expected):
            return None
        if not hmac.compare_digest(user.encode("utf-8"), self.username.encode("utf-8")):
            return None
        return user

    def create_pin_token(self, username: str, ttl_seconds: int = 43200) -> str:
        """Create a memory-only per-open PIN unlock token (sent via X-Pin-Token header)."""
        exp = int(time.time()) + ttl_seconds
        payload = f"pinok:{username}:{exp}".encode("utf-8")
        sig = hmac.new(self.secret, payload, hashlib.sha256).hexdigest()
        return f"pinok:{username}:{exp}:{sig}"

    def verify_pin_token(self, token: str | None) -> str | None:
        if not token or not token.startswith("pinok:"):
            return None
        parts = token.split(":", 3)
        if len(parts) != 4:
            return None
        _, user, exp_s, sig = parts
        try:
            exp = int(exp_s)
        except ValueError:
            return None
        if exp < int(time.time()):
            return None
        expected = hmac.new(self.secret, f"pinok:{user}:{exp}".encode("utf-8"), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(sig, expected):
            return None
        if not hmac.compare_digest(user.encode("utf-8"), self.username.encode("utf-8")):
            return None
        return user

    def is_pin_unlocked(self, request: Request, db: PortfolioDB | None = None) -> bool:
        if not self.enabled or not self.has_pin(db):
            return True
        return self.verify_pin_token(request.headers.get(self.PIN_HEADER)) is not None

    def create_token(self, username: str, ttl_seconds: int = 86400 * 14) -> str:
        exp = int(time.time()) + ttl_seconds
        payload = f"{username}:{exp}".encode("utf-8")
        sig = hmac.new(self.secret, payload, hashlib.sha256).hexdigest()
        return f"{username}:{exp}:{sig}"

    def verify_token(self, token: str | None) -> str | None:
        if not token:
            return None
        parts = token.rsplit(":", 2)
        if len(parts) != 3:
            return None
        user, exp_s, sig = parts
        try:
            exp = int(exp_s)
        except ValueError:
            return None
        if exp < int(time.time()):
            return None
        expected = hmac.new(self.secret, f"{user}:{exp}".encode("utf-8"), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(sig, expected):
            return None
        if not hmac.compare_digest(user.encode("utf-8"), self.username.encode("utf-8")):
            return None
        return user

    def create_pin_token(self, username: str, ttl_seconds: int = 43200) -> str:
        """Create a memory-only per-open PIN unlock token (sent via X-Pin-Token header)."""
        exp = int(time.time()) + ttl_seconds
        payload = f"pinok:{username}:{exp}".encode("utf-8")
        sig = hmac.new(self.secret, payload, hashlib.sha256).hexdigest()
        return f"pinok:{username}:{exp}:{sig}"

    def verify_pin_token(self, token: str | None) -> str | None:
        if not token or not token.startswith("pinok:"):
            return None
        parts = token.split(":", 3)
        if len(parts) != 4:
            return None
        _, user, exp_s, sig = parts
        try:
            exp = int(exp_s)
        except ValueError:
            return None
        if exp < int(time.time()):
            return None
        expected = hmac.new(self.secret, f"pinok:{user}:{exp}".encode("utf-8"), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(sig, expected):
            return None
        if not hmac.compare_digest(user.encode("utf-8"), self.username.encode("utf-8")):
            return None
        return user

    def is_pin_unlocked(self, request: Request, db: PortfolioDB | None = None) -> bool:
        if not self.enabled or not self.has_pin(db):
            return True
        return self.verify_pin_token(request.headers.get(self.PIN_HEADER)) is not None

    def is_authenticated(self, request: Request) -> bool:
        if not self.enabled:
            return True
        return self.verify_token(request.cookies.get(self.COOKIE_NAME)) is not None


class MarketState:
    """In-memory cache of daily/monthly prices, watchlist, macro, and 1997-2009 crisis series."""

    def __init__(self) -> None:
        self._audit_mtime: float = 0.0
        self._watchlist_mtime: float = 0.0
        self._policy_mtime: float = 0.0
        self.reload()

    def _get_mtimes(self) -> tuple[float, float, float]:
        audit_p = CACHE_DIR / "audit_summary.json"
        wl_p = CONFIG_DIR / "watchlist.yaml"
        pol_p = CONFIG_DIR / "policy.yaml"
        return (
            audit_p.stat().st_mtime if audit_p.exists() else 0.0,
            wl_p.stat().st_mtime if wl_p.exists() else 0.0,
            pol_p.stat().st_mtime if pol_p.exists() else 0.0,
        )

    def ensure_fresh(self) -> None:
        am, wm, pm = self._get_mtimes()
        if am > self._audit_mtime or wm > self._watchlist_mtime or pm > self._policy_mtime:
            logger.info("Detected updated daily cache, watchlist.yaml, or policy.yaml; reloading MarketState...")
            self.reload()

    def reload(self) -> None:
        with open(CONFIG_DIR / "policy.yaml", encoding="utf-8") as f:
            self.policy = yaml.safe_load(f)
        self.watchlist = load_watchlist()
        self.daily_idr = pd.read_csv(CACHE_DIR / "daily_prices_idr.csv", index_col="date", parse_dates=True)
        self.daily_sgd = pd.read_csv(CACHE_DIR / "daily_prices_sgd.csv", index_col="date", parse_dates=True)
        self.ret_idr = pd.read_csv(CACHE_DIR / "monthly_returns_idr.csv", index_col="date", parse_dates=True)
        self.ret_sgd = pd.read_csv(CACHE_DIR / "monthly_returns_sgd.csv", index_col="date", parse_dates=True)
        self.macro_m = pd.read_csv(CACHE_DIR / "macro_monthly.csv", index_col="date", parse_dates=True)

        crisis_p = CACHE_DIR / "crisis_1997_2009.csv"
        self.crisis_df = pd.read_csv(crisis_p, index_col="date", parse_dates=True) if crisis_p.exists() else pd.DataFrame()

        audit_p = CACHE_DIR / "audit_summary.json"
        self.audit = json.loads(audit_p.read_text(encoding="utf-8")) if audit_p.exists() else {}
        self._risk_cache: dict[tuple[Any, ...], dict[str, Any]] = {}
        self._audit_mtime, self._watchlist_mtime, self._policy_mtime = self._get_mtimes()


@dataclass
class AppContext:
    db: PortfolioDB
    auth: AuthManager
    state: MarketState
    refresh_lock: asyncio.Lock
    executor: AgentToolExecutor
    jobs: AgentJobManager


def get_ctx(request: Request) -> AppContext:
    return request.app.state.ctx


def require_auth(request: Request) -> None:
    ctx = get_ctx(request)
    if not ctx.auth.is_authenticated(request):
        raise HTTPException(status_code=401, detail="Authentication required.")
    if not ctx.auth.is_pin_unlocked(request, ctx.db):
        raise HTTPException(status_code=401, detail="PIN verification required.")
