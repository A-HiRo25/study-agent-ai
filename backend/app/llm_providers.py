"""Multiple LLM providers with fallback routing.

The user brings their own API key for each provider (BYOK). Keys
are stored AES-256-GCM encrypted in the settings table (see
app/security.py), under keys the settings API and the JSON export
never return. The Gemini key keeps its existing home
(``gemini_api_key``, managed by app/ai.py); this module reads it
through ai.resolve_api_key so both settings screens stay in sync.

Security rules for this module:

- Provider endpoints are fixed in code. The user can never enter a
  base URL, so a key can only be sent to the provider it belongs
  to. The one exception is Cloudflare, whose URL contains the
  account id; that id is validated as 32 hex characters before it
  is placed into the fixed URL template.
- Keys travel in an unredirected Authorization header and redirects
  are not followed at all, so a key cannot leak to another host.
- Errors contain only a status code. The key and the upstream
  response body are never put into an exception, a response, a log,
  or the audit detail.
- Validation errors never echo the submitted value. Request bodies
  that may contain a key are parsed by hand for that reason.

Routing: each purpose (breakdown, tutor, syllabus, general) has an
ordered candidate list of ``provider:model`` strings. call_llm
tries candidates in order and falls back on transient failures
(408, 429, 500, 502, 503, 504, timeout, connection error, empty or
unreadable answer). A 404 also falls back, because a removed model
name must not break every call. Other errors (400, 401, 402, 403)
stop at once: they mean a setting, key, or billing problem that
the next candidate would not fix, and silently spending another
provider's quota would hide it. Candidates without a key are
skipped. The Gemini candidate runs its own model fallback inside
app/gemini.py; those inner attempts count toward the same attempt
limit, so the total number of upstream calls stays bounded.

Free-tier and training notes below were checked on 2026-12-22
against each provider's official documentation. They change
often; docs/llm-providers.md lists the sources. In particular,
GitHub Models was fully retired on 2026-07-30, and Mistral and
Hugging Face no longer offer a free API tier, so they are not in
any default candidate list.
"""

import json
import os
import re
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone

from fastapi import APIRouter, HTTPException, Request

from app import auth, db, gemini, security
from app.db import get_connection

router = APIRouter(prefix="/settings/llm", tags=["llm"])

PURPOSES = ("breakdown", "tutor", "syllabus", "general")
PRESETS = ("speed", "quality", "free")
# Default order (free preset): every Gemini free-tier model,
# then OpenRouter free models, then the other providers. The
# default attempt budget covers that whole sequence; the overall
# deadline below still bounds the wall-clock time.
DEFAULT_MAX_ATTEMPTS = 20
MAX_ATTEMPTS_LIMIT = 24
GEMINI_DEFAULT_MAX_ATTEMPTS = 8
GEMINI_FREE_MODELS = [
    "gemini-helium",
    "gemini-4-hydrogen",
    "gemini-3.8-flash",
    "gemini-flash-latest",
    "gemini-3.5-flash-lite",
    "gemini-flash-lite-latest",
    "gemma-4-31b-it",
    "gemma-4-26b-a4b-it",
]
DEFAULT_TIMEOUT_SECONDS = 60
DEFAULT_DEADLINE_SECONDS = 180
_BACKOFF_SECONDS = 0.5
_MAX_RESPONSE_BYTES = 2_000_000
_RETRYABLE_CODES = frozenset({404, 408, 429, 500, 502, 503, 504})

ROUTING_SETTING = "llm_routing"
LAST_USED_SETTING = "llm_last_used"
GEMINI_KEY_SETTING = "gemini_api_key"  # owned by app/ai.py

# provider:model candidate. The model part may contain a slash
# (openai/gpt-oss-120b), a colon suffix (…:free), and an @cf/ prefix
# (Cloudflare). Anything else, including ".." or a leading slash,
# is rejected.
_MODEL_RE = re.compile(r"^[A-Za-z0-9@][A-Za-z0-9._/:@-]*\Z", re.ASCII)
_ACCOUNT_ID_RE = re.compile(r"^[0-9a-fA-F]{32}\Z", re.ASCII)


@dataclass(frozen=True)
class Provider:
    id: str
    name: str
    # Fixed OpenAI-compatible base URL. None for Gemini, which uses
    # its native client. "{account_id}" is the only placeholder.
    base_url: str | None
    models: tuple[str, ...]
    free_tier: str
    # True: free-tier data may be used for training or product
    # improvement. False: the provider says it does not. None: it
    # depends on the upstream provider behind a gateway, or the
    # provider does not say clearly.
    free_tier_trains: bool | None
    training_note: str
    key_help: str
    docs_url: str
    # Whether response_format={"type": "json_object"} is safe to
    # send. When False, JSON mode is asked for in the prompt text
    # instead, because support depends on the model behind the
    # gateway and a rejected parameter would fail the whole call.
    json_mode: bool = False
    deprecated: bool = False
    # Extra non-secret settings the user must supply, by name.
    extra_params: tuple[str, ...] = ()


