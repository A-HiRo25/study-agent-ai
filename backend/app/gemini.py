"""Small Gemini API client (PR-9) with model fallback.

Only the Python standard library is used, so no new dependency is
added. The API key is sent in a header, never in the URL, and is
never logged. Error messages contain only a status code, never the
key and never the upstream response body.

Model fallback: one call tries an ordered list of models. The list
is the configured model first (the ``model`` argument, else the
GEMINI_MODEL environment variable, else DEFAULT_MODEL), then
FALLBACK_MODELS. A caller may pass an explicit ``models`` list
(for example from the settings table, see app/llm_providers.py) to
replace the whole order. Transient failures (429, 500, 502, 503,
504, timeout, connection error, empty or unreadable answer) and a
404 (the model name no longer exists, so one stale name must not
break every call) move on to the next model. Other errors, such as
400 (bad request), 401 and 403 (bad key), stop at once: trying more
models would only repeat the same mistake.
"""

import http.client
import json
import os
import re
import time
import urllib.error
import urllib.request

API_BASE = "https://generativelanguage.googleapis.com/v1beta/models"
DEFAULT_MODEL = "gemini-helium"
# Order after the configured model: the previous workhorse, then the
# Flash family, then Flash-Lite, then Gemma. Names that disappear
# later are skipped through the 404 rule above, and the list can be
# replaced from settings without a code change.
FALLBACK_MODELS = (
    "gemini-4-hydrogen",
    "gemini-3.8-flash",
    "gemini-flash-latest",
    "gemini-3.5-flash-lite",
    "gemini-flash-lite-latest",
    "gemma-4-31b-it",
    "gemma-4-26b-a4b-it",
)
# All free-tier models in the built-in order (DEFAULT_MODEL +
# FALLBACK_MODELS) are tried before giving up by default.
DEFAULT_MAX_ATTEMPTS = 8
MAX_ATTEMPTS_LIMIT = 10
_GATEWAY_ACCOUNT_RE = re.compile(r"^[0-9a-fA-F]{32}\Z", re.ASCII)
_GATEWAY_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}\Z", re.ASCII)


def _api_base(gateway: dict | None) -> str:
    """Direct Google host, or the fixed Cloudflare AI Gateway host
    when a validated gateway config is given. The account/gateway
    ids are charset-checked here too, so they can never move the
    request to another host or path."""
    if not gateway:
        return API_BASE
    account = gateway.get("account_id", "")
    gateway_id = gateway.get("gateway_id", "")
    if not _GATEWAY_ACCOUNT_RE.match(str(account)) or \
            not _GATEWAY_ID_RE.match(str(gateway_id)):
        raise AiError("AI gateway setting is not valid.")
    return (
        "https://gateway.ai.cloudflare.com/v1/"
        f"{str(account).lower()}/{gateway_id}"
        "/google-ai-studio/v1beta/models"
    )


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    # Refuse redirects: the prompt must never be forwarded to
    # another host, and a downgrade to http must not happen.
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_OPENER = urllib.request.build_opener(
    _NoRedirect, urllib.request.ProxyHandler({}))


def _urlopen(request, timeout: float):
    """Network seam. Tests replace this; nothing else calls out."""
    return _OPENER.open(request, timeout=timeout)

_MODEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*\Z", re.ASCII)
_RETRYABLE_CODES = frozenset({404, 408, 429, 500, 502, 503, 504})
_MAX_RESPONSE_BYTES = 2_000_000


class AiError(Exception):
    """Safe AI error. The message can be shown to the user.

    ``status_code`` is the upstream HTTP status when there is one,
    else None. ``retryable`` says whether another model or provider
    is worth trying. ``attempts`` lists the models already tried
    (model name and status only, never secrets) when fallback ran.
    """

    def __init__(self, message: str, status_code: int | None = None,
                 retryable: bool = False):
        super().__init__(message)
        self.status_code = status_code
        self.retryable = retryable
        self.attempts: list[dict] = []


def valid_model_name(model: object) -> bool:
    return (
        isinstance(model, str)
        and len(model) <= 128
        and _MODEL_RE.match(model) is not None
        and ".." not in model
    )


def _configured_model() -> str:
    model = os.environ.get("GEMINI_MODEL", "").strip() or DEFAULT_MODEL
    if not valid_model_name(model):
        raise AiError("AI model setting is not valid.")
    return model


