"""Tests for multi-provider LLM fallback (app/llm_providers.py)
and Gemini model fallback (app/gemini.py).

All network access is mocked. No real key is used anywhere; the
fake keys below only check that secrets never leak into responses,
errors, exports, or attempt history.
"""

import io
import json
import os
import tempfile
import urllib.error

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

_INITIAL_DB = os.path.join(tempfile.gettempdir(), "study_agent_ai_bootstrap.db")
os.environ["DATABASE_PATH"] = _INITIAL_DB

from app import db, gemini, llm_providers, security  # noqa: E402
from app.db import get_connection, init_db  # noqa: E402

FAKE_KEY = "fake-provider-key-9876"
ACCOUNT_ID = "0123456789abcdef0123456789abcdef"


@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "test.db")
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_MODEL", raising=False)
    monkeypatch.setattr(llm_providers, "_BACKOFF_SECONDS", 0)
    init_db()
    # The router is not wired into main.py yet (integration step),
    # so mount it on a bare app here.
    app = FastAPI()
    app.include_router(llm_providers.router)
    with TestClient(app) as client:
        yield client


def save_key(client, provider, key=FAKE_KEY, params=None):
    body = {"api_key": key}
    if params is not None:
        body["params"] = params
    return client.put(f"/settings/llm/keys/{provider}", json=body)


def set_routing(client, purposes, **extra):
    body = {"preset": "custom", "purposes": purposes}
    body.update(extra)
    return client.put("/settings/llm/routing", json=body)


class FakeResponse:
    def __init__(self, payload):
        self._raw = json.dumps(payload).encode()

    def read(self, _limit=-1):
        return self._raw

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def ok_payload(text="hello"):
    return {"choices": [{"message": {"content": text}}]}


def http_error(request, code, body=b"upstream secret detail"):
    return urllib.error.HTTPError(
        request.full_url, code, "err", {}, io.BytesIO(body)
    )


# ---------------------------------------------------------------------------
# Provider registry and settings view
# ---------------------------------------------------------------------------

def test_settings_view_lists_providers_without_keys(env):
    body = env.get("/settings/llm").json()
    ids = [p["id"] for p in body["providers"]]
    assert ids == [
        "gemini", "openrouter", "groq", "cerebras", "cloudflare",
        "mistral", "cohere", "github_models", "nvidia_nim",
        "huggingface", "vercel_ai_gateway",
    ]
    for provider in body["providers"]:
        assert provider["configured"] is False
        assert provider["masked"] is None
        assert provider["free_tier"]
        assert provider["training_note"]
        assert provider["key_help"]
    github = next(p for p in body["providers"] if p["id"] == "github_models")
    assert github["deprecated"] is True
    assert "2026-07-30" in github["free_tier"]
    # Retired provider is in no preset and no default routing.
    for candidates in body["presets"].values():
        assert not any(c.startswith("github_models:") for c in candidates)
    for candidates in body["routing"]["purposes"].values():
        assert not any(c.startswith("github_models:") for c in candidates)
    assert body["last_used"] is None


def test_training_flags(env):
    body = env.get("/settings/llm").json()
    flags = {p["id"]: p["free_tier_trains"] for p in body["providers"]}
    assert flags["gemini"] is True
    assert flags["cohere"] is True
    assert flags["mistral"] is True
    assert flags["groq"] is False
    assert flags["cerebras"] is False
    assert flags["cloudflare"] is False
    assert flags["nvidia_nim"] is False
    assert flags["openrouter"] is None
    assert flags["huggingface"] is None
    assert flags["vercel_ai_gateway"] is None


# ---------------------------------------------------------------------------
# Key storage: encryption, masking, no echo, delete
# ---------------------------------------------------------------------------