PROVIDERS: dict[str, Provider] = {
    provider.id: provider
    for provider in (
        Provider(
            id="gemini",
            name="Google Gemini",
            base_url=None,
            models=(
                "gemini-helium",
                "gemini-4-hydrogen",
                "gemini-3.8-flash",
                "gemini-3.5-flash-lite",
                "gemma-4-31b-it",
            ),
            free_tier=(
                "Free tier for some models (Helium, Hydrogen, Flash, "
                "Flash-Lite, Gemma). Limits are per project and are "
                "shown in Google AI Studio."
            ),
            free_tier_trains=True,
            training_note=(
                "On the free tier, Google may use your prompts and "
                "the answers to improve its products, and human "
                "reviewers may read them. On a paid tier it does not. "
                "Do not send personal data on a free-tier key."
            ),
            key_help="Create a key in Google AI Studio (Get API key).",
            docs_url="https://aistudio.google.com/docs/pricing",
            json_mode=True,
        ),
        Provider(
            id="openrouter",
            name="OpenRouter",
            base_url="https://openrouter.ai/api/v1",
            models=(
                "openrouter/free",
                "nvidia/nemotron-3-ultra-550b-a55b:free",
                "google/gemma-4-31b-it:free",
                "nvidia/nemotron-3.5-lightning:free",
            ),
            free_tier=(
                "Models ending in :free cost nothing: 20 requests a "
                "minute and 50 a day, or 1,000 a day after buying "
                "$10 of credits once. The free model list changes "
                "often."
            ),
            free_tier_trains=None,
            training_note=(
                "OpenRouter itself does not train on your data, but "
                "the provider serving a free model may. Free models "
                "can require allowing training and publishing in "
                "your OpenRouter privacy settings. Check before "
                "sending personal data."
            ),
            key_help="Create a key on the OpenRouter keys page.",
            docs_url="https://openrouter.ai/collections/free-models",
        ),
        Provider(
            id="groq",
            name="Groq",
            base_url="https://api.groq.com/openai/v1",
            models=(
                "openai/gpt-oss-20b",
                "openai/gpt-oss-120b",
                "qwen/qwen3.8-27b",
            ),
            free_tier=(
                "Free plan with per-model limits, about 10 requests "
                "a minute, 100 a day, 8K tokens a minute and 200K "
                "tokens a day for the chat models. Check your exact "
                "limits in the Groq console."
            ),
            free_tier_trains=False,
            training_note=(
                "Groq says it does not use inputs or outputs for "
                "training and does not retain inference data by "
                "default."
            ),
            key_help="Create a key in the Groq console (API Keys).",
            docs_url="https://console.groq.com/docs/rate-limits",
            json_mode=True,
        ),
        Provider(
            id="cerebras",
            name="Cerebras",
            base_url="https://api.cerebras.ai/v1",
            models=(
                "gpt-oss-120b",
                "qwen-3.8-27b",
                "inkling-2-small",
            ),
            free_tier=(
                "No permanent free tier. New accounts get $5 of "
                "trial credit for 30 days after adding a verified "
                "payment method. Trial limits are low (for example "
                "5 requests a minute for gpt-oss-120b)."
            ),
            free_tier_trains=False,
            training_note=(
                "Cerebras terms do not grant it the right to use "
                "your content to train or fine-tune models, and it "
                "says inputs and outputs are not retained."
            ),
            key_help="Create a key in the Cerebras Cloud console.",
            docs_url="https://inference-docs.cerebras.ai/support/rate-limits",
            json_mode=True,
        ),
        Provider(
            id="cloudflare",
            name="Cloudflare Workers AI",
            base_url=(
                "https://api.cloudflare.com/client/v4/accounts/"
                "{account_id}/ai/v1"
            ),
            models=(
                "@cf/openai/gpt-oss-20b",
                "@cf/openai/gpt-oss-120b",
                "@cf/meta/llama-3.3-70b-instruct-fp8-fast",
                "@cf/meta/llama-3.1-8b-instruct-fast",
            ),
            free_tier=(
                "10,000 Neurons a day free on every account, "
                "resetting at 00:00 UTC. Bigger models use more "
                "Neurons per answer, and some models need the "
                "Workers Paid plan."
            ),
            free_tier_trains=False,
            training_note=(
                "Cloudflare says it does not use Workers AI customer "
                "content to train AI models."
            ),
            key_help=(
                "In the Cloudflare dashboard, open Workers AI, "
                "choose the REST API, and create a Workers AI API "
                "token. You also need your account ID from the "
                "same page."
            ),
            docs_url=(
                "https://developers.cloudflare.com/workers-ai/"
                "platform/data-usage/"
            ),
            extra_params=("account_id",),
        ),
        Provider(
            id="mistral",
            name="Mistral AI",
            base_url="https://api.mistral.ai/openai/v1",
            models=(
                "mistral-small-latest",
                "mistral-large-latest",
                "ministral-8b-2512",
            ),
            free_tier=(
                "No free API tier. Since November 2026 the free "
                "mode does not include API calls; a paid plan or "
                "pay-as-you-go credits are required."
            ),
            free_tier_trains=True,
            training_note=(
                "Mistral may use free-mode inputs and outputs to "
                "train its models. For API use, check the privacy "
                "toggle in the Admin Panel and turn training use "
                "off before sending personal data."
            ),
            key_help=(
                "Create a key in Mistral Studio (API Keys). Billing "
                "must be active before the key can call models."
            ),
            docs_url=(
                "https://docs.mistral.ai/inference/conversations/"
                "chat-completion"
            ),
            json_mode=True,
        ),
        Provider(
            id="cohere",
            name="Cohere",
            base_url="https://api.cohere.ai/compatibility/v1",
            models=(
                "command-a-plus-05-2026",
                "command-a-03-2025",
                "command-a-reasoning-08-2025",
            ),
            free_tier=(
                "Free trial key: 1,000 API calls a month and 20 "
                "chat requests a minute per model. Trial keys are "
                "for evaluation only, not production or commercial "
                "use."
            ),
            free_tier_trains=True,
            training_note=(
                "Cohere may use trial inputs and outputs, after "
                "de-identifying them, to improve its models. Do not "
                "send personal data with a trial key."
            ),
            key_help=(
                "Sign up for Cohere and copy the trial key from the "
                "dashboard API keys page."
            ),
            docs_url="https://docs.cohere.com/docs/rate-limits",
        ),
        Provider(
            id="github_models",
            name="GitHub Models (retired)",
            base_url="https://models.github.ai/inference",
            models=(),
            free_tier=(
                "Retired on 2026-07-30. The playground, catalog, "
                "inference API and BYOK endpoints are no longer "
                "available to any customer."
            ),
            free_tier_trains=None,
            training_note="The service no longer exists.",
            key_help=(
                "No key can be created. GitHub points users to "
                "Microsoft Foundry or GitHub Copilot instead."
            ),
            docs_url=(
                "https://blog.github.com/changelog/"
                "2026-07-30-github-models-is-now-retired/"
            ),
            deprecated=True,
        ),
        Provider(
            id="nvidia_nim",
            name="NVIDIA NIM",
            base_url="https://integrate.api.nvidia.com/v1",
            models=(
                "z-ai/glm-5.3-flash",
                "minimaxai/minimax-m3.1-flash",
                "nvidia/nemotron-3-ultra-550b-a55b",
                "nvidia/nemotron-3.5-lightning-30b-a3b",
            ),
            free_tier=(
                "Free endpoints for models marked Free Endpoint on "
                "build.nvidia.com, up to about 40 requests a "
                "minute. A free NVIDIA Developer Program account "
                "and phone verification are required, and the free "
                "model list changes often."
            ),
            free_tier_trains=False,
            training_note=(
                "NVIDIA says data sent to its hosted prototyping "
                "endpoints is not used for model training."
            ),
            key_help=(
                "Join the NVIDIA Developer Program, open a model on "
                "build.nvidia.com, and generate an API key."
            ),
            docs_url="https://docs.api.nvidia.com/nim/reference/llm-apis",
        ),
        Provider(
            id="huggingface",
            name="Hugging Face Inference Providers",
            base_url="https://router.huggingface.co/v1",
            models=(
                "openai/gpt-oss-120b",
                "meta-llama/Llama-3.3-70B-Instruct",
            ),
            free_tier=(
                "No free tier. Free accounts get no monthly "
                "inference credits and must buy credits first. PRO "
                "accounts include $2 of compute credits a month."
            ),
            free_tier_trains=None,
            training_note=(
                "Hugging Face says it does not store routed request "
                "data for training, but the external provider that "
                "serves the model has its own policy. Check it "
                "before sending personal data."
            ),
            key_help=(
                "Create a fine-grained access token in Hugging Face "
                "settings with the Inference Providers permission, "
                "and add credits."
            ),
            docs_url=(
                "https://huggingface.co/docs/inference-providers/en/"
                "pricing"
            ),
        ),
        Provider(
            id="vercel_ai_gateway",
            name="Vercel AI Gateway",
            base_url="https://ai-gateway.vercel.sh/v1",
            models=(
                "nvidia/nemotron-3.5-lightning-free",
                "recursive/flint-v1.1",
                "openai/gpt-oss-120b",
                "meta/llama-3.3-70b",
            ),
            free_tier=(
                "$5 of gateway credit every 30 days per team, for "
                "free-tier eligible models only, with lower rate "
                "limits. Adding a payment method may be required, "
                "and buying credits ends the free credit."
            ),
            free_tier_trains=None,
            training_note=(
                "Vercel says the gateway does not retain prompts or "
                "outputs and does not train on them, but the "
                "provider behind each model has its own policy. "
                "Zero data retention is an opt-in setting."
            ),
            key_help=(
                "In the Vercel dashboard, open AI Gateway and "
                "create an API key for your team."
            ),
            docs_url="https://vercel.com/i/litellm-alternatives",
        ),
    )
}

