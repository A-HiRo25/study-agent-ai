import asyncio
import json
import logging
import os
import re
import uuid
from contextlib import asynccontextmanager
from http.cookies import SimpleCookie
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.concurrency import run_in_threadpool
from fastapi.middleware.cors import CORSMiddleware

from app import auth, db, security
from app.db import get_connection, init_db
from app.ics_import import import_ics_text
from app.calendar_view import router as calendar_router
from app.data_io import router as data_router
from app.integrations.connections import router as integrations_router
from app.notifications import router as notifications_router
from app.overload import router as overload_router
from app.settings import router as settings_router
from app.timer import router as timer_router
from app.ai import router as ai_router
from app.breakdown import router as breakdown_router
from app.syllabus import router as syllabus_router
from app.todos import router as todos_router
from app.grades import router as grades_router
from app.jobs import router as jobs_router
from app.tutor import router as tutor_router
from app.calendar_export import router as calendar_export_router
from app.share_card import router as share_card_router
from app.focus import router as focus_router
from app.google_sync import router as google_router
from app.push import router as push_router
from app.llm_providers import router as llm_router

MAX_ICS_BYTES = 5 * 1024 * 1024
_EVENT_RE = re.compile(r"^BEGIN:(VEVENT|VTODO)\s*$", re.IGNORECASE | re.MULTILINE)


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Fail closed on mistyped boolean settings at startup.
    for name in ("AUTH_REQUIRED", "COOKIE_SECURE",
                 "ALLOW_INSECURE_WEBHOOKS", "ALLOW_SHARED_GEMINI_KEY",
                 "ALLOW_SHARED_AI_GATEWAY", "PUSH_ENDPOINT_ALLOW_ANY"):
        security.env_flag(name)
    init_db()
    auth.init_auth_db()
    yield


app = FastAPI(title="study-agent-ai", lifespan=lifespan)
app.include_router(todos_router)
app.include_router(calendar_router)
app.include_router(timer_router)
app.include_router(settings_router)
app.include_router(data_router)
app.include_router(integrations_router)
app.include_router(overload_router)
app.include_router(notifications_router)
app.include_router(ai_router)
app.include_router(breakdown_router)
app.include_router(syllabus_router)
app.include_router(tutor_router)
app.include_router(grades_router)
app.include_router(jobs_router)
app.include_router(calendar_export_router)
app.include_router(share_card_router)
app.include_router(focus_router)
app.include_router(google_router)
app.include_router(push_router)
app.include_router(llm_router)
app.include_router(auth.router)


@app.exception_handler(RequestValidationError)
async def validation_error_handler(request: Request, exc: RequestValidationError):
    # The default error body echoes the sent value ("input"). A user
    # could send an API key to the wrong endpoint, so never echo it.
    errors = [
        {
            key: value
            for key, value in error.items()
            if key not in ("input", "ctx", "url")
        }
        for error in exc.errors()
    ]
    return JSONResponse(status_code=422, content={"detail": errors})

def _allowed_origins() -> list[str]:
    configured = os.environ.get("CORS_ALLOWED_ORIGINS", "").strip()
    if configured:
        return [origin.strip() for origin in configured.split(",") if origin.strip()]
    return ["http://localhost:3000", "http://127.0.0.1:3000"]


app.add_middleware(
    CORSMiddleware,
    allow_origins=_allowed_origins(),
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
    allow_headers=["Content-Type", "X-Requested-With", "X-Integration-Token"],
    expose_headers=["X-Request-ID", "Retry-After"],
)

# Token-authenticated integration endpoints: no session cookie, but
# the integration token is always required (checked in the endpoint
# and, in account mode, mapped to its owner here).
_TOKEN_PATHS = {
    "/integrations/data",
    "/integrations/submission-check",
    "/integrations/focus-lock",
}
_MUTATING = {"POST", "PUT", "PATCH", "DELETE"}
_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9-]{8,64}$")
_MAX_BODY_BYTES = 25 * 1024 * 1024
# Per-path body caps. The 25 MiB cap is only for import/upload
# routes; unauthenticated /auth/* mutations get a tiny cap so they
# cannot force large buffering, and ordinary JSON routes get a
# moderate cap (the largest JSON payload is a syllabus text).
_LARGE_BODY_PATHS = {"/imports/ics", "/import", "/syllabi/extract-file"}
_AUTH_BODY_BYTES = 16 * 1024
_JSON_BODY_BYTES = 4 * 1024 * 1024
# Headers that must appear at most once; duplicates can make this
# middleware and the downstream app disagree (request smuggling).
_SINGLE_VALUE_HEADERS = {
    "host", "content-length", "transfer-encoding", "origin",
    "x-requested-with", "x-integration-token",
}