def test_key_saved_encrypted_and_masked(env):
    res = save_key(env, "groq")
    assert res.status_code == 200
    assert res.json()["configured"] is True
    assert res.json()["masked"].endswith("9876")
    assert FAKE_KEY not in res.text
    assert FAKE_KEY not in env.get("/settings/llm").text
    with get_connection() as conn:
        row = conn.execute(
            "SELECT value FROM settings WHERE key = 'llm_api_key_groq'"
        ).fetchone()
    stored = json.loads(row[0])
    assert FAKE_KEY not in stored
    assert security.is_encrypted(stored)
    assert security.decrypt_secret(stored, context="llm_api_key_groq") == FAKE_KEY
    # The ciphertext is bound to its provider context.
    with pytest.raises(ValueError):
        security.decrypt_secret(stored, context="llm_api_key_cohere")


def test_key_delete(env):
    save_key(env, "groq")
    res = env.delete("/settings/llm/keys/groq")
    assert res.json()["configured"] is False
    assert res.json()["masked"] is None


def test_gemini_key_uses_existing_storage(env, monkeypatch):
    res = save_key(env, "gemini")
    assert res.json()["configured"] is True
    with get_connection() as conn:
        row = conn.execute(
            "SELECT value FROM settings WHERE key = 'gemini_api_key'"
        ).fetchone()
        assert row is not None
        from app import ai
        key, source = ai.resolve_api_key(conn)
    assert (key, source) == (FAKE_KEY, "stored")
    # Environment fallback still shows after deleting the stored key.
    monkeypatch.setenv("GEMINI_API_KEY", "env-key-1111")
    res = env.delete("/settings/llm/keys/gemini")
    assert res.json()["source"] == "environment"
    assert res.json()["masked"].endswith("1111")


def test_invalid_key_never_echoed(env):
    for bad in ["", "has space in it", "x" * 600, 12345]:
        res = env.put("/settings/llm/keys/groq", json={"api_key": bad})
        assert res.status_code == 422
        if isinstance(bad, str) and bad.strip():
            assert bad.strip() not in res.text
    # Unknown fields (for example a smuggled base_url) are rejected.
    res = env.put(
        "/settings/llm/keys/groq",
        json={"api_key": FAKE_KEY, "base_url": "https://evil.example.com"},
    )
    assert res.status_code == 422
    assert "evil.example.com" not in res.text
    assert FAKE_KEY not in res.text


def test_unknown_and_retired_provider_key_rejected(env):
    assert save_key(env, "nope").status_code == 404
    res = save_key(env, "github_models")
    assert res.status_code == 422
    assert FAKE_KEY not in res.text
    # Delete still works for cleanup.
    assert env.delete("/settings/llm/keys/github_models").status_code == 200
    assert env.delete("/settings/llm/keys/nope").status_code == 404


def test_cloudflare_account_id_validation(env):
    # Missing account id.
    assert save_key(env, "cloudflare").status_code == 422
    # Hostile account ids cannot move the request to another host.
    for bad in ["../evil", "evil.example.com", "a" * 31, "g" * 32,
                ACCOUNT_ID + "/../../x", ""]:
        res = save_key(env, "cloudflare", params={"account_id": bad})
        assert res.status_code == 422, bad
        assert FAKE_KEY not in res.text
    # Unknown param names are rejected (no base_url smuggling).
    res = save_key(
        env, "cloudflare",
        params={"account_id": ACCOUNT_ID, "base_url": "https://evil.example.com"},
    )
    assert res.status_code == 422
    res = save_key(env, "cloudflare", params={"account_id": ACCOUNT_ID.upper()})
    assert res.status_code == 200
    assert res.json()["params"] == {"account_id": ACCOUNT_ID}
    provider = llm_providers.PROVIDERS["cloudflare"]
    url = llm_providers.build_base_url(provider, {"account_id": ACCOUNT_ID})
    assert url == (
        "https://api.cloudflare.com/client/v4/accounts/"
        f"{ACCOUNT_ID}/ai/v1"
    )
    with pytest.raises(llm_providers.LlmError):
        llm_providers.build_base_url(provider, {"account_id": "../evil"})


def test_plain_text_stored_key_is_ignored(env):
    with get_connection() as conn:
        conn.execute(
            "INSERT INTO settings (key, value) VALUES (?, ?)",
            ("llm_api_key_groq", json.dumps(FAKE_KEY)),
        )
        key, source = llm_providers.resolve_provider_key(conn, "groq")
    assert (key, source) == (None, None)