# Preset candidate orders. Only providers with a real free tier or
# trial credit are used, and GitHub Models (retired) never appears.
# A candidate without a saved key is skipped at call time, so a
# preset works with whichever subset of keys the user has.
PRESET_CANDIDATES: dict[str, list[str]] = {
    "speed": [
        "groq:openai/gpt-oss-20b",
        "cerebras:gpt-oss-120b",
        "groq:openai/gpt-oss-120b",
        "cloudflare:@cf/openai/gpt-oss-20b",
        "gemini:gemini-helium",
    ],
    "quality": [
        "gemini:gemini-helium",
        "openrouter:nvidia/nemotron-3-ultra-550b-a55b:free",
        "gemini:gemini-4-hydrogen",
        "nvidia_nim:z-ai/glm-5.3-flash",
        "groq:openai/gpt-oss-120b",
    ],
    # 1) Gemini (inner fallback tries every free-tier model),
    # 2) OpenRouter free models, 3) the other providers.
    "free": [
        "gemini:gemini-helium",
        "openrouter:openrouter/free",
        "openrouter:nvidia/nemotron-3-ultra-550b-a55b:free",
        "openrouter:google/gemma-4-31b-it:free",
        "openrouter:nvidia/nemotron-3.5-lightning:free",
        "groq:openai/gpt-oss-120b",
        "cerebras:gpt-oss-120b",
        "cloudflare:@cf/openai/gpt-oss-120b",
        "mistral:mistral-small-latest",
        "cohere:command-a-plus-05-2026",
        "nvidia_nim:z-ai/glm-5.3-flash",
        "huggingface:openai/gpt-oss-120b",
        "vercel_ai_gateway:nvidia/nemotron-3.5-lightning-free",
    ],
}
DEFAULT_PRESET = "free"


class LlmError(Exception):
    """Safe LLM error. The message can be shown to the user.

    ``status_code`` is the upstream HTTP status when there is one.
    ``retryable`` says whether the next candidate is worth trying.
    ``attempts`` holds the secret-free attempt history.
    """

    def __init__(self, message: str, status_code: int | None = None,
                 retryable: bool = False):
        super().__init__(message)
        self.status_code = status_code
        self.retryable = retryable
        self.attempts: list[dict] = []


# ---------------------------------------------------------------------------
# Settings storage helpers
# ---------------------------------------------------------------------------

def _key_setting(provider_id: str) -> str:
    # Contains "api_key" so the JSON export secret filter also
    # excludes it, on top of the export allow-list.
    return f"llm_api_key_{provider_id}"


def _params_setting(provider_id: str) -> str:
    return f"llm_provider_params_{provider_id}"


def _read_setting(conn, key: str):
    row = conn.execute(
        "SELECT value FROM settings WHERE key = ?", (key,)
    ).fetchone()
    if row is None:
        return None
    try:
        return json.loads(row[0])
    except (ValueError, TypeError):
        return None


def _write_setting(conn, key: str, value) -> None:
    conn.execute(
        "INSERT INTO settings (key, value, updated_at)"
        " VALUES (?, ?, datetime('now'))"
        " ON CONFLICT(key) DO UPDATE SET value = excluded.value,"
        " updated_at = excluded.updated_at",
        (key, json.dumps(value)),
    )


def mask_key(key: str) -> str:
    if len(key) <= 8:
        return "••••••••"
    return "••••••••" + key[-4:]


def resolve_provider_key(conn, provider_id: str) -> tuple[str | None, str | None]:
    """Return (key, source) for one provider.

    Gemini reuses ai.resolve_api_key, so the stored key and the
    GEMINI_API_KEY environment fallback behave exactly as before.
    Other providers read only their encrypted settings value; a
    value that does not decrypt is treated as unset, never echoed.
    """
    if provider_id == "gemini":
        from app import ai  # late import: ai.py owns the Gemini key

        return ai.resolve_api_key(conn)
    stored = _read_setting(conn, _key_setting(provider_id))
    if not isinstance(stored, str) or not stored:
        return None, None
    if not security.is_encrypted(stored):
        # Never accept a plain-text key from storage. Unlike the
        # legacy Gemini key there is no plain-text era to migrate.
        return None, None
    try:
        return security.decrypt_secret(
            stored, context=_key_setting(provider_id)
        ), "stored"
    except ValueError:
        return None, None