def model_order(models: list[str] | tuple[str, ...] | None = None,
                model: str | None = None) -> list[str]:
    """Return the deduplicated model order for one call.

    An explicit ``models`` list replaces the default order. Invalid
    names in an explicit list are dropped, so a stale or broken
    setting cannot break every call; if nothing valid remains, the
    default order is used.
    """
    if models:
        order: list[str] = []
        for name in models:
            if valid_model_name(name) and name not in order:
                order.append(name)
        if order:
            return order
    first = model.strip() if isinstance(model, str) and model.strip() \
        else _configured_model()
    if not valid_model_name(first):
        raise AiError("AI model setting is not valid.")
    order = [first]
    for name in FALLBACK_MODELS:
        if name not in order:
            order.append(name)
    return order


def _clamp_attempts(value: int | None) -> int:
    if value is None:
        return DEFAULT_MAX_ATTEMPTS
    try:
        number = int(value)
    except (TypeError, ValueError):
        return DEFAULT_MAX_ATTEMPTS
    return max(1, min(MAX_ATTEMPTS_LIMIT, number))


def _generate_once(api_key: str, prompt: str, model: str,
                   json_mode: bool, timeout: float,
                   gateway: dict | None = None) -> str:
    body: dict = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"maxOutputTokens": 4096},
    }
    if json_mode:
        body["generationConfig"]["responseMimeType"] = "application/json"
    request = urllib.request.Request(
        f"{_api_base(gateway)}/{model}:generateContent",
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    # Unredirected, so the key cannot follow a redirect to another host.
    request.add_unredirected_header("x-goog-api-key", api_key)
    if gateway and gateway.get("token"):
        # Authenticated Gateway token; unredirected like the key.
        request.add_unredirected_header(
            "cf-aig-authorization", f"Bearer {gateway['token']}")
    try:
        with _urlopen(request, timeout=timeout) as response:
            raw = response.read(_MAX_RESPONSE_BYTES + 1)
        if len(raw) > _MAX_RESPONSE_BYTES:
            raise AiError("AI returned an unreadable answer.", retryable=True)
        data = json.loads(raw.decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raise AiError(
            f"AI request failed ({exc.code}).",
            status_code=exc.code,
            retryable=exc.code in _RETRYABLE_CODES,
        ) from None
    except (urllib.error.URLError, TimeoutError, OSError,
            http.client.HTTPException):
        raise AiError(
            "Could not connect to the AI service.", retryable=True
        ) from None
    except (ValueError, UnicodeDecodeError):
        raise AiError("AI returned an unreadable answer.", retryable=True) \
            from None

    try:
        parts = data["candidates"][0]["content"]["parts"]
        # Skip thinking parts; only the answer text is used.
        text = "".join(
            part.get("text", "") for part in parts if not part.get("thought")
        )
    except (KeyError, IndexError, TypeError, AttributeError):
        text = ""
    if not text.strip():
        raise AiError("AI returned an empty answer.", retryable=True)
    return text


def generate_text_with_meta(
    api_key: str,
    prompt: str,
    json_mode: bool = False,
    model: str | None = None,
    models: list[str] | tuple[str, ...] | None = None,
    max_attempts: int | None = None,
    timeout: float = 60,
    deadline: float | None = None,
    gateway: dict | None = None,
) -> tuple[str, dict]:
    """Send one prompt, falling back across models.

    Returns (text, {"model": used model, "attempts": [...]}) where
    each attempt is {"model": name, "status": HTTP status or None
    or "ok"}. ``deadline`` is a time.monotonic() limit for the
    whole call; each attempt gets at most the time left.
    """
    order = model_order(models=models, model=model)
    limit = _clamp_attempts(max_attempts)
    attempts: list[dict] = []
    last_error: AiError | None = None
    for name in order[:limit]:
        attempt_timeout = timeout
        if deadline is not None:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            attempt_timeout = min(timeout, remaining)
        try:
            text = _generate_once(
                api_key, prompt, name, json_mode, attempt_timeout,
                gateway=gateway,
            )
        except AiError as exc:
            attempts.append({"model": name, "status": exc.status_code})
            exc.attempts = list(attempts)
            if not exc.retryable:
                raise
            last_error = exc
            continue
        attempts.append({"model": name, "status": "ok"})
        return text, {"model": name, "attempts": attempts}
    if last_error is not None:
        last_error.attempts = attempts
        raise last_error
    error = AiError("AI request timed out.", retryable=True)
    error.attempts = attempts
    raise error


def generate_text(api_key: str, prompt: str, json_mode: bool = False,
                  model: str | None = None,
                  models: list[str] | tuple[str, ...] | None = None,
                  max_attempts: int | None = None,
                  timeout: float = 60) -> str:
    """Send one prompt and return the answer text.

    Tests replace this function with a fake, so no real API call is
    made in tests.
    """
    text, _meta = generate_text_with_meta(
        api_key, prompt, json_mode=json_mode, model=model, models=models,
        max_attempts=max_attempts, timeout=timeout,
    )
    return text