# ---------------------------------------------------------------------------
# Routing validation and presets
# ---------------------------------------------------------------------------

def test_routing_validation(env):
    good = set_routing(
        env, {"tutor": ["groq:openai/gpt-oss-20b", "gemini:gemini-helium"]},
        max_attempts=3,
    )
    assert good.status_code == 200
    routing = good.json()["routing"]
    assert routing["max_attempts"] == 3
    assert routing["purposes"]["tutor"] == [
        "groq:openai/gpt-oss-20b", "gemini:gemini-helium",
    ]
    bad_bodies = [
        {"purposes": {"tutor": ["unknown:model"]}},
        {"purposes": {"tutor": ["github_models:openai/gpt-4o"]}},
        {"purposes": {"tutor": ["groq:../evil"]}},
        {"purposes": {"tutor": ["groq:/absolute"]}},
        {"purposes": {"tutor": ["groq:has space"]}},
        {"purposes": {"tutor": ["groq:"]}},
        {"purposes": {"tutor": ["no-colon"]}},
        {"purposes": {"unknown_purpose": ["groq:model"]}},
        {"preset": "nope"},
        {"max_attempts": 0},
        {"max_attempts": 25},
        {"max_attempts": "5"},
        {"gemini_models": ["../evil"]},
        {"gemini_max_attempts": 99},
        {"base_url": "https://evil.example.com"},
        {"purposes": {"tutor": ["groq:model"] * 21}},
    ]
    for body in bad_bodies:
        res = env.put("/settings/llm/routing", json=body)
        assert res.status_code == 422, body
        assert "evil.example.com" not in res.text


def test_presets(env):
    for preset in ("speed", "quality", "free"):
        res = env.put("/settings/llm/routing", json={"preset": preset})
        assert res.status_code == 200
        routing = res.json()["routing"]
        assert routing["preset"] == preset
        expected = llm_providers.PRESET_CANDIDATES[preset]
        for purpose in llm_providers.PURPOSES:
            assert routing["purposes"][purpose] == expected
    speed = llm_providers.PRESET_CANDIDATES["speed"]
    assert speed[0].startswith("groq:")
    assert any(c.startswith("cerebras:") for c in speed)
    quality = llm_providers.PRESET_CANDIDATES["quality"]
    assert quality[0] == "gemini:gemini-helium"
    assert any(c.startswith("openrouter:") for c in quality)


def test_broken_stored_routing_falls_back_to_default(env):
    with get_connection() as conn:
        conn.execute(
            "INSERT INTO settings (key, value) VALUES (?, ?)",
            ("llm_routing", json.dumps({"purposes": {"tutor": ["evil:x"]}})),
        )
        routing = llm_providers.get_routing(conn)
    assert routing["preset"] == llm_providers.DEFAULT_PRESET


# ---------------------------------------------------------------------------
# Fallback behavior (mocked network)
# ---------------------------------------------------------------------------

def scripted_urlopen(monkeypatch, script, seen=None):
    """script: list of status codes or ("ok", text), per call."""
    calls = {"count": 0}

    def fake(request, timeout=None):
        index = calls["count"]
        calls["count"] += 1
        if seen is not None:
            seen.append(request)
        action = script[min(index, len(script) - 1)]
        if isinstance(action, tuple):
            return FakeResponse(ok_payload(action[1]))
        raise http_error(request, action)

    monkeypatch.setattr(llm_providers, "_urlopen", fake)
    return calls