def provider_params(conn, provider_id: str) -> dict:
    value = _read_setting(conn, _params_setting(provider_id))
    if not isinstance(value, dict):
        return {}
    return {
        name: value[name]
        for name in PROVIDERS[provider_id].extra_params
        if isinstance(value.get(name), str)
    }


def key_status(conn, provider_id: str) -> dict:
    key, source = resolve_provider_key(conn, provider_id)
    return {
        "configured": key is not None,
        "source": source,
        "masked": mask_key(key) if key else None,
        "params": provider_params(conn, provider_id),
    }


# ---------------------------------------------------------------------------
# Cloudflare AI Gateway (optional)
#
# When configured, Gemini and the OpenAI-compatible providers with
# a provider-native gateway endpoint are called through
# https://gateway.ai.cloudflare.com/v1/{account_id}/{gateway_id}/...
# instead of directly. Caching, rate limiting, and log aggregation
# are Cloudflare-side gateway features; this app only chooses the
# route. The provider API key still travels in its usual header
# (never stored by us in plain text), and an authenticated gateway
# token, when set, travels in cf-aig-authorization. Both are
# unredirected headers and redirects are refused, as before.
# Providers without a compatible gateway endpoint (Cloudflare
# Workers AI itself, Cohere compatibility API, NVIDIA NIM,
# Hugging Face router, Vercel AI Gateway) always go direct.
# ---------------------------------------------------------------------------

GATEWAY_ACCOUNT_SETTING = "cf_gateway_account_id"
GATEWAY_ID_SETTING = "cf_gateway_id"
GATEWAY_TOKEN_SETTING = "cf_gateway_token"  # encrypted; never exported
_GATEWAY_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}\Z", re.ASCII)
# provider id -> gateway path suffix (appended after /v1/{a}/{g}/).
# The chat path /chat/completions is appended by the caller.
GATEWAY_PATHS = {
    "openrouter": "openrouter",
    "groq": "groq",
    "cerebras": "cerebras",
    "mistral": "mistral/v1",
}
GATEWAY_PROVIDER_IDS = ("gemini", *GATEWAY_PATHS)


def _valid_gateway_ids(account_id: object, gateway_id: object):
    if not isinstance(account_id, str) or \
            not _ACCOUNT_ID_RE.match(account_id.strip()):
        return None
    if not isinstance(gateway_id, str) or \
            not _GATEWAY_ID_RE.match(gateway_id.strip()):
        return None
    return account_id.strip().lower(), gateway_id.strip()


def _stored_gateway_token(conn) -> str | None:
    stored = _read_setting(conn, GATEWAY_TOKEN_SETTING)
    if not isinstance(stored, str) or not stored:
        return None
    if not security.is_encrypted(stored):
        return None  # never accept a plain-text token from storage
    try:
        return security.decrypt_secret(stored, context=GATEWAY_TOKEN_SETTING)
    except ValueError:
        return None


def gateway_config(conn) -> dict | None:
    """Return {account_id, gateway_id, token, source} or None.

    Per-user settings win. Environment variables
    (CF_AI_GATEWAY_ACCOUNT_ID / CF_AI_GATEWAY_ID /
    CF_AI_GATEWAY_TOKEN) are a fallback for local single-user
    mode, or for a hosted deployment that explicitly opts in
    with ALLOW_SHARED_AI_GATEWAY=1: an operator gateway would
    otherwise see every user's prompts in its logs."""
    ids = _valid_gateway_ids(
        _read_setting(conn, GATEWAY_ACCOUNT_SETTING),
        _read_setting(conn, GATEWAY_ID_SETTING),
    )
    if ids:
        return {"account_id": ids[0], "gateway_id": ids[1],
                "token": _stored_gateway_token(conn), "source": "stored"}
    env_ids = _valid_gateway_ids(
        os.environ.get("CF_AI_GATEWAY_ACCOUNT_ID", ""),
        os.environ.get("CF_AI_GATEWAY_ID", ""),
    )
    if env_ids and (not auth.auth_required()
                    or security.env_flag("ALLOW_SHARED_AI_GATEWAY")):
        token = os.environ.get("CF_AI_GATEWAY_TOKEN", "").strip() or None
        return {"account_id": env_ids[0], "gateway_id": env_ids[1],
                "token": token, "source": "environment"}
    return None


def gateway_view(conn) -> dict:
    config = gateway_config(conn)
    if config is None:
        return {"configured": False, "source": None,
                "account_id": None, "gateway_id": None,
                "token_configured": False, "token_masked": None,
                "providers": list(GATEWAY_PROVIDER_IDS)}
    if config["source"] == "environment" and auth.auth_required():
        # Do not disclose the operator gateway ids or token mask
        # to every account.
        return {"configured": True, "source": "environment",
                "account_id": None, "gateway_id": None,
                "token_configured": config["token"] is not None,
                "token_masked": None,
                "providers": list(GATEWAY_PROVIDER_IDS)}
    token = config["token"]
    return {
        "configured": True,
        "source": config["source"],
        "account_id": config["account_id"],
        "gateway_id": config["gateway_id"],
        "token_configured": token is not None,
        "token_masked": mask_key(token) if token else None,
        "providers": list(GATEWAY_PROVIDER_IDS),
    }


def gateway_base_url(provider_id: str, gateway: dict) -> str | None:
    suffix = GATEWAY_PATHS.get(provider_id)
    if suffix is None:
        return None
    ids = _valid_gateway_ids(gateway.get("account_id"),
                             gateway.get("gateway_id"))
    if ids is None:
        raise LlmError("AI gateway setting is not valid.")
    return ("https://gateway.ai.cloudflare.com/v1/"
            f"{ids[0]}/{ids[1]}/{suffix}")


# ---------------------------------------------------------------------------
# Routing configuration
# ---------------------------------------------------------------------------

def valid_model_name(model: object) -> bool:
    return (
        isinstance(model, str)
        and 1 <= len(model) <= 200
        and _MODEL_RE.match(model) is not None
        and ".." not in model
        and not model.endswith(("/", ":"))
    )