def _body_cap(path: str) -> int:
    if path.startswith("/auth/"):
        return _AUTH_BODY_BYTES
    if path in _LARGE_BODY_PATHS:
        return _MAX_BODY_BYTES
    return _JSON_BODY_BYTES
_logger = logging.getLogger("study_agent_ai")


def _is_ai_path(path: str) -> bool:
    return (
        path.startswith("/tutor/")
        or path.endswith("/breakdown")
        or path.endswith("/extract-grades")
        or (path.startswith("/settings/llm/keys/")
            and path.endswith("/test"))
    )


class SecurityMiddleware:
    """Pure ASGI middleware: request id, rate limits, session auth
    with per-user DB routing, CSRF/Origin checks, security headers,
    and generic 500 responses.

    Auth modes (see app/auth.py): with no accounts and
    AUTH_REQUIRED unset this is a local single-user app and must
    only be reachable from localhost. Once an account exists (or
    AUTH_REQUIRED=1), a session cookie is required everywhere
    except /health, /auth/*, and the token integration endpoints.
    """

    def __init__(self, app):
        self.app = app

    def _security_headers(self, scope, request_id: str) -> list:
        headers = [
            (b"content-security-policy",
             b"default-src 'none'; frame-ancestors 'none'"),
            (b"x-content-type-options", b"nosniff"),
            (b"x-frame-options", b"DENY"),
            (b"referrer-policy", b"no-referrer"),
            (b"cross-origin-resource-policy", b"same-origin"),
            (b"cache-control", b"no-store"),
            (b"x-request-id", request_id.encode("ascii")),
        ]
        if scope.get("scheme") == "https" or \
                security.env_flag("COOKIE_SECURE"):
            headers.append(
                (b"strict-transport-security",
                 b"max-age=31536000; includeSubDomains")
            )
        return headers

    async def _send_json(self, scope, send, status: int, payload: dict,
                         request_id: str, extra_headers=()):
        body = json.dumps(payload).encode("utf-8")
        headers = [
            (b"content-type", b"application/json"),
            (b"content-length", str(len(body)).encode("ascii")),
        ]
        headers.extend(self._security_headers(scope, request_id))
        headers.extend(extra_headers)
        await send({"type": "http.response.start", "status": status,
                    "headers": headers})
        await send({"type": "http.response.body", "body": body})

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        headers = {}
        duplicate_header = False
        for k, v in scope.get("headers", []):
            name = k.decode("latin-1").lower()
            if name in _SINGLE_VALUE_HEADERS and name in headers:
                duplicate_header = True
            headers[name] = v.decode("latin-1")
        incoming_id = headers.get("x-request-id", "")
        request_id = incoming_id if _REQUEST_ID_RE.match(incoming_id) \
            else uuid.uuid4().hex
        path = scope.get("path", "")
        method = scope.get("method", "GET")
        client = scope.get("client") or ("unknown", 0)
        ip = client[0]

        if duplicate_header:
            await self._send_json(
                scope, send, 400,
                {"detail": "Duplicate request header."}, request_id)
            return

        if method == "OPTIONS":
            # CORS preflight; handled by CORSMiddleware inside.
            await self._dispatch(scope, receive, send, request_id, None, ip, path, method)
            return

        content_length = headers.get("content-length", "")
        if content_length.isdigit() and int(content_length) > _body_cap(path):
            await self._send_json(scope, send, 413,
                                  {"detail": "Request body is too large."},
                                  request_id)
            return

        # Rate limits (health checks are exempt).
        if path != "/health":
            if _is_ai_path(path):
                bucket = "ai"
            elif path == "/imports/ics":
                bucket = "ics_import"
            else:
                bucket = "general"
            limit, window = security.RATE_LIMITS[bucket]
            retry = security.rate_limiter.check(bucket, ip, limit, window)
            if retry is not None:
                await self._send_json(
                    scope, send, 429,
                    {"detail": "Too many requests. Try again later."},
                    request_id,
                    extra_headers=[(b"retry-after", str(retry).encode("ascii"))],
                )
                return

        required = auth.auth_required()
        if not self._host_allowed(headers, required):
            await self._send_json(
                scope, send, 403,
                {"detail": "Host is not allowed."}, request_id)
            return
        user_id = None
        if path in _TOKEN_PATHS:
            if required:
                user_id = auth.user_for_integration_token(
                    headers.get("x-integration-token")
                )
                if user_id is None:
                    await self._send_json(
                        scope, send, 401,
                        {"detail": "Token is not valid."}, request_id)
                    return
        elif path == "/health":
            pass
        elif path.startswith("/auth/"):
            user_id = auth.resolve_session(self._session_cookie(headers))
        elif required:
            user_id = auth.resolve_session(self._session_cookie(headers))
            if user_id is None:
                await self._send_json(
                    scope, send, 401,
                    {"detail": "Login is required."}, request_id)
                return

        # CSRF: state-changing requests in account mode (and all
        # /auth/* mutations, to block login CSRF) must carry a
        # custom header a cross-site form cannot set. The frontend
        # sends "X-Requested-With: fetch" on every mutation.
        if method in _MUTATING and path not in _TOKEN_PATHS:
            if required or path.startswith("/auth/"):
                if headers.get("x-requested-with") != "fetch":
                    await self._send_json(
                        scope, send, 403,
                        {"detail": "Missing required request header."},
                        request_id)
                    return
            origin = headers.get("origin")
            if origin is None and headers.get("referer"):
                parts = urlsplit(headers["referer"])
                if parts.scheme and parts.netloc:
                    origin = f"{parts.scheme}://{parts.netloc}"
            if origin is not None and not self._origin_allowed(scope, headers, origin):
                await self._send_json(
                    scope, send, 403,
                    {"detail": "Origin is not allowed."}, request_id)
                return

        # Buffer the body with a hard cap, after host/auth/CSRF
        # checks, so Transfer-Encoding cannot bypass the size
        # limit and unauthenticated clients cannot make us read.
        # Bodies here are JSON or .ics text. (uvicorn is HTTP/1.1;
        # a body always has Content-Length or chunked encoding.)
        if method in _MUTATING and (
            headers.get("transfer-encoding")
            or headers.get("content-length", "0") not in ("", "0")
        ):
            try:
                receive, too_large = await asyncio.wait_for(
                    self._buffer_body(receive, _body_cap(path)), timeout=30)
            except asyncio.TimeoutError:
                await self._send_json(
                    scope, send, 408,
                    {"detail": "Request body timed out."}, request_id)
                return
            if too_large:
                await self._send_json(
                    scope, send, 413,
                    {"detail": "Request body is too large."}, request_id)
                return

        await self._dispatch(scope, receive, send, request_id, user_id, ip, path, method)

    @staticmethod
    def _session_cookie(headers: dict) -> str | None:
        raw = headers.get("cookie", "")
        if not raw:
            return None
        cookie = SimpleCookie()
        try:
            cookie.load(raw)
        except Exception:
            return None
        morsel = cookie.get(auth.SESSION_COOKIE)
        return morsel.value if morsel else None

    @staticmethod
    def _host_allowed(headers: dict, required: bool) -> bool:
        """DNS-rebinding guard. In local (no-account) mode the Host
        must be loopback or listed in ALLOWED_HOSTS: a rebound
        attacker domain must not reach the unauthenticated API.
        In account mode the session cookie is bound to the real
        domain, so rebinding gets no credentials; ALLOWED_HOSTS,
        when set, is still enforced."""
        raw = headers.get("host", "").strip().lower()
        host = raw.rsplit(":", 1)[0] if raw.count(":") == 1 else raw
        host = host.strip("[]").rstrip(".")
        configured = os.environ.get("ALLOWED_HOSTS", "").strip()
        if configured:
            allowed = {h.strip().lower().strip("[]").rstrip(".")
                       for h in configured.split(",") if h.strip()}
            return host in allowed
        if required:
            return True
        return host in ("localhost", "127.0.0.1", "::1")

    @staticmethod
    def _origin_allowed(scope, headers: dict, origin: str) -> bool:
        if origin in _allowed_origins():
            return True
        host = headers.get("host", "")
        return bool(host) and origin == f"{scope.get('scheme', 'http')}://{host}"

    @staticmethod
    async def _buffer_body(receive, cap: int):
        # Accumulate into one bytearray (not one dict per chunk) so
        # many tiny frames cannot amplify memory, and bound the
        # number of frames as well as the byte total.
        body = bytearray()
        messages = 0
        disconnected = False
        while True:
            message = await receive()
            messages += 1
            if messages > 100_000:
                return receive, True
            if message["type"] == "http.disconnect":
                disconnected = True
                break
            if message["type"] != "http.request":
                continue
            body += message.get("body", b"")
            if len(body) > cap:
                return receive, True
            if not message.get("more_body"):
                break
        queue = [{"type": "http.request", "body": bytes(body),
                  "more_body": False}]
        if disconnected:
            queue.append({"type": "http.disconnect"})

        async def replay():
            if queue:
                return queue.pop(0)
            return await receive()

        return replay, False

    async def _dispatch(self, scope, receive, send, request_id, user_id,
                        ip, path, method):
        status_holder = {"status": None, "started": False}

        async def send_with_headers(message):
            if message["type"] == "http.response.start":
                status_holder["status"] = message["status"]
                status_holder["started"] = True
                existing = {k.lower() for k, _ in message.get("headers", [])}
                extra = [h for h in self._security_headers(scope, request_id)
                         if h[0] not in existing]
                message = {**message,
                           "headers": list(message.get("headers", [])) + extra}
            await send(message)

        tokens = db.set_current_user(user_id)
        try:
            await self.app(scope, receive, send_with_headers)
        except security.ArgonBusy:
            if not status_holder["started"]:
                await self._send_json(
                    scope, send, 503,
                    {"detail": "Server is busy. Try again later."},
                    request_id,
                    extra_headers=[(b"retry-after", b"2")])
                return
            raise
        except Exception as exc:
            _logger.error("unhandled error request_id=%s type=%s",
                          request_id, type(exc).__name__)
            if not status_holder["started"]:
                await self._send_json(
                    scope, send, 500,
                    {"detail": "Internal server error.",
                     "request_id": request_id},
                    request_id)
                return
            raise
        finally:
            db.reset_current_user(tokens)

        # Audit data export/import here so data_io.py stays untouched.
        if status_holder["status"] is not None and status_holder["status"] < 400:
            if path == "/export" and method == "GET":
                auth.audit("data_export", user_id, ip)
            elif path == "/import" and method == "POST":
                auth.audit("data_import", user_id, ip)