def test_fallback_503_then_success(env, monkeypatch):
    save_key(env, "groq")
    save_key(env, "cerebras")
    set_routing(env, {"tutor": [
        "groq:openai/gpt-oss-20b", "cerebras:gpt-oss-120b",
    ]})
    seen = []
    scripted_urlopen(monkeypatch, [503, ("ok", "answer")], seen)
    with get_connection() as conn:
        text, meta = llm_providers.call_llm(conn, "tutor", "question")
    assert text == "answer"
    assert meta["provider"] == "cerebras"
    assert meta["model"] == "gpt-oss-120b"
    assert meta["attempts"] == [
        {"provider": "groq", "model": "openai/gpt-oss-20b", "status": 503},
        {"provider": "cerebras", "model": "gpt-oss-120b", "status": "ok"},
    ]
    # Fixed hosts, key only in the unredirected Authorization header.
    assert seen[0].full_url == "https://api.groq.com/openai/v1/chat/completions"
    assert seen[1].full_url == "https://api.cerebras.ai/v1/chat/completions"
    for request in seen:
        assert FAKE_KEY not in request.full_url
        headers = {k.lower(): v for k, v in request.unredirected_hdrs.items()}
        assert headers.get("authorization") == f"Bearer {FAKE_KEY}"
    # Last used model is recorded and visible.
    last = env.get("/settings/llm").json()["last_used"]
    assert last["provider"] == "cerebras"
    assert last["model"] == "gpt-oss-120b"
    assert last["purpose"] == "tutor"


@pytest.mark.parametrize("code", [400, 401, 402, 403])
def test_config_errors_stop_at_once(env, monkeypatch, code):
    save_key(env, "groq")
    save_key(env, "cerebras")
    set_routing(env, {"general": [
        "groq:openai/gpt-oss-20b", "cerebras:gpt-oss-120b",
    ]})
    calls = scripted_urlopen(monkeypatch, [code, ("ok", "never")])
    with get_connection() as conn:
        with pytest.raises(llm_providers.LlmError) as excinfo:
            llm_providers.call_llm(conn, "general", "question")
    assert calls["count"] == 1
    assert excinfo.value.status_code == code
    assert len(excinfo.value.attempts) == 1
    # Neither the key nor the upstream body leaks into the error.
    assert FAKE_KEY not in str(excinfo.value)
    assert "upstream secret detail" not in str(excinfo.value)


@pytest.mark.parametrize("code", [404, 408, 429, 500, 502, 504])
def test_transient_errors_fall_back(env, monkeypatch, code):
    save_key(env, "groq")
    save_key(env, "cerebras")
    set_routing(env, {"general": [
        "groq:openai/gpt-oss-20b", "cerebras:gpt-oss-120b",
    ]})
    scripted_urlopen(monkeypatch, [code, ("ok", "answer")])
    with get_connection() as conn:
        text, meta = llm_providers.call_llm(conn, "general", "q")
    assert text == "answer"
    assert meta["attempts"][0]["status"] == code


def test_attempt_limit(env, monkeypatch):
    save_key(env, "groq")
    save_key(env, "cerebras")
    save_key(env, "cohere")
    set_routing(env, {"general": [
        "groq:openai/gpt-oss-20b",
        "cerebras:gpt-oss-120b",
        "cohere:command-a-03-2025",
    ]}, max_attempts=2)
    calls = scripted_urlopen(monkeypatch, [503, 503, ("ok", "never")])
    with get_connection() as conn:
        with pytest.raises(llm_providers.LlmError) as excinfo:
            llm_providers.call_llm(conn, "general", "q")
    assert calls["count"] == 2
    assert len(excinfo.value.attempts) == 2


def test_candidates_without_keys_are_skipped(env, monkeypatch):
    save_key(env, "cerebras")
    set_routing(env, {"general": [
        "groq:openai/gpt-oss-20b", "cerebras:gpt-oss-120b",
    ]})
    calls = scripted_urlopen(monkeypatch, [("ok", "answer")])
    with get_connection() as conn:
        text, meta = llm_providers.call_llm(conn, "general", "q")
    assert text == "answer"
    assert calls["count"] == 1
    assert meta["attempts"] == [
        {"provider": "cerebras", "model": "gpt-oss-120b", "status": "ok"}
    ]


