"""Проверка прав по шаблонам маршрутов FastAPI. Один процесс веб-сервера."""
import asyncio
import hashlib
import re
import secrets
import time
from collections import deque
from dataclasses import dataclass
from typing import Literal

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, SecretStr

Role = Literal["admin", "engineer", "analyst", "viewer"]
COOKIE = "h2g_session"
TTL = 8 * 3600
ROUNDS = 600_000
PUBLIC = {("GET", "/"), ("GET", "/healthz"), ("GET", "/api/info"),
          ("GET", "/api/auth/me"), ("POST", "/api/auth/login")}
PERSONAL = {("POST", "/api/auth/logout"), ("POST", "/api/auth/password")}
ANALYSIS = {
    ("GET", "/api/tags"), ("GET", "/api/series"), ("GET", "/api/export"),
    ("GET", "/api/scripts"), ("GET", "/api/scripts/{script_id}/revisions"),
    ("POST", "/api/scripts/run"), ("POST", "/api/scripts/{script_id}/run"),
    ("GET", "/api/v2/calendars"), ("GET", "/api/v2/calendars/{key}/period"),
    ("GET", "/api/v2/shifts"),
}
ENGINEERING = {
    ("DELETE", "/api/v2/diagrams/drafts/{key}"),
    ("GET", "/api/sources"), ("GET", "/api/dashboards"), ("POST", "/api/dashboards"),
    ("DELETE", "/api/dashboards/{uid}"), ("POST", "/api/scripts"),
    ("PUT", "/api/scripts/{script_id}"), ("DELETE", "/api/scripts/{script_id}"),
}
for method, paths in {
    "GET": """tag-profiles/{tag_id} quality/{tag_id} calendars/{key}/versions
              assets asset-links asset-links/{key}/versions materials balances balances/{key} balances/{key}/versions
              balances/{key}/results balances/{key}/results/{job_id}
              calculations calculations/{key}/jobs calculations/{key}/versions
              dashboards diagrams diagrams/drafts/{key} diagrams/{key} diagrams/{key}/snapshot diagrams/{key}/details diagrams/{key}/versions
              events events/{asset}/comments states states/{asset}/versions""",
    "POST": """calendars calendars/{key}/versions assets asset-links materials materials/{key}/properties
               balances balances/preview calculations calculations/{key}/jobs
               calculations/{key}/jobs/{job_id}/cancel dashboards dashboards/preview diagrams diagrams/drafts diagrams/images diagrams/preview
               states events/recalculate events/{key}/comments""",
    "PUT": """tag-profiles/{tag_id} calendars/{key}/archive assets/{key} asset-links/{key} asset-links/{key}/archive balances/{key}
              calculations/{key} calculations/{key}/enabled diagrams/{key} diagrams/drafts/{key}""",
}.items():
    ENGINEERING.update((method, "/api/v2/" + path) for path in paths.split())


def permitted(role, route):
    return (role == "admin" or route in PERSONAL
            or (role in ("engineer", "analyst") and route in ANALYSIS)
            or (role == "engineer" and route in ENGINEERING))


def login_name(name):
    name = name.strip().lower()
    if not re.fullmatch(r"[a-zа-яё0-9][a-zа-яё0-9._-]{1,47}", name):
        raise HTTPException(400, "Логин от 2 до 48 знаков. Используйте буквы, цифры, точку, дефис или подчёркивание.")
    return name


def derive(password, salt, rounds):
    return hashlib.pbkdf2_hmac("sha256", password.encode(), salt, rounds).hex()


def password_hash(password):
    if len(password) > 128 or len(password.strip()) < 12:
        raise HTTPException(400, "Задайте пароль длиной от 12 до 128 символов.")
    salt = secrets.token_bytes(16)
    return f"pbkdf2-sha256:{ROUNDS}:{salt.hex()}:{derive(password, salt, ROUNDS)}"


def matches(password, stored):
    _, rounds, salt, expected = stored.split(":")
    check = derive(password[:128], bytes.fromhex(salt), int(rounds))
    return secrets.compare_digest(check, expected) and len(password) <= 128


async def audit(conn, actor, action, target, status=200):
    await conn.execute("""
        INSERT INTO audit_log(actor,action,target,status) VALUES($1,$2,$3,$4)
    """, actor, action, target, status)