app.add_middleware(SecurityMiddleware)


@app.get("/health")
def health() -> dict:
    try:
        with get_connection() as conn:
            conn.execute("SELECT 1").fetchone()
        db_status = "ok"
    except Exception:
        db_status = "error"
    if db_status != "ok":
        return JSONResponse(
            status_code=503, content={"status": "error", "database": db_status}
        )
    return {"status": "ok", "database": db_status}


def _import_ics_sync(text: str) -> dict:
    with get_connection() as conn:
        return import_ics_text(conn, text)


@app.post("/imports/ics")
async def import_ics(request: Request) -> dict:
    """Import an .ics file sent as the raw request body.

    The frontend can read a chosen file as text and post it here, so no
    multipart upload dependency is needed. Example:
    curl --data-binary @calendar.ics -H "Content-Type: text/calendar" \\
        http://localhost:8000/imports/ics

    Content-Type must be text/calendar. A simple cross-site form post
    cannot set that type, so this also blocks basic CSRF from other
    websites against the local server.
    """
    content_type = request.headers.get("content-type", "").split(";")[0].strip().lower()
    if content_type != "text/calendar":
        raise HTTPException(
            status_code=415, detail="Content-Type must be text/calendar."
        )

    # Read in chunks and stop early, so a huge body is not fully
    # buffered in memory before the size check.
    chunks: list[bytes] = []
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > MAX_ICS_BYTES:
            raise HTTPException(status_code=413, detail="File is too large.")
        chunks.append(chunk)
    body = b"".join(chunks)

    try:
        text = body.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise HTTPException(status_code=400, detail="File must be UTF-8 text.")
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    if not _EVENT_RE.search(normalized):
        raise HTTPException(status_code=400, detail="No calendar events found.")
    # SQLite work is blocking, so keep it off the event loop.
    return await run_in_threadpool(_import_ics_sync, normalized)