def test_no_key_at_all(env, monkeypatch):
    calls = scripted_urlopen(monkeypatch, [("ok", "never")])
    with get_connection() as conn:
        with pytest.raises(llm_providers.LlmError) as excinfo:
            llm_providers.call_llm(conn, "tutor", "q")
    assert calls["count"] == 0
    assert "not set up" in str(excinfo.value)


def test_connection_error_and_empty_answer_fall_back(env, monkeypatch):
    save_key(env, "groq")
    save_key(env, "cerebras")
    save_key(env, "cohere")
    set_routing(env, {"general": [
        "groq:openai/gpt-oss-20b",
        "cerebras:gpt-oss-120b",
        "cohere:command-a-03-2025",
    ]})
    responses = [
        urllib.error.URLError("dns failed"),
        FakeResponse(ok_payload("   ")),
        FakeResponse(ok_payload("answer")),
    ]

    def fake(request, timeout=None):
        item = responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    monkeypatch.setattr(llm_providers, "_urlopen", fake)
    with get_connection() as conn:
        text, meta = llm_providers.call_llm(conn, "general", "q")
    assert text == "answer"
    assert [a["status"] for a in meta["attempts"]] == [None, None, "ok"]


def test_redirect_is_not_followed(env, monkeypatch):
    # The opener refuses redirects; a 302 surfaces as an error and
    # is not retryable, so the key never reaches another host.
    handler = llm_providers._NoRedirect()
    assert handler.redirect_request(None, None, 302, "Found", {},
                                    "https://evil.example.com/") is None
    save_key(env, "groq")
    set_routing(env, {"general": ["groq:openai/gpt-oss-20b"]})
    scripted_urlopen(monkeypatch, [302])
    with get_connection() as conn:
        with pytest.raises(llm_providers.LlmError) as excinfo:
            llm_providers.call_llm(conn, "general", "q")
    assert excinfo.value.status_code == 302
    assert excinfo.value.retryable is False


def test_json_mode_parameter_only_where_supported(env, monkeypatch):
    save_key(env, "groq")
    save_key(env, "openrouter")
    bodies = []

    def fake(request, timeout=None):
        bodies.append(json.loads(request.data.decode()))
        return FakeResponse(ok_payload("{}"))

    monkeypatch.setattr(llm_providers, "_urlopen", fake)
    set_routing(env, {"breakdown": ["groq:openai/gpt-oss-20b"]})
    with get_connection() as conn:
        llm_providers.call_llm(conn, "breakdown", "make json", json_mode=True)
    assert bodies[-1]["response_format"] == {"type": "json_object"}

    set_routing(env, {"breakdown": ["openrouter:openrouter/free"]})
    with get_connection() as conn:
        llm_providers.call_llm(conn, "breakdown", "make json", json_mode=True)
    assert "response_format" not in bodies[-1]
    assert "JSON" in bodies[-1]["messages"][0]["content"]


def test_cloudflare_call_url(env, monkeypatch):
    save_key(env, "cloudflare", params={"account_id": ACCOUNT_ID})
    set_routing(env, {"general": ["cloudflare:@cf/openai/gpt-oss-20b"]})
    seen = []
    scripted_urlopen(monkeypatch, [("ok", "answer")], seen)
    with get_connection() as conn:
        text, _meta = llm_providers.call_llm(conn, "general", "q")
    assert text == "answer"
    assert seen[0].full_url == (
        "https://api.cloudflare.com/client/v4/accounts/"
        f"{ACCOUNT_ID}/ai/v1/chat/completions"
    )


# ---------------------------------------------------------------------------
# Gemini model fallback
# ---------------------------------------------------------------------------

def gemini_ok(text="hello"):
    return {"candidates": [{"content": {"parts": [{"text": text}]}}]}


def scripted_gemini(monkeypatch, script, seen=None):
    calls = {"count": 0}

    def fake(request, timeout=None):
        index = calls["count"]
        calls["count"] += 1
        if seen is not None:
            seen.append(request.full_url)
        action = script[min(index, len(script) - 1)]
        if isinstance(action, tuple):
            return FakeResponse(gemini_ok(action[1]))
        if isinstance(action, Exception):
            raise action
        raise http_error(request, action)

    monkeypatch.setattr(gemini, "_urlopen", fake)
    return calls