async def local_admin(db, login, password, reset=False):
    """Только консоль владельца установки. Восстановление не повышает роль другой записи."""
    login = login_name(login)
    hashed = await asyncio.to_thread(password_hash, password)
    async with db.acquire() as conn, conn.transaction():
        if reset:
            key = await conn.fetchval("""
                UPDATE user_account SET password_hash=$2, enabled=true, revision=revision+1
                WHERE login=$1 AND role='admin' RETURNING user_id
            """, login, hashed)
            if not key:
                raise HTTPException(404, "Администратор с таким логином не найден.")
        else:
            await conn.execute("LOCK TABLE user_account IN SHARE ROW EXCLUSIVE MODE")
            if await conn.fetchval("SELECT EXISTS(SELECT FROM user_account)"):
                raise HTTPException(409, "Администратор уже создан. Используйте раздел «Пользователи».")
            await conn.execute("INSERT INTO user_account(login,role,password_hash) VALUES($1,'admin',$2)",
                               login, hashed)
        await audit(conn, "console", "reset" if reset else "bootstrap", login)


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Credentials(Input):
    login: str
    password: SecretStr


class NewAccount(Credentials):
    role: Role


class Change(Input):
    role: Role
    enabled: bool
    revision: int
    password: SecretStr | None = None


class Password(Input):
    current: SecretStr
    password: SecretStr


@dataclass
class Session:
    user_id: int
    revision: int
    expires: float
    csrf: str