def parse_candidate(candidate: object) -> tuple[str, str] | None:
    """Split "provider:model", or return None when invalid.

    The provider part must be a known, non-retired provider. The
    model part is checked by charset only, because model catalogs
    change faster than this code; a name that no longer exists
    fails with 404 at call time and falls back.
    """
    if not isinstance(candidate, str) or ":" not in candidate:
        return None
    provider_id, _, model = candidate.partition(":")
    provider = PROVIDERS.get(provider_id)
    if provider is None or provider.deprecated:
        return None
    if not valid_model_name(model):
        return None
    if provider_id == "gemini" and not gemini.valid_model_name(model):
        return None
    return provider_id, model


def _clamp_attempts(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        return DEFAULT_MAX_ATTEMPTS
    return max(1, min(MAX_ATTEMPTS_LIMIT, value))


def default_routing() -> dict:
    return {
        "preset": DEFAULT_PRESET,
        "max_attempts": DEFAULT_MAX_ATTEMPTS,
        "purposes": {
            purpose: list(PRESET_CANDIDATES[DEFAULT_PRESET])
            for purpose in PURPOSES
        },
        "gemini_models": list(GEMINI_FREE_MODELS),
        "gemini_max_attempts": GEMINI_DEFAULT_MAX_ATTEMPTS,
    }


def validate_routing(value: object) -> dict | None:
    """Validate a routing config. Return a clean copy or None.

    Strict on purpose: unknown keys, unknown providers, retired
    providers, bad model names, and out-of-range attempt limits
    are all rejected, so a broken config can never be saved.
    """
    if not isinstance(value, dict):
        return None
    if not set(value) <= {
        "preset", "max_attempts", "purposes",
        "gemini_models", "gemini_max_attempts",
    }:
        return None
    preset = value.get("preset", DEFAULT_PRESET)
    if preset not in PRESETS and preset != "custom":
        return None
    max_attempts = value.get("max_attempts", DEFAULT_MAX_ATTEMPTS)
    if (
        isinstance(max_attempts, bool)
        or not isinstance(max_attempts, int)
        or not 1 <= max_attempts <= MAX_ATTEMPTS_LIMIT
    ):
        return None
    gemini_max = value.get("gemini_max_attempts",
                           GEMINI_DEFAULT_MAX_ATTEMPTS)
    if (
        isinstance(gemini_max, bool)
        or not isinstance(gemini_max, int)
        or not 1 <= gemini_max <= MAX_ATTEMPTS_LIMIT
    ):
        return None
    gemini_models = value.get("gemini_models", list(GEMINI_FREE_MODELS))
    if (
        not isinstance(gemini_models, list)
        or len(gemini_models) > MAX_ATTEMPTS_LIMIT
        or any(not gemini.valid_model_name(name) for name in gemini_models)
    ):
        return None
    purposes_in = value.get("purposes", {})
    if not isinstance(purposes_in, dict) or not set(purposes_in) <= set(PURPOSES):
        return None
    purposes: dict[str, list[str]] = {}
    for purpose in PURPOSES:
        candidates = purposes_in.get(purpose)
        if candidates is None:
            base = PRESET_CANDIDATES.get(preset, PRESET_CANDIDATES[DEFAULT_PRESET])
            purposes[purpose] = list(base)
            continue
        if (
            not isinstance(candidates, list)
            or len(candidates) > 20
            or any(parse_candidate(item) is None for item in candidates)
        ):
            return None
        # Drop exact duplicates, keep the user's order.
        purposes[purpose] = list(dict.fromkeys(candidates))
    return {
        "preset": preset,
        "max_attempts": max_attempts,
        "purposes": purposes,
        "gemini_models": list(dict.fromkeys(gemini_models)),
        "gemini_max_attempts": gemini_max,
    }


def get_routing(conn) -> dict:
    stored = _read_setting(conn, ROUTING_SETTING)
    clean = validate_routing(stored) if stored is not None else None
    return clean if clean is not None else default_routing()


def get_last_used(conn) -> dict | None:
    value = _read_setting(conn, LAST_USED_SETTING)
    if not isinstance(value, dict):
        return None
    provider_id = value.get("provider")
    model = value.get("model")
    if provider_id not in PROVIDERS or not valid_model_name(model):
        return None
    return {
        "provider": provider_id,
        "model": model,
        "purpose": value.get("purpose") if value.get("purpose") in PURPOSES else None,
        "at": value.get("at") if isinstance(value.get("at"), str) else None,
        "via_gateway": value.get("via_gateway") is True,
    }


# ---------------------------------------------------------------------------
# OpenAI-compatible client
# ---------------------------------------------------------------------------

class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Refuse redirects, so the key can never reach another host."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_OPENER = urllib.request.build_opener(
    _NoRedirect, urllib.request.ProxyHandler({}))


def _urlopen(request, timeout: float):
    """Network seam. Tests replace this; nothing else calls out."""
    return _OPENER.open(request, timeout=timeout)


def build_base_url(provider: Provider, params: dict) -> str:
    """Build the fixed base URL, validating extra parameters."""
    if provider.base_url is None:
        raise LlmError("This provider does not use a base URL.")
    if "{account_id}" in provider.base_url:
        account_id = params.get("account_id", "")
        if not isinstance(account_id, str) or not _ACCOUNT_ID_RE.match(account_id):
            raise LlmError(
                "Cloudflare account ID is not set or not valid. "
                "Add it in Settings."
            )
        return provider.base_url.replace("{account_id}", account_id.lower())
    return provider.base_url


def _extract_text(data: object) -> str:
    try:
        content = data["choices"][0]["message"]["content"]  # type: ignore[index]
    except (KeyError, IndexError, TypeError, AttributeError):
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        # Some providers return content as a list of parts.
        parts = [
            part.get("text", "")
            for part in content
            if isinstance(part, dict) and part.get("type") in (None, "text")
        ]
        return "".join(parts)
    return ""