def test_gemini_model_order(env):
    order = gemini.model_order()
    assert order[0] == "gemini-helium"
    assert order[1] == "gemini-4-hydrogen"
    assert "gemini-3.8-flash" in order
    assert "gemini-3.5-flash-lite" in order
    assert order[-1].startswith("gemma-")
    # Explicit list wins; invalid names are dropped, not fatal.
    assert gemini.model_order(models=["../evil", "gemini-3.8-flash"]) == [
        "gemini-3.8-flash"
    ]
    assert gemini.model_order(models=["../evil"])[0] == "gemini-helium"
    assert gemini.model_order(model="gemini-4-hydrogen")[0] == "gemini-4-hydrogen"


def test_gemini_fallback_on_503_and_429(env, monkeypatch):
    seen = []
    scripted_gemini(monkeypatch, [503, 429, ("ok", "answer")], seen)
    text, meta = gemini.generate_text_with_meta(FAKE_KEY, "q")
    assert text == "answer"
    assert meta["model"] == "gemini-3.8-flash"
    assert [a["status"] for a in meta["attempts"]] == [503, 429, "ok"]
    assert "gemini-helium:generateContent" in seen[0]
    assert "gemini-4-hydrogen:generateContent" in seen[1]
    for url in seen:
        assert FAKE_KEY not in url
        assert url.startswith("https://generativelanguage.googleapis.com/")


def test_gemini_404_model_gone_falls_back(env, monkeypatch):
    scripted_gemini(monkeypatch, [404, ("ok", "answer")])
    text, meta = gemini.generate_text_with_meta(FAKE_KEY, "q")
    assert text == "answer"
    assert meta["attempts"][0]["status"] == 404


@pytest.mark.parametrize("code", [400, 401, 403])
def test_gemini_config_errors_stop(env, monkeypatch, code):
    calls = scripted_gemini(monkeypatch, [code, ("ok", "never")])
    with pytest.raises(gemini.AiError) as excinfo:
        gemini.generate_text(FAKE_KEY, "q")
    assert calls["count"] == 1
    assert excinfo.value.status_code == code
    assert FAKE_KEY not in str(excinfo.value)
    assert "upstream secret detail" not in str(excinfo.value)


def test_gemini_timeout_falls_back_and_limit(env, monkeypatch):
    calls = scripted_gemini(
        monkeypatch, [TimeoutError("slow"), ("ok", "answer")]
    )
    assert gemini.generate_text(FAKE_KEY, "q") == "answer"
    assert calls["count"] == 2

    calls = scripted_gemini(monkeypatch, [503] * 10)
    with pytest.raises(gemini.AiError) as excinfo:
        gemini.generate_text(FAKE_KEY, "q", max_attempts=3)
    assert calls["count"] == 3
    assert len(excinfo.value.attempts) == 3


def test_call_llm_gemini_candidate_counts_inner_attempts(env, monkeypatch):
    save_key(env, "gemini")
    save_key(env, "groq")
    set_routing(env, {"tutor": [
        "gemini:gemini-helium", "groq:openai/gpt-oss-20b",
    ]}, max_attempts=3, gemini_max_attempts=5)
    # Gemini fails twice (inner fallback), then Groq answers.
    scripted_gemini(monkeypatch, [503, 503])
    scripted_urlopen(monkeypatch, [("ok", "answer")])
    with get_connection() as conn:
        text, meta = llm_providers.call_llm(conn, "tutor", "q")
    assert text == "answer"
    assert meta["provider"] == "groq"
    assert [a["provider"] for a in meta["attempts"]] == [
        "gemini", "gemini", "groq",
    ]