class Access:
    def __init__(self, db):
        self.db = db
        self.sessions = {}
        self.attempts = deque()
        self.crypto = asyncio.Semaphore(2)

    async def identify(self, request):
        token = request.cookies.get(COOKIE, "")
        session = self.sessions.get(token)
        if session and session.expires > time.monotonic():
            async with self.db.acquire() as conn:
                row = await conn.fetchrow("""
                    SELECT user_id,login,role FROM user_account
                    WHERE user_id=$1 AND enabled AND revision=$2
                """, session.user_id, session.revision)
            if row:
                request.state.revision = session.revision
                return {**row, "csrf": session.csrf}
        self.sessions.pop(token, None)
        return None

    async def guard(self, request: Request):
        path = request.scope["route"].path
        route = request.method, path
        if path.startswith("/graphite/"):
            secret = self.db.settings.graphite_token
            supplied = request.headers.get("X-H2G-Graphite", "")
            if secret and secrets.compare_digest(supplied.encode(), secret.encode()):
                return
            raise HTTPException(401, "Требуется ключ источника Grafana")
        if route == ("POST", "/api/auth/login") and request.headers.get("X-H2G-Request") != "1":
            raise HTTPException(403, "Войдите через форму приложения")
        if route in PUBLIC:
            return
        user = await self.identify(request)
        if not user:
            raise HTTPException(401, "Войдите в приложение")
        request.state.user = user
        if not permitted(user["role"], route):
            raise HTTPException(403, "Для этого действия недостаточно прав")
        if request.method != "GET" and not secrets.compare_digest(
                request.headers.get("X-H2G-CSRF", "").encode(), user["csrf"].encode()):
            raise HTTPException(403, "Сеанс изменился. Обновите страницу.")

    def router(self):
        api = APIRouter(prefix="/api")
        db = self.db

        @api.get("/auth/me")
        async def me(request: Request):
            user = await self.identify(request)
            if user:
                return {"user": user}
            async with db.acquire() as conn:
                return {"user": None, "setup": not await conn.fetchval("SELECT EXISTS(SELECT FROM user_account)")}

        @api.post("/auth/login")
        async def login(body: Credentials, request: Request, response: Response):
            now = time.monotonic()
            while self.attempts and self.attempts[0][0] <= now - 60:
                self.attempts.popleft()
            name = login_name(body.login)
            if len(self.attempts) >= 40 or sum(n == name for _, n in self.attempts) >= 6:
                raise HTTPException(429, "Слишком много попыток. Повторите вход через минуту.")
            attempt = (now, name)
            self.attempts.append(attempt)
            async with db.acquire() as conn:
                row = await conn.fetchrow("SELECT * FROM user_account WHERE login=$1", name)
            dummy = f"pbkdf2-sha256:{ROUNDS}:" + "00"*16 + ":" + "00"*32
            async with self.crypto:
                valid = await asyncio.to_thread(matches, body.password.get_secret_value(),
                                                row["password_hash"] if row else dummy)
            async with db.acquire() as conn:
                if not valid or not row or not row["enabled"]:
                    await audit(conn, name, "login", "", 401)
                    raise HTTPException(401, "Неверный логин или пароль, либо доступ отключён")
                await conn.execute("UPDATE user_account SET last_login=now() WHERE user_id=$1", row["user_id"])
                await audit(conn, name, "login", "")
            if attempt in self.attempts:
                self.attempts.remove(attempt)
            self.sessions.pop(request.cookies.get(COOKIE), None)
            self.sessions = {k:v for k,v in self.sessions.items() if v.expires > now}
            previous = [k for k,v in self.sessions.items() if v.user_id == row["user_id"]]
            for key in previous[:-3]:
                del self.sessions[key]
            token = secrets.token_urlsafe(32)
            self.sessions[token] = Session(row["user_id"], row["revision"], now+TTL, secrets.token_urlsafe(32))
            response.set_cookie(COOKIE, token, max_age=TTL, httponly=True, samesite="strict",
                                secure=request.url.scheme == "https", path="/api")
            return {"ok": True}

        @api.post("/auth/logout")
        async def logout(request: Request, response: Response):
            self.sessions.pop(request.cookies.get(COOKIE), None)
            response.delete_cookie(COOKIE, path="/api")
            return {"ok": True}

        @api.post("/auth/password")
        async def password(body: Password, request: Request, response: Response):
            user = request.state.user
            async with db.acquire() as conn:
                old = await conn.fetchval("SELECT password_hash FROM user_account WHERE user_id=$1", user["user_id"])
            async with self.crypto:
                if not await asyncio.to_thread(matches, body.current.get_secret_value(), old):
                    raise HTTPException(400, "Проверьте текущий пароль")
                hashed = await asyncio.to_thread(password_hash, body.password.get_secret_value())
            async with db.acquire() as conn:
                updated = await conn.fetchval("""
                    UPDATE user_account SET password_hash=$1,revision=revision+1
                    WHERE user_id=$2 AND revision=$3 RETURNING user_id
                """, hashed, user["user_id"], request.state.revision)
                if not updated:
                    raise HTTPException(409, "Сеанс изменился")
            return await logout(request, response)

        @api.get("/v2/users")
        async def users():
            async with db.acquire() as conn:
                rows = await conn.fetch("SELECT user_id,login,role,enabled,revision,last_login FROM user_account ORDER BY login")
                return {"items": [dict(row) for row in rows]}

        @api.post("/v2/users", status_code=201)
        async def create(body: NewAccount, request: Request):
            name = login_name(body.login)
            async with self.crypto:
                hashed = await asyncio.to_thread(password_hash, body.password.get_secret_value())
            async with db.acquire() as conn, conn.transaction():
                await check_admin(conn, request)
                key = await conn.fetchval("""
                    INSERT INTO user_account(login,role,password_hash) VALUES($1,$2,$3)
                    ON CONFLICT DO NOTHING RETURNING user_id
                """, name, body.role, hashed)
                if not key:
                    raise HTTPException(409, "Логин занят")
                await audit(conn, request.state.user["login"], "create", name+" · "+body.role, 201)
            return {"user_id": key}

        @api.put("/v2/users/{key}")
        async def update(key: int, body: Change, request: Request):
            actor = request.state.user
            if key == actor["user_id"]:
                raise HTTPException(400, "Свою роль и доступ изменять нельзя")
            hashed = None
            if body.password is not None:
                async with self.crypto:
                    hashed = await asyncio.to_thread(password_hash, body.password.get_secret_value())
            async with db.acquire() as conn, conn.transaction():
                await check_admin(conn, request)
                name = await conn.fetchval("""
                    UPDATE user_account SET role=$1,enabled=$2,revision=revision+1,
                        password_hash=coalesce($3,password_hash)
                    WHERE user_id=$4 AND revision=$5 RETURNING login
                """, body.role, body.enabled, hashed, key, body.revision)
                if not name:
                    raise HTTPException(409, "Запись изменена. Обновите список.")
                target = name+" · "+body.role+(" · отключён" if not body.enabled else "")
                await audit(conn, actor["login"], "reset" if hashed else "update", target)
            return {"ok": True}

        @api.get("/v2/audit")
        async def history():
            async with db.acquire() as conn:
                rows = await conn.fetch("""
                    SELECT happened_at,actor,action,target,status FROM audit_log ORDER BY id DESC LIMIT 100
                """)
                return {"items": [dict(row) for row in rows]}

        return api


async def check_admin(conn, request):
    # Две одновременные правки администраторов не должны оставить систему без доступа.
    await conn.execute("LOCK TABLE user_account IN SHARE ROW EXCLUSIVE MODE")
    if not await conn.fetchval("""
        SELECT true FROM user_account WHERE user_id=$1 AND enabled AND role='admin' AND revision=$2
    """, request.state.user["user_id"], request.state.revision):
        raise HTTPException(403, "Права изменились")