def call_openai_compatible(
    provider: Provider,
    api_key: str,
    model: str,
    prompt: str,
    json_mode: bool = False,
    params: dict | None = None,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
    gateway: dict | None = None,
) -> str:
    """One chat completion call. Raises LlmError with a safe message."""
    base_url = build_base_url(provider, params or {})
    if gateway:
        gateway_url = gateway_base_url(provider.id, gateway)
        if gateway_url:
            base_url = gateway_url
    text_prompt = prompt
    body: dict = {
        "model": model,
        "messages": [{"role": "user", "content": text_prompt}],
        "max_tokens": 4096,
        "stream": False,
    }
    if json_mode and provider.json_mode:
        body["response_format"] = {"type": "json_object"}
    elif json_mode:
        body["messages"][0]["content"] = (
            prompt
            + "\n\nAnswer with one valid JSON object only. "
            "Do not add explanations or code fences."
        )
    request = urllib.request.Request(
        f"{base_url}/chat/completions",
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    # Unredirected header plus a no-redirect opener: the key is only
    # ever sent to the fixed provider host above.
    request.add_unredirected_header("Authorization", f"Bearer {api_key}")
    if gateway and gateway.get("token") and \
            gateway_base_url(provider.id, gateway):
        request.add_unredirected_header(
            "cf-aig-authorization", f"Bearer {gateway['token']}")
    try:
        with _urlopen(request, timeout=timeout) as response:
            raw = response.read(_MAX_RESPONSE_BYTES + 1)
        if len(raw) > _MAX_RESPONSE_BYTES:
            raise LlmError("AI returned an unreadable answer.", retryable=True)
        data = json.loads(raw.decode("utf-8"))
    except urllib.error.HTTPError as exc:
        # Includes 3xx, because redirects are refused above.
        raise LlmError(
            f"AI request failed ({exc.code}).",
            status_code=exc.code,
            retryable=exc.code in _RETRYABLE_CODES,
        ) from None
    except (urllib.error.URLError, TimeoutError, OSError):
        raise LlmError(
            "Could not connect to the AI service.", retryable=True
        ) from None
    except (ValueError, UnicodeDecodeError):
        raise LlmError("AI returned an unreadable answer.", retryable=True) \
            from None
    text = _extract_text(data)
    if not text.strip():
        raise LlmError("AI returned an empty answer.", retryable=True)
    return text


# ---------------------------------------------------------------------------
# Fallback router
# ---------------------------------------------------------------------------

def _record_last_used(conn, provider_id: str, model: str, purpose: str,
                      via_gateway: bool = False) -> None:
    # No commit or rollback here: the connection belongs to the
    # caller, and committing would also commit the caller's other
    # pending writes. get_connection() commits on exit.
    try:
        _write_setting(conn, LAST_USED_SETTING, {
            "provider": provider_id,
            "model": model,
            "purpose": purpose,
            "at": datetime.now(timezone.utc).isoformat(),
            "via_gateway": via_gateway,
        })
    except Exception:
        # Recording must never fail a successful AI call.
        pass


def call_llm(conn, purpose: str, prompt: str,
             json_mode: bool = False) -> tuple[str, dict]:
    """Call the best available provider for one purpose.

    Returns (text, meta) where meta is
    {"provider": id, "model": name, "attempts": [...]} and each
    attempt is {"provider": id, "model": name, "status": HTTP
    status, None for a connection problem, or "ok"}. The history
    contains no secrets and no prompt text.

    Raises LlmError with a user-safe message when every candidate
    fails or no candidate has a key. Integration code should turn
    that into an HTTP error the same way ai.call_ai does today.
    """
    if purpose not in PURPOSES:
        purpose = "general"
    routing = get_routing(conn)
    candidates = routing["purposes"].get(purpose) or []
    # Load every candidate key/params up front and commit, so no
    # SQLite transaction (or write lock from a legacy-key
    # migration) is held across the network calls below.
    preloaded: dict[str, tuple[str | None, dict, str | None]] = {}
    for candidate in candidates:
        parsed_pre = parse_candidate(candidate)
        if parsed_pre is not None and parsed_pre[0] not in preloaded:
            key_pre, source_pre = resolve_provider_key(conn, parsed_pre[0])
            preloaded[parsed_pre[0]] = (
                key_pre,
                provider_params(conn, parsed_pre[0]),
                source_pre,
            )

    def gateway_for(provider_id: str):
        # An operator (environment) key must never travel through
        # a user-configured gateway: the user would gain gateway
        # observability over traffic billed to the operator.
        if not gateway:
            return None
        source = preloaded.get(provider_id, (None, {}, None))[2]
        if source == "environment" and gateway["source"] == "stored":
            return None
        return gateway
    gateway = gateway_config(conn)
    try:
        conn.commit()
    except Exception:
        pass
    max_attempts = _clamp_attempts(routing["max_attempts"])
    deadline = time.monotonic() + DEFAULT_DEADLINE_SECONDS
    attempts: list[dict] = []
    last_error: LlmError | None = None
    tried_any = False

    for index, candidate in enumerate(candidates):
        if len(attempts) >= max_attempts:
            break
        parsed = parse_candidate(candidate)
        if parsed is None:
            continue
        provider_id, model = parsed
        provider = PROVIDERS[provider_id]
        api_key = preloaded.get(provider_id, (None, {}, None))[0]
        if not api_key:
            continue
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        if tried_any:
            time.sleep(min(_BACKOFF_SECONDS, max(0.0, remaining)))
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
        tried_any = True
        timeout = min(DEFAULT_TIMEOUT_SECONDS, remaining)
        try:
            if provider_id == "gemini":
                # The candidate model goes first; the configured
                # Gemini order follows it. Without a configured
                # order, gemini.py uses its built-in fallback list.
                configured = routing["gemini_models"]
                models = (
                    [model] + [name for name in configured if name != model]
                    if configured else None
                )
                # Inner Gemini attempts count toward the total
                # limit, but keep one attempt for a later candidate
                # so Gemini cannot starve the other providers.
                later_ready = any(
                    (parsed_later := parse_candidate(later)) is not None
                    and preloaded.get(parsed_later[0], (None, {}, None))[0]
                    for later in candidates[index + 1:]
                )
                inner_limit = max(1, min(
                    routing["gemini_max_attempts"],
                    max_attempts - len(attempts) - (1 if later_ready else 0),
                ))
                text, meta = gemini.generate_text_with_meta(
                    api_key,
                    prompt,
                    json_mode=json_mode,
                    model=model,
                    models=models,
                    max_attempts=inner_limit,
                    timeout=timeout,
                    deadline=deadline,
                    gateway=gateway_for(provider_id),
                )
                for inner in meta["attempts"]:
                    attempts.append({
                        "provider": "gemini",
                        "model": inner["model"],
                        "status": inner["status"],
                    })
                used_model = meta["model"]
            else:
                text = call_openai_compatible(
                    provider,
                    api_key,
                    model,
                    prompt,
                    json_mode=json_mode,
                    params=preloaded.get(provider_id, (None, {}, None))[1],
                    timeout=timeout,
                    gateway=gateway_for(provider_id),
                )
                attempts.append({
                    "provider": provider_id,
                    "model": model,
                    "status": "ok",
                })
                used_model = model
        except gemini.AiError as exc:
            for inner in exc.attempts or [{"model": model,
                                            "status": exc.status_code}]:
                attempts.append({
                    "provider": "gemini",
                    "model": inner["model"],
                    "status": inner["status"],
                })
            error = LlmError(str(exc), status_code=exc.status_code,
                             retryable=exc.retryable)
            error.attempts = list(attempts)
            if not exc.retryable:
                raise error from None
            last_error = error
            continue
        except LlmError as exc:
            attempts.append({
                "provider": provider_id,
                "model": model,
                "status": exc.status_code,
            })
            exc.attempts = list(attempts)
            if not exc.retryable:
                raise
            last_error = exc
            continue
        via_gateway = bool(gateway_for(provider_id)) and \
            provider_id in GATEWAY_PROVIDER_IDS
        _record_last_used(conn, provider_id, used_model, purpose,
                          via_gateway=via_gateway)
        return text, {
            "provider": provider_id,
            "model": used_model,
            "attempts": attempts,
            "via_gateway": via_gateway,
        }

    if last_error is not None:
        last_error.attempts = attempts
        raise last_error
    if not tried_any:
        error = LlmError(
            "AI is not set up. Add an API key in Settings."
        )
        error.attempts = attempts
        raise error
    error = LlmError("AI request timed out.", retryable=True)
    error.attempts = attempts
    raise error


# ---------------------------------------------------------------------------
# Settings API
# ---------------------------------------------------------------------------

def _provider_view(conn, provider: Provider) -> dict:
    status = key_status(conn, provider.id)
    return {
        "id": provider.id,
        "name": provider.name,
        "models": list(provider.models),
        "free_tier": provider.free_tier,
        "free_tier_trains": provider.free_tier_trains,
        "training_note": provider.training_note,
        "key_help": provider.key_help,
        "docs_url": provider.docs_url,
        "deprecated": provider.deprecated,
        "extra_params": list(provider.extra_params),
        "configured": status["configured"],
        "source": status["source"],
        "masked": status["masked"],
        "params": status["params"],
    }


def settings_view(conn) -> dict:
    return {
        "providers": [
            _provider_view(conn, provider) for provider in PROVIDERS.values()
        ],
        "routing": get_routing(conn),
        "presets": {
            name: list(candidates)
            for name, candidates in PRESET_CANDIDATES.items()
        },
        "purposes": list(PURPOSES),
        "last_used": get_last_used(conn),
        "gateway": gateway_view(conn),
    }


@router.get("")
def read_llm_settings() -> dict:
    with get_connection() as conn:
        return settings_view(conn)


def _valid_key_value(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    cleaned = value.strip()
    if (
        not cleaned
        or len(cleaned) > 512
        or any(not 33 <= ord(ch) <= 126 for ch in cleaned)
    ):
        return None
    return cleaned


def _valid_params(provider: Provider, value: object) -> dict | None:
    """Validate extra params. Unknown names are rejected, so a
    base_url or similar field can never be smuggled in."""
    if value is None:
        return {}
    if not isinstance(value, dict):
        return None
    if not set(value) <= set(provider.extra_params):
        return None
    params: dict[str, str] = {}
    for name in provider.extra_params:
        raw = value.get(name)
        if raw is None or raw == "":
            continue
        if name == "account_id":
            if not isinstance(raw, str) or not _ACCOUNT_ID_RE.match(raw.strip()):
                return None
            params[name] = raw.strip().lower()
        else:  # pragma: no cover - no other params exist today
            return None
    return params


@router.put("/keys/{provider_id}")
async def save_provider_key(provider_id: str, request: Request) -> dict:
    provider = PROVIDERS.get(provider_id)
    if provider is None:
        raise HTTPException(status_code=404, detail="Unknown provider.")
    if provider.deprecated:
        raise HTTPException(
            status_code=422,
            detail="This provider has been retired and cannot be used.",
        )
    # Parse by hand so a validation error can never echo the key.
    try:
        payload = await security.read_json_capped(request, 4096)
    except ValueError:
        raise HTTPException(
            status_code=413, detail="Request body is too large."
        ) from None
    if not isinstance(payload, dict) or not set(payload) <= {"api_key", "params"}:
        raise HTTPException(status_code=422, detail="Request is not valid.")
    api_key = _valid_key_value(payload.get("api_key"))
    if api_key is None:
        raise HTTPException(status_code=422, detail="API key is not valid.")
    params = _valid_params(provider, payload.get("params"))
    if params is None:
        raise HTTPException(
            status_code=422, detail="Provider settings are not valid."
        )
    if provider.extra_params and any(
        name not in params for name in provider.extra_params
    ):
        raise HTTPException(
            status_code=422,
            detail="This provider also needs its account ID.",
        )
    with get_connection() as conn:
        if provider_id == "gemini":
            # Same storage as app/ai.py, so both screens agree.
            _write_setting(conn, GEMINI_KEY_SETTING, security.encrypt_secret(
                api_key, context=GEMINI_KEY_SETTING
            ))
        else:
            setting = _key_setting(provider_id)
            _write_setting(conn, setting, security.encrypt_secret(
                api_key, context=setting
            ))
        if provider.extra_params:
            _write_setting(conn, _params_setting(provider_id), params)
        result = _provider_view(conn, provider)
    auth.audit(
        "llm_key_set", db.current_user_id(), auth.client_ip(request),
        detail=provider_id,
    )
    return result


@router.delete("/keys/{provider_id}")
def delete_provider_key(provider_id: str, request: Request) -> dict:
    provider = PROVIDERS.get(provider_id)
    if provider is None:
        raise HTTPException(status_code=404, detail="Unknown provider.")
    with get_connection() as conn:
        if provider_id == "gemini":
            conn.execute(
                "DELETE FROM settings WHERE key = ?", (GEMINI_KEY_SETTING,)
            )
        else:
            conn.execute(
                "DELETE FROM settings WHERE key = ?",
                (_key_setting(provider_id),),
            )
        conn.execute(
            "DELETE FROM settings WHERE key = ?",
            (_params_setting(provider_id),),
        )
        # An environment Gemini key may still be active.
        result = _provider_view(conn, provider)
    auth.audit(
        "llm_key_deleted", db.current_user_id(), auth.client_ip(request),
        detail=provider_id,
    )
    return result


@router.put("/routing")
async def save_routing(request: Request) -> dict:
    try:
        payload = await security.read_json_capped(request, 32768)
    except ValueError:
        raise HTTPException(
            status_code=413, detail="Request body is too large."
        ) from None
    clean = validate_routing(payload)
    if clean is None:
        raise HTTPException(
            status_code=422, detail="Routing settings are not valid."
        )
    with get_connection() as conn:
        _write_setting(conn, ROUTING_SETTING, clean)
        result = settings_view(conn)
    auth.audit(
        "llm_routing_updated", db.current_user_id(), auth.client_ip(request)
    )
    return result


@router.put("/gateway")
async def save_gateway(request: Request) -> dict:
    """Save the per-user Cloudflare AI Gateway route.

    Body: {account_id, gateway_id, token?}. The token is optional
    (only an authenticated gateway needs one) and is stored
    encrypted. Sending an empty token keeps the stored one;
    DELETE removes the whole gateway setting."""
    try:
        payload = await security.read_json_capped(request, 4096)
    except ValueError:
        raise HTTPException(
            status_code=413, detail="Request body is too large."
        ) from None
    if not isinstance(payload, dict) or \
            not set(payload) <= {"account_id", "gateway_id", "token",
                                 "clear_token"}:
        raise HTTPException(status_code=422, detail="Request is not valid.")
    ids = _valid_gateway_ids(payload.get("account_id"),
                             payload.get("gateway_id"))
    if ids is None:
        raise HTTPException(
            status_code=422,
            detail="Account ID must be 32 hex characters and gateway "
                   "ID must be lowercase letters, digits, and hyphens.",
        )
    token = payload.get("token")
    if token is not None and token != "":
        token = _valid_key_value(token)
        if token is None:
            raise HTTPException(
                status_code=422, detail="Gateway token is not valid.")
    with get_connection() as conn:
        old_ids = _valid_gateway_ids(
            _read_setting(conn, GATEWAY_ACCOUNT_SETTING),
            _read_setting(conn, GATEWAY_ID_SETTING))
        _write_setting(conn, GATEWAY_ACCOUNT_SETTING, ids[0])
        _write_setting(conn, GATEWAY_ID_SETTING, ids[1])
        if payload.get("clear_token") is True or (
            old_ids != ids and not token
        ):
            # The stored token belongs to the old gateway target.
            # Never forward it to a different account/gateway.
            conn.execute(
                "DELETE FROM settings WHERE key = ?",
                (GATEWAY_TOKEN_SETTING,))
        if token:
            _write_setting(conn, GATEWAY_TOKEN_SETTING,
                           security.encrypt_secret(
                               token, context=GATEWAY_TOKEN_SETTING))
        result = gateway_view(conn)
    auth.audit("llm_gateway_set", db.current_user_id(),
               auth.client_ip(request))
    return result


@router.delete("/gateway")
def delete_gateway(request: Request) -> dict:
    with get_connection() as conn:
        for setting in (GATEWAY_ACCOUNT_SETTING, GATEWAY_ID_SETTING,
                        GATEWAY_TOKEN_SETTING):
            conn.execute(
                "DELETE FROM settings WHERE key = ?", (setting,))
        result = gateway_view(conn)
    auth.audit("llm_gateway_deleted", db.current_user_id(),
               auth.client_ip(request))
    return result


def _classify_test_error(status_code) -> str:
    if status_code == 429:
        return "rate_limited"
    if status_code in (500, 502, 503, 504):
        return "busy"
    if status_code in (400, 401, 403):
        return "invalid_key"
    return "error"


@router.post("/keys/{provider_id}/test")
def test_provider_key(provider_id: str, request: Request) -> dict:
    """One minimal request with the saved key.

    Returns a safe status word only: ok, busy, rate_limited,
    invalid_key, not_configured, or error. The key and the
    upstream response body are never returned or logged. This
    sends a tiny prompt, so it uses a little provider quota.
    """
    provider = PROVIDERS.get(provider_id)
    if provider is None or provider.deprecated or not provider.models:
        raise HTTPException(status_code=404, detail="Unknown provider.")
    limit, window = security.RATE_LIMITS["llm_test"]
    retry = security.rate_limiter.check(
        "llm_test",
        str(db.current_user_id() or auth.client_ip(request)),
        limit, window)
    if retry is not None:
        raise HTTPException(
            status_code=429,
            detail="Too many connection tests. Try again later.",
            headers={"Retry-After": str(retry)})
    with get_connection() as conn:
        api_key, key_source = resolve_provider_key(conn, provider_id)
        params = provider_params(conn, provider_id)
        gateway = gateway_config(conn)
        if key_source == "environment" and gateway and \
                gateway["source"] == "stored":
            gateway = None
        conn.commit()
    model = provider.models[0]
    via_gateway = bool(gateway) and provider_id in GATEWAY_PROVIDER_IDS
    if not api_key:
        return {"ok": False, "status": "not_configured",
                "provider": provider_id, "model": model,
                "via_gateway": via_gateway}
    status = "ok"
    try:
        if provider_id == "gemini":
            gemini.generate_text_with_meta(
                api_key, "Reply with OK.", model=model,
                models=[model], max_attempts=1, timeout=20,
                gateway=gateway)
        else:
            call_openai_compatible(
                provider, api_key, model, "Reply with OK.",
                params=params, timeout=20, gateway=gateway)
    except gemini.AiError as exc:
        status = _classify_test_error(exc.status_code)
    except LlmError as exc:
        status = _classify_test_error(exc.status_code)
    except Exception:
        status = "error"
    auth.audit("llm_connection_test", db.current_user_id(),
               auth.client_ip(request),
               detail=f"{provider_id}:{status}")
    return {"ok": status == "ok", "status": status,
            "provider": provider_id, "model": model,
            "via_gateway": via_gateway}