def test_call_llm_gemini_configured_model_order(env, monkeypatch):
    save_key(env, "gemini")
    set_routing(
        env, {"tutor": ["gemini:gemini-helium"]},
        gemini_models=["gemini-3.5-flash-lite"],
    )
    seen = []
    scripted_gemini(monkeypatch, [503, ("ok", "answer")], seen)
    with get_connection() as conn:
        text, meta = llm_providers.call_llm(conn, "tutor", "q")
    assert text == "answer"
    assert meta["model"] == "gemini-3.5-flash-lite"
    assert "gemini-helium:generateContent" in seen[0]
    assert "gemini-3.5-flash-lite:generateContent" in seen[1]


# ---------------------------------------------------------------------------
# Default order and Cloudflare AI Gateway
# ---------------------------------------------------------------------------

def test_default_routing_order_gemini_openrouter_others(env):
    body = env.get("/settings/llm").json()
    routing = body["routing"]
    assert routing["preset"] == "free"
    assert routing["max_attempts"] == 20
    assert routing["gemini_max_attempts"] == 8
    assert routing["gemini_models"] == llm_providers.GEMINI_FREE_MODELS
    assert len(routing["gemini_models"]) == 8
    for candidates in routing["purposes"].values():
        providers = [c.split(":")[0] for c in candidates]
        assert providers[0] == "gemini"
        # All OpenRouter free models come before other providers.
        assert providers[1:5] == ["openrouter"] * 4
        assert all(c.endswith(":free") or c == "openrouter:openrouter/free"
                   for c in candidates[1:5])
        assert providers[5:] == [
            "groq", "cerebras", "cloudflare", "mistral", "cohere",
            "nvidia_nim", "huggingface", "vercel_ai_gateway",
        ]
    assert body["presets"]["free"] == routing["purposes"]["general"]
    assert body["gateway"]["configured"] is False


def test_gateway_save_view_masked_and_encrypted(env):
    res = env.put("/settings/llm/gateway", json={
        "account_id": ACCOUNT_ID,
        "gateway_id": "my-gateway",
        "token": "fake-gateway-token-1234",
    })
    assert res.status_code == 200
    view = res.json()
    assert view["configured"] is True
    assert view["source"] == "stored"
    assert view["gateway_id"] == "my-gateway"
    assert view["token_configured"] is True
    assert view["token_masked"].endswith("1234")
    assert "fake-gateway-token" not in res.text
    with get_connection() as conn:
        stored = llm_providers._read_setting(
            conn, llm_providers.GATEWAY_TOKEN_SETTING)
    assert security.is_encrypted(stored)
    # Invalid ids cannot move the request to another host/path.
    for bad in ({"account_id": "../evil", "gateway_id": "ok"},
                {"account_id": ACCOUNT_ID, "gateway_id": "../evil"},
                {"account_id": ACCOUNT_ID, "gateway_id": "Has Space"},
                {"account_id": ACCOUNT_ID, "gateway_id": "ok",
                 "base_url": "https://evil.example.com"}):
        assert env.put("/settings/llm/gateway", json=bad).status_code == 422
    assert env.delete("/settings/llm/gateway").json()["configured"] is False


def test_gateway_routes_openrouter_and_gemini(env, monkeypatch):
    save_key(env, "openrouter")
    env.put("/settings/llm/gateway", json={
        "account_id": ACCOUNT_ID, "gateway_id": "my-gateway",
        "token": "fake-gateway-token-1234",
    })
    set_routing(env, {"tutor": ["openrouter:openrouter/free"]})
    seen = []
    scripted_urlopen(monkeypatch, [("ok", "answer")], seen)
    with get_connection() as conn:
        text, meta = llm_providers.call_llm(conn, "tutor", "q")
    assert text == "answer"
    assert meta["via_gateway"] is True
    assert seen[0].full_url == (
        "https://gateway.ai.cloudflare.com/v1/"
        f"{ACCOUNT_ID}/my-gateway/openrouter/chat/completions")
    headers = {k.lower(): v for k, v in seen[0].unredirected_hdrs.items()}
    assert headers["cf-aig-authorization"] == \
        "Bearer fake-gateway-token-1234"
    assert headers["authorization"] == f"Bearer {FAKE_KEY}"
    body = env.get("/settings/llm").json()
    assert body["last_used"]["via_gateway"] is True

    # Gemini through the gateway keeps its native path shape.
    seen_gemini = []

    def fake_gemini(request, timeout=None):
        seen_gemini.append(request)
        return FakeResponse({"candidates": [{"content": {"parts": [
            {"text": "hi"}]}}]})

    monkeypatch.setattr(gemini, "_urlopen", fake_gemini)
    text, meta = gemini.generate_text_with_meta(
        FAKE_KEY, "q",
        gateway={"account_id": ACCOUNT_ID, "gateway_id": "my-gateway",
                 "token": "fake-gateway-token-1234"})
    assert text == "hi"
    assert seen_gemini[0].full_url == (
        "https://gateway.ai.cloudflare.com/v1/"
        f"{ACCOUNT_ID}/my-gateway/google-ai-studio/v1beta/models/"
        "gemini-helium:generateContent")
    headers = {k.lower(): v
               for k, v in seen_gemini[0].unredirected_hdrs.items()}
    assert headers["x-goog-api-key"] == FAKE_KEY
    assert "cf-aig-authorization" in headers


def test_gateway_env_fallback_local_mode(env, monkeypatch):
    monkeypatch.setenv("CF_AI_GATEWAY_ACCOUNT_ID", ACCOUNT_ID)
    monkeypatch.setenv("CF_AI_GATEWAY_ID", "env-gateway")
    view = env.get("/settings/llm").json()["gateway"]
    assert view["configured"] is True
    assert view["source"] == "environment"
    # Providers without a gateway endpoint stay direct.
    assert llm_providers.gateway_base_url(
        "nvidia_nim", {"account_id": ACCOUNT_ID,
                       "gateway_id": "env-gateway"}) is None


def test_connection_test_ok_and_safe_errors(env, monkeypatch):
    # No key yet.
    res = env.post("/settings/llm/keys/openrouter/test")
    assert res.json()["status"] == "not_configured"
    save_key(env, "openrouter")
    scripted_urlopen(monkeypatch, [("ok", "OK")])
    res = env.post("/settings/llm/keys/openrouter/test")
    assert res.json() == {
        "ok": True, "status": "ok", "provider": "openrouter",
        "model": "openrouter/free", "via_gateway": False}
    assert FAKE_KEY not in res.text
    # Busy / rate limit / bad key are classified, with no key or
    # upstream body in the response.
    for code, expected in ((503, "busy"), (429, "rate_limited"),
                           (401, "invalid_key")):
        scripted_urlopen(monkeypatch, [code])
        res = env.post("/settings/llm/keys/openrouter/test")
        assert res.json()["status"] == expected
        assert res.json()["ok"] is False
        assert FAKE_KEY not in res.text
        assert "upstream secret detail" not in res.text
    assert env.post("/settings/llm/keys/nope/test").status_code == 404


def test_connection_test_gemini(env, monkeypatch):
    save_key(env, "gemini")
    seen = []

    def fake_gemini(request, timeout=None):
        seen.append(request)
        return FakeResponse({"candidates": [{"content": {"parts": [
            {"text": "OK"}]}}]})

    monkeypatch.setattr(gemini, "_urlopen", fake_gemini)
    res = env.post("/settings/llm/keys/gemini/test")
    assert res.json()["status"] == "ok"
    assert res.json()["model"] == "gemini-helium"
    assert FAKE_KEY not in res.text


def test_gateway_token_cleared_when_target_changes(env):
    env.put("/settings/llm/gateway", json={
        "account_id": ACCOUNT_ID, "gateway_id": "one",
        "token": "fake-gateway-token-1234"})
    # Same target, no token: kept.
    view = env.put("/settings/llm/gateway", json={
        "account_id": ACCOUNT_ID, "gateway_id": "one",
        "token": ""}).json()
    assert view["token_configured"] is True
    # Different target, no new token: old token must not follow.
    view = env.put("/settings/llm/gateway", json={
        "account_id": ACCOUNT_ID, "gateway_id": "two",
        "token": ""}).json()
    assert view["token_configured"] is False
