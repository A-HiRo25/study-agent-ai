"use client";

import Link from "next/link";

import { ChangeEvent, FormEvent, useCallback, useEffect, useState } from "react";
import { apiFetch } from "../api";
import SecuritySettings from "../security-settings";
import ApiKeyGuide from "../api-key-guide";
import {
  LanguagePref,
  MessageKey,
  ThemePref,
  PalettePref,
  BgPref,
  usePreferences,
} from "../i18n";

const STAGES = [7, 3, 1, 0];
const SCOPES = ["deadlines", "todo_status", "study_logs", "submission_check", "focus_mode"];

interface Connection {
  id: number;
  name: string;
  method: string;
  enabled: boolean;
  scopes: string[];
  webhook_url: string | null;
  token_set: boolean;
  connected: boolean;
  last_used_at: string | null;
}

interface LlmProvider {
  id: string;
  name: string;
  models: string[];
  free_tier: string;
  free_tier_trains: boolean | null;
  training_note: string;
  key_help: string;
  docs_url: string;
  deprecated: boolean;
  extra_params: string[];
  configured: boolean;
  source: string | null;
  masked: string | null;
  params: Record<string, string>;
}

interface LlmSettings {
  providers: LlmProvider[];
  routing: {
    preset: string;
    max_attempts: number;
    purposes: Record<string, string[]>;
    gemini_models: string[];
    gemini_max_attempts: number;
  };
  presets: Record<string, string[]>;
  purposes: string[];
  last_used: {
    provider: string;
    model: string;
    via_gateway?: boolean;
  } | null;
  gateway: {
    configured: boolean;
    source: string | null;
    account_id: string | null;
    gateway_id: string | null;
    token_configured: boolean;
    token_masked: string | null;
    providers: string[];
  };
}

async function readError(res: Response): Promise<string> {
  try {
    const data = await res.json();
    if (typeof data?.detail === "string") return data.detail;
  } catch {
    // fall through
  }
  return `Request failed (${res.status}).`;
}

export default function SettingsPage() {
  const {
    t,
    languagePref,
    themePref,
    weekStart,
    setLanguagePref,
    setThemePref,
    setWeekStart,
    palettePref,
    bgPref,
    setPalettePref,
    setBgPref,
  } = usePreferences();
  const [stages, setStages] = useState<number[]>([7, 3, 1, 0]);
  const [availableMinutes, setAvailableMinutes] = useState("120");
  const [message, setMessage] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [connections, setConnections] = useState<Connection[]>([]);
  const [connName, setConnName] = useState("");
  const [connMethod, setConnMethod] = useState("api");
  const [connScopes, setConnScopes] = useState<string[]>(["deadlines"]);
  const [connWebhookUrl, setConnWebhookUrl] = useState("");
  const [shownSecret, setShownSecret] = useState<string | null>(null);
  const [apiKeyStatus, setApiKeyStatus] = useState<{
    configured: boolean;
    source: string | null;
    masked: string | null;
  } | null>(null);
  const [apiKeyInput, setApiKeyInput] = useState("");
  const [llm, setLlm] = useState<LlmSettings | null>(null);
  const [llmKeyInputs, setLlmKeyInputs] = useState<Record<string, string>>({});
  const [llmAccountId, setLlmAccountId] = useState("");
  const [llmPreset, setLlmPreset] = useState("free");
  const [llmMaxAttempts, setLlmMaxAttempts] = useState("20");
  const [llmPurposeText, setLlmPurposeText] = useState<Record<string, string>>({});
  const [llmGeminiModels, setLlmGeminiModels] = useState("");
  const [llmGeminiMaxAttempts, setLlmGeminiMaxAttempts] = useState("8");
  const [gwAccountId, setGwAccountId] = useState("");
  const [gwGatewayId, setGwGatewayId] = useState("");
  const [gwToken, setGwToken] = useState("");
  const [profile, setProfile] = useState({
    profile_display_name: "",
    profile_call_name: "",
    profile_tone: "polite",
    profile_length: "short",
    profile_custom_instructions: "",
    profile_grade_major: "",
  });

  const applyLlmSettings = useCallback((data: LlmSettings) => {
    setLlm(data);
    setLlmPreset(data.routing.preset);
    setLlmMaxAttempts(String(data.routing.max_attempts));
    setLlmPurposeText(
      Object.fromEntries(
        data.purposes.map((purpose) => [
          purpose,
          (data.routing.purposes[purpose] ?? []).join("\n"),
        ]),
      ),
    );
    setLlmGeminiModels(data.routing.gemini_models.join("\n"));
    setLlmGeminiMaxAttempts(String(data.routing.gemini_max_attempts));
    if (data.gateway?.account_id) setGwAccountId(data.gateway.account_id);
    if (data.gateway?.gateway_id) setGwGatewayId(data.gateway.gateway_id);
    const cloudflare = data.providers.find((p) => p.id === "cloudflare");
    if (cloudflare?.params.account_id) {
      setLlmAccountId(cloudflare.params.account_id);
    }
  }, []);

  const loadLlm = useCallback(async () => {
    const res = await apiFetch(`/settings/llm`, { cache: "no-store" });
    if (res.ok) applyLlmSettings((await res.json()) as LlmSettings);
  }, [applyLlmSettings]);

  const loadConnections = useCallback(async () => {
    const res = await apiFetch(`/integrations/connections`, {
      cache: "no-store",
    });
    if (res.ok) setConnections((await res.json()) as Connection[]);
  }, []);

  useEffect(() => {
    apiFetch(`/settings`, { cache: "no-store" })
      .then((res) => (res.ok ? res.json() : null))
      .then((data) => {
        if (!data) return;
        if (Array.isArray(data.notification_stages)) {
          setStages(data.notification_stages);
        }
        if (typeof data.available_minutes_per_day === "number") {
          setAvailableMinutes(String(data.available_minutes_per_day));
        }
        // Backend is the saved truth; local storage is the fast copy.
        if (data.language) setLanguagePref(data.language as LanguagePref);
        if (data.theme) setThemePref(data.theme as ThemePref);
        if (data.week_start === 0 || data.week_start === 1) {
          setWeekStart(data.week_start);
        }
        setProfile((prev) => ({
          profile_display_name: data.profile_display_name ?? prev.profile_display_name,
          profile_call_name: data.profile_call_name ?? prev.profile_call_name,
          profile_tone: data.profile_tone ?? prev.profile_tone,
          profile_length: data.profile_length ?? prev.profile_length,
          profile_custom_instructions:
            data.profile_custom_instructions ?? prev.profile_custom_instructions,
          profile_grade_major: data.profile_grade_major ?? prev.profile_grade_major,
        }));
      })
      .catch(() => undefined);
    loadConnections().catch(() => undefined);
    loadLlm().catch(() => undefined);
    apiFetch(`/settings/api-key`, { cache: "no-store" })
      .then((res) => (res.ok ? res.json() : null))
      .then((data) => setApiKeyStatus(data))
      .catch(() => undefined);
  }, [loadConnections, loadLlm, setLanguagePref, setThemePref, setWeekStart]);

  async function saveSettings(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError(null);
    setMessage(null);
    try {
      const res = await apiFetch(`/settings`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          language: languagePref,
          theme: themePref,
          week_start: weekStart,
          notification_stages: stages,
          available_minutes_per_day: Number(availableMinutes),
          ...profile,
        }),
      });
      if (!res.ok) throw new Error(await readError(res));
      setMessage(t("common.saved"));
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to save.");
    }
  }

  function toggleStage(stage: number) {
    setStages((prev) =>
      prev.includes(stage) ? prev.filter((s) => s !== stage) : [...prev, stage],
    );
  }

  function toggleScope(scope: string) {
    setConnScopes((prev) =>
      prev.includes(scope) ? prev.filter((s) => s !== scope) : [...prev, scope],
    );
  }

  async function handleSaveApiKey(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError(null);
    try {
      const res = await apiFetch(`/settings/api-key`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ api_key: apiKeyInput.trim() }),
      });
      if (!res.ok) throw new Error(await readError(res));
      setApiKeyStatus(await res.json());
      setApiKeyInput("");
      setMessage(t("common.saved"));
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to save.");
    }
  }

  async function handleDeleteApiKey() {
    const res = await apiFetch(`/settings/api-key`, { method: "DELETE" });
    if (res.ok) setApiKeyStatus(await res.json());
    else setError(await readError(res));
  }

  async function handleSaveLlmKey(provider: LlmProvider) {
    setError(null);
    try {
      const body: Record<string, unknown> = {
        api_key: (llmKeyInputs[provider.id] ?? "").trim(),
      };
      if (provider.extra_params.includes("account_id")) {
        body.params = { account_id: llmAccountId.trim() };
      }
      const res = await apiFetch(`/settings/llm/keys/${provider.id}`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
      if (!res.ok) throw new Error(await readError(res));
      setLlmKeyInputs({ ...llmKeyInputs, [provider.id]: "" });
      setMessage(t("common.saved"));
      await loadLlm();
      if (provider.id === "gemini") {
        const status = await apiFetch(`/settings/api-key`, {
          cache: "no-store",
        });
        if (status.ok) setApiKeyStatus(await status.json());
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to save.");
    }
  }

  async function handleDeleteLlmKey(provider: LlmProvider) {
    const res = await apiFetch(`/settings/llm/keys/${provider.id}`, {
      method: "DELETE",
    });
    if (!res.ok) setError(await readError(res));
    await loadLlm();
  }

  function handleLlmPreset(preset: string) {
    setLlmPreset(preset);
    const candidates = llm?.presets[preset];
    if (candidates && llm) {
      setLlmPurposeText(
        Object.fromEntries(
          llm.purposes.map((purpose) => [purpose, candidates.join("\n")]),
        ),
      );
    }
  }

  async function handleSaveLlmRouting() {
    if (!llm) return;
    setError(null);
    const lines = (text: string) =>
      text.split("\n").map((line) => line.trim()).filter(Boolean);
    try {
      const res = await apiFetch(`/settings/llm/routing`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          preset: llmPreset,
          max_attempts: Number(llmMaxAttempts),
          purposes: Object.fromEntries(
            llm.purposes.map((purpose) => [
              purpose,
              lines(llmPurposeText[purpose] ?? ""),
            ]),
          ),
          gemini_models: lines(llmGeminiModels),
          gemini_max_attempts: Number(llmGeminiMaxAttempts),
        }),
      });
      if (!res.ok) throw new Error(await readError(res));
      applyLlmSettings((await res.json()) as LlmSettings);
      setMessage(t("common.saved"));
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to save.");
    }
  }

  async function handleSaveGateway() {
    setError(null);
    try {
      const res = await apiFetch(`/settings/llm/gateway`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          account_id: gwAccountId.trim(),
          gateway_id: gwGatewayId.trim(),
          token: gwToken.trim(),
        }),
      });
      if (!res.ok) throw new Error(await readError(res));
      setGwToken("");
      setMessage(t("common.saved"));
      await loadLlm();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to save.");
    }
  }

  async function handleDeleteGateway() {
    const res = await apiFetch(`/settings/llm/gateway`, {
      method: "DELETE",
    });
    if (!res.ok) setError(await readError(res));
    setGwAccountId("");
    setGwGatewayId("");
    setGwToken("");
    await loadLlm();
  }

  const llmTrainsWarning =
    llm !== null &&
    Object.values(llmPurposeText).some((text) =>
      text
        .split("\n")
        .map((line) => line.trim().split(":")[0])
        .some((providerId) => {
          const provider = llm.providers.find((p) => p.id === providerId);
          return provider !== undefined && provider.free_tier_trains !== false;
        }),
    );

  async function handleExport() {
    if (!window.confirm(t("settings.exportConfirm"))) return;
    const res = await apiFetch(`/export`, { cache: "no-store" });
    if (!res.ok) {
      setError(await readError(res));
      return;
    }
    const blob = new Blob([JSON.stringify(await res.json(), null, 2)], {
      type: "application/json",
    });
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = "study-agent-ai-export.json";
    link.click();
    URL.revokeObjectURL(url);
  }

  async function handleImport(event: ChangeEvent<HTMLInputElement>) {
    const file = event.target.files?.[0];
    event.target.value = "";
    if (!file) return;
    if (!window.confirm(t("settings.importConfirm"))) return;
    setError(null);
    try {
      const payload = JSON.parse(await file.text());
      const res = await apiFetch(`/import`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      if (!res.ok) throw new Error(await readError(res));
      setMessage(t("settings.importDone"));
      await loadConnections();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Import failed.");
    }
  }

  async function handleAddConnection(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError(null);
    setShownSecret(null);
    try {
      const res = await apiFetch(`/integrations/connections`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          name: connName.trim(),
          method: connMethod,
          scopes: connScopes,
          webhook_url: connWebhookUrl.trim() === "" ? null : connWebhookUrl.trim(),
        }),
      });
      if (!res.ok) throw new Error(await readError(res));
      const created = await res.json();
      const lines = [`${t("settings.connToken")}: ${created.token}`];
      if (created.webhook_secret) {
        lines.push(`${t("settings.connWebhookSecret")}: ${created.webhook_secret}`);
      }
      setShownSecret(lines.join("\n"));
      setConnName("");
      setConnWebhookUrl("");
      await loadConnections();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to add connection.");
    }
  }

  async function updateConnection(id: number, body: Record<string, unknown>) {
    const res = await apiFetch(`/integrations/connections/${id}`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    if (!res.ok) setError(await readError(res));
    await loadConnections();
  }

  async function deleteConnection(id: number) {
    await apiFetch(`/integrations/connections/${id}`, { method: "DELETE" });
    await loadConnections();
  }

  async function rotateToken(id: number) {
    const res = await apiFetch(`/integrations/connections/${id}/token`, {
      method: "POST",
    });
    if (res.ok) {
      const data = await res.json();
      setShownSecret(`${t("settings.connToken")}: ${data.token}`);
    } else {
      setError(await readError(res));
    }
    await loadConnections();
  }

  async function revokeToken(id: number) {
    await apiFetch(`/integrations/connections/${id}/token`, {
      method: "DELETE",
    });
    await loadConnections();
  }

  return (
    <main>
      <p className="todo-back">
        <Link href="/">{t("common.back")}</Link>
      </p>
      <h1>{t("settings.title")}</h1>
      {error && <p className="todo-error">{error}</p>}
      {message && <p className="todo-message">{message}</p>}

      <section className="todo-card">
        <form className="todo-form" onSubmit={saveSettings}>
          <div className="todo-field">
            <label htmlFor="set-language">{t("settings.language")}</label>
            <select
              id="set-language"
              className="todo-select"
              value={languagePref}
              onChange={(e) => setLanguagePref(e.target.value as LanguagePref)}
            >
              <option value="auto">{t("settings.languageAuto")}</option>
              <option value="ja">日本語</option>
              <option value="en">English</option>
            </select>
          </div>
          <div className="todo-field">
            <label htmlFor="set-theme">{t("settings.theme")}</label>
            <select
              id="set-theme"
              className="todo-select"
              value={themePref}
              onChange={(e) => setThemePref(e.target.value as ThemePref)}
            >
              <option value="system">{t("settings.themeSystem")}</option>
              <option value="light">{t("settings.themeLight")}</option>
              <option value="dark">{t("settings.themeDark")}</option>
            </select>
          </div>
          <div className="todo-field">
            <label htmlFor="set-palette">{t("settings.palette")}</label>
            <select id="set-palette" className="todo-select" value={palettePref}
              onChange={(e) => setPalettePref(e.target.value as PalettePref)}>
              <option value="teal">ティール</option>
              <option value="lemon">レモン</option>
              <option value="rose">ローズ</option>
              <option value="indigo">インディゴ</option>
              <option value="wine">ワイン</option>
              <option value="violet">バイオレット</option>
            </select>
          </div>
          <div className="todo-field">
            <label htmlFor="set-bg">{t("settings.background")}</label>
            <select id="set-bg" className="todo-select" value={bgPref}
              onChange={(e) => setBgPref(e.target.value as BgPref)}>
              <option value="sort">{t("settings.bgSort")}</option>
              <option value="brackets">{t("settings.bgBrackets")}</option>
              <option value="image">{t("settings.bgImage")}</option>
              <option value="grid">{t("settings.bgGrid")}</option>
              <option value="ichimatsu">{t("settings.bgIchimatsu")}</option>
              <option value="seigaiha">{t("settings.bgSeigaiha")}</option>
              <option value="dots">{t("settings.bgDots")}</option>
              <option value="plain">{t("settings.bgPlain")}</option>
            </select>
          </div>
          {bgPref === "image" && (
            <div className="todo-field">
              <label htmlFor="set-bg-image">{t("settings.bgImage")}</label>
              <input id="set-bg-image" type="file" accept="image/*"
                onChange={(e) => {
                  const file = e.target.files?.[0];
                  if (!file) return;
                  const reader = new FileReader();
                  reader.onload = () => {
                    localStorage.setItem("bg_image", String(reader.result));
                    window.dispatchEvent(new Event("bg-image-changed"));
                  };
                  reader.readAsDataURL(file);
                }} />
              <label htmlFor="set-bg-darkness">{t("settings.bgImageDarkness")}</label>
              <input id="set-bg-darkness" type="range" min={40} max={90} defaultValue={72}
                onChange={(e) => {
                  localStorage.setItem("bg_darkness", String(Number(e.target.value) / 100));
                  window.dispatchEvent(new Event("bg-image-changed"));
                }} />
            </div>
          )}
          <div className="todo-field">
            <label htmlFor="set-week">{t("settings.weekStart")}</label>
            <select
              id="set-week"
              className="todo-select"
              value={weekStart}
              onChange={(e) => setWeekStart(Number(e.target.value) as 0 | 1)}
            >
              <option value={0}>{t("settings.sunday")}</option>
              <option value={1}>{t("settings.monday")}</option>
            </select>
          </div>
          <fieldset className="todo-field">
            <legend>{t("settings.notificationStages")}</legend>
            {STAGES.map((stage) => (
              <label key={stage} className="check-label">
                <input
                  type="checkbox"
                  checked={stages.includes(stage)}
                  onChange={() => toggleStage(stage)}
                />
                {stage === 0
                  ? t("settings.stageToday")
                  : t("settings.stageDays", { days: stage })}
              </label>
            ))}
          </fieldset>
          <div className="todo-field">
            <label htmlFor="set-available">{t("settings.availableMinutes")}</label>
            <input
              id="set-available"
              type="number"
              min={0}
              max={1440}
              value={availableMinutes}
              onChange={(e) => setAvailableMinutes(e.target.value)}
            />
          </div>
          <button type="submit" className="btn btn-primary settings-apply">
            {t("settings.apply")}
          </button>
        </form>
      </section>


      <section className="todo-card">
        <h2 className="todo-heading">{t("settings.profile")}</h2>
        <p className="todo-message">{t("settings.profileNote")}</p>
        <form className="todo-form" onSubmit={saveSettings}>
          <div className="todo-field">
            <label htmlFor="profile-display">{t("settings.displayName")}</label>
            <input
              id="profile-display"
              value={profile.profile_display_name}
              maxLength={100}
              onChange={(e) =>
                setProfile({ ...profile, profile_display_name: e.target.value })
              }
            />
          </div>
          <div className="todo-field">
            <label htmlFor="profile-call">{t("settings.callName")}</label>
            <input
              id="profile-call"
              value={profile.profile_call_name}
              maxLength={100}
              onChange={(e) =>
                setProfile({ ...profile, profile_call_name: e.target.value })
              }
            />
          </div>
          <div className="todo-row">
            <div className="todo-field">
              <label htmlFor="profile-tone">{t("settings.tone")}</label>
              <select
                id="profile-tone"
                className="todo-select"
                value={profile.profile_tone}
                onChange={(e) =>
                  setProfile({ ...profile, profile_tone: e.target.value })
                }
              >
                <option value="polite">{t("settings.tonePolite")}</option>
                <option value="casual">{t("settings.toneCasual")}</option>
              </select>
            </div>
            <div className="todo-field">
              <label htmlFor="profile-length">{t("settings.length")}</label>
              <select
                id="profile-length"
                className="todo-select"
                value={profile.profile_length}
                onChange={(e) =>
                  setProfile({ ...profile, profile_length: e.target.value })
                }
              >
                <option value="short">{t("settings.lengthShort")}</option>
                <option value="detailed">{t("settings.lengthDetailed")}</option>
              </select>
            </div>
          </div>
          <div className="todo-field">
            <label htmlFor="profile-grade">{t("settings.gradeMajor")}</label>
            <input
              id="profile-grade"
              value={profile.profile_grade_major}
              maxLength={200}
              onChange={(e) =>
                setProfile({ ...profile, profile_grade_major: e.target.value })
              }
            />
          </div>
          <div className="todo-field">
            <label htmlFor="profile-custom">
              {t("settings.customInstructions")}
            </label>
            <textarea
              id="profile-custom"
              value={profile.profile_custom_instructions}
              maxLength={2000}
              rows={3}
              onChange={(e) =>
                setProfile({
                  ...profile,
                  profile_custom_instructions: e.target.value,
                })
              }
            />
          </div>
          <button type="submit" className="btn btn-primary">
            {t("common.save")}
          </button>
        </form>
      </section>

      <section className="todo-card">
        <h2 className="todo-heading">{t("settings.apiKey")}</h2>
        <p className="todo-message">{t("settings.apiKeyNote")}</p>
        {apiKeyStatus?.configured && apiKeyStatus.masked && (
          <p className="todo-message">
            {t("settings.apiKeySet", { masked: apiKeyStatus.masked })}
            {apiKeyStatus.source === "environment" &&
              ` ${t("settings.apiKeyEnv")}`}
          </p>
        )}
        <form className="todo-form" onSubmit={handleSaveApiKey}>
          <div className="todo-field">
            <label htmlFor="set-api-key">{t("settings.apiKey")}</label>
            <input
              id="set-api-key"
              type="password"
              autoComplete="off"
              value={apiKeyInput}
              placeholder={t("settings.apiKeyPlaceholder")}
              onChange={(e) => setApiKeyInput(e.target.value)}
            />
          </div>
          <div className="todo-actions">
            <button
              type="submit"
              className="btn btn-primary"
              disabled={apiKeyInput.trim() === ""}
            >
              {t("common.save")}
            </button>
            {apiKeyStatus?.source === "stored" && (
              <button type="button" className="btn btn-danger" onClick={handleDeleteApiKey}>
                {t("settings.apiKeyDelete")}
              </button>
            )}
          </div>
        </form>
      </section>

      <section className="todo-card">
        <h2 className="todo-heading">{t("llm.title")}</h2>
        <p className="todo-message">{t("llm.note")}</p>
        <ApiKeyGuide
          configured={(llm?.providers ?? [])
            .filter((p) => p.configured)
            .map((p) => p.id)}
        />
        {llm === null ? (
          <p className="todo-message">{t("common.loading")}</p>
        ) : (
          <>
            <p className="todo-message">
              {llm.last_used
                ? t("llm.lastUsed", {
                    provider:
                      llm.providers.find((p) => p.id === llm.last_used?.provider)
                        ?.name ?? llm.last_used.provider,
                    model: llm.last_used.model,
                  }) +
                  (llm.last_used.via_gateway
                    ? ` (${t("llm.viaGateway")})`
                    : "")
                : t("llm.lastUsedNone")}
            </p>
            <p className="todo-message">
              {llm.gateway?.configured
                ? t("llm.gatewayOn", {
                    gateway: llm.gateway.gateway_id ?? "",
                    providers: (llm.gateway.providers ?? [])
                      .map(
                        (id) =>
                          llm.providers.find((p) => p.id === id)?.name ?? id,
                      )
                      .join(", "),
                  }) +
                  (llm.gateway.source === "environment"
                    ? ` ${t("llm.gatewayEnv")}`
                    : "")
                : t("llm.gatewayOff")}
            </p>
            {llm.providers.map((provider) => (
              <div key={provider.id} className="todo-field">
                <h3 className="todo-heading">{provider.name}</h3>
                {provider.deprecated && (
                  <p className="todo-error">{t("llm.deprecated")}</p>
                )}
                <p className="todo-message">
                  {t("llm.freeTier")}: {provider.free_tier}
                </p>
                <p className="todo-message">
                  {provider.free_tier_trains === true
                    ? t("llm.trainsYes")
                    : provider.free_tier_trains === false
                      ? t("llm.trainsNo")
                      : t("llm.trainsUnknown")}{" "}
                  {provider.training_note}
                </p>
                <p className="todo-message">{provider.key_help}</p>
                {provider.models.length > 0 && (
                  <p className="todo-message">
                    {t("llm.models", { models: provider.models.join(", ") })}
                  </p>
                )}
                {provider.configured && provider.masked && (
                  <p className="todo-message">
                    {t("llm.keySet", { masked: provider.masked })}
                    {provider.source === "environment" &&
                      ` ${t("settings.apiKeyEnv")}`}
                  </p>
                )}
                {!provider.deprecated && (
                  <>
                    <label htmlFor={`llm-key-${provider.id}`}>
                      {t("llm.apiKeyLabel", { provider: provider.name })}
                    </label>
                    <input
                      id={`llm-key-${provider.id}`}
                      type="password"
                      autoComplete="off"
                      value={llmKeyInputs[provider.id] ?? ""}
                      placeholder={t("llm.keyPlaceholder")}
                      onChange={(e) =>
                        setLlmKeyInputs({
                          ...llmKeyInputs,
                          [provider.id]: e.target.value,
                        })
                      }
                    />
                    {provider.extra_params.includes("account_id") && (
                      <>
                        <label htmlFor="llm-cloudflare-account">
                          {t("llm.accountId")}
                        </label>
                        <input
                          id="llm-cloudflare-account"
                          autoComplete="off"
                          value={llmAccountId}
                          placeholder={t("llm.accountIdPlaceholder")}
                          onChange={(e) => setLlmAccountId(e.target.value)}
                        />
                      </>
                    )}
                    <div className="todo-actions">
                      <button
                        type="button"
                        className="btn btn-primary"
                        disabled={(llmKeyInputs[provider.id] ?? "").trim() === ""}
                        onClick={() => handleSaveLlmKey(provider)}
                      >
                        {t("common.save")}
                      </button>
                      {provider.source === "stored" && (
                        <button
                          type="button"
                          className="btn btn-danger"
                          onClick={() => handleDeleteLlmKey(provider)}
                        >
                          {t("settings.apiKeyDelete")}
                        </button>
                      )}
                    </div>
                  </>
                )}
              </div>
            ))}

            <div className="todo-form">
              <h3 className="todo-heading">{t("llm.gatewayTitle")}</h3>
              <p className="todo-message">{t("llm.gatewayNote")}</p>
              {llm.gateway?.token_configured && llm.gateway.token_masked && (
                <p className="todo-message">
                  {t("llm.gatewayTokenSet", {
                    masked: llm.gateway.token_masked,
                  })}
                </p>
              )}
              <div className="todo-field">
                <label htmlFor="llm-gw-account">{t("llm.gatewayAccount")}</label>
                <input
                  id="llm-gw-account"
                  autoComplete="off"
                  value={gwAccountId}
                  placeholder={t("llm.accountIdPlaceholder")}
                  onChange={(e) => setGwAccountId(e.target.value)}
                />
              </div>
              <div className="todo-field">
                <label htmlFor="llm-gw-id">{t("llm.gatewayId")}</label>
                <input
                  id="llm-gw-id"
                  autoComplete="off"
                  value={gwGatewayId}
                  placeholder={t("llm.gatewayIdPlaceholder")}
                  onChange={(e) => setGwGatewayId(e.target.value)}
                />
              </div>
              <div className="todo-field">
                <label htmlFor="llm-gw-token">{t("llm.gatewayToken")}</label>
                <input
                  id="llm-gw-token"
                  type="password"
                  autoComplete="off"
                  value={gwToken}
                  placeholder={t("llm.gatewayTokenPlaceholder")}
                  onChange={(e) => setGwToken(e.target.value)}
                />
              </div>
              <div className="todo-actions">
                <button
                  type="button"
                  className="btn btn-primary"
                  disabled={
                    gwAccountId.trim() === "" || gwGatewayId.trim() === ""
                  }
                  onClick={handleSaveGateway}
                >
                  {t("llm.gatewaySave")}
                </button>
                {llm.gateway?.configured &&
                  llm.gateway.source === "stored" && (
                    <button
                      type="button"
                      className="btn btn-danger"
                      onClick={handleDeleteGateway}
                    >
                      {t("llm.gatewayDelete")}
                    </button>
                  )}
              </div>
            </div>

            <div className="todo-form">
              <div className="todo-field">
                <label htmlFor="llm-preset">{t("llm.preset")}</label>
                <select
                  id="llm-preset"
                  className="todo-select"
                  value={llmPreset}
                  onChange={(e) => handleLlmPreset(e.target.value)}
                >
                  <option value="speed">{t("llm.presetSpeed")}</option>
                  <option value="quality">{t("llm.presetQuality")}</option>
                  <option value="free">{t("llm.presetFree")}</option>
                  <option value="custom">{t("llm.presetCustom")}</option>
                </select>
              </div>
              <p className="todo-message">{t("llm.routingNote")}</p>
              {llmTrainsWarning && (
                <p className="todo-error">{t("llm.personalWarning")}</p>
              )}
              {llm.purposes.map((purpose) => (
                <div key={purpose} className="todo-field">
                  <label htmlFor={`llm-purpose-${purpose}`}>
                    {t(`llm.purpose.${purpose}` as MessageKey)}
                  </label>
                  <textarea
                    id={`llm-purpose-${purpose}`}
                    rows={5}
                    value={llmPurposeText[purpose] ?? ""}
                    onChange={(e) => {
                      setLlmPurposeText({
                        ...llmPurposeText,
                        [purpose]: e.target.value,
                      });
                      setLlmPreset("custom");
                    }}
                  />
                </div>
              ))}
              <div className="todo-field">
                <label htmlFor="llm-max-attempts">{t("llm.maxAttempts")}</label>
                <input
                  id="llm-max-attempts"
                  type="number"
                  min={1}
                  max={24}
                  value={llmMaxAttempts}
                  onChange={(e) => setLlmMaxAttempts(e.target.value)}
                />
              </div>
              <div className="todo-field">
                <label htmlFor="llm-gemini-models">{t("llm.geminiModels")}</label>
                <textarea
                  id="llm-gemini-models"
                  rows={3}
                  value={llmGeminiModels}
                  onChange={(e) => setLlmGeminiModels(e.target.value)}
                />
              </div>
              <div className="todo-field">
                <label htmlFor="llm-gemini-max">
                  {t("llm.geminiMaxAttempts")}
                </label>
                <input
                  id="llm-gemini-max"
                  type="number"
                  min={1}
                  max={10}
                  value={llmGeminiMaxAttempts}
                  onChange={(e) => setLlmGeminiMaxAttempts(e.target.value)}
                />
              </div>
              <button
                type="button"
                className="btn btn-primary"
                onClick={handleSaveLlmRouting}
              >
                {t("llm.saveRouting")}
              </button>
            </div>
          </>
        )}
      </section>

      <section className="todo-card">
        <h2 className="todo-heading">{t("settings.data")}</h2>
        <p className="todo-message">{t("settings.dataNote")}</p>
        <p className="todo-error">{t("settings.exportWarning")}</p>
        <div className="todo-actions">
          <button type="button" className="btn" onClick={handleExport}>
            {t("settings.export")}
          </button>
          <label className="btn file-btn">
            {t("settings.import")}
            <input
              type="file"
              accept="application/json"
              onChange={handleImport}
              hidden
            />
          </label>
        </div>
      </section>

      <SecuritySettings />

      <section className="todo-card">
        <h2 className="todo-heading">{t("settings.external")}</h2>
        <p className="todo-message">{t("settings.externalNote")}</p>
        {shownSecret && (
          <p className="secret-box" role="status">
            {shownSecret}
          </p>
        )}
        <ul className="todo-list">
          {connections.map((connection) => (
            <li key={connection.id} className="todo-item">
              <div className="todo-title">
                {connection.name} ({connection.method}) —{" "}
                {connection.enabled
                  ? t("settings.connEnabled")
                  : t("settings.connDisabled")}
              </div>
              <div className="todo-meta">
                <span>
                  {connection.scopes
                    .map((scope) => t(`settings.scope.${scope}` as MessageKey))
                    .join(", ")}
                </span>
                <span>
                  {connection.connected && connection.last_used_at
                    ? t("settings.connConnected", {
                        time: new Date(connection.last_used_at).toLocaleString(),
                      })
                    : t("settings.connNotConnected")}
                </span>
              </div>
              <div className="todo-actions">
                <button
                  type="button"
                  className="btn"
                  onClick={() =>
                    updateConnection(connection.id, {
                      enabled: !connection.enabled,
                    })
                  }
                >
                  {connection.enabled
                    ? t("settings.connDisabled")
                    : t("settings.connEnabled")}
                </button>
                <button
                  type="button"
                  className="btn"
                  onClick={() => rotateToken(connection.id)}
                >
                  {t("settings.connRotate")}
                </button>
                <button
                  type="button"
                  className="btn"
                  onClick={() => revokeToken(connection.id)}
                  disabled={!connection.token_set}
                >
                  {t("settings.connRevoke")}
                </button>
                <button
                  type="button"
                  className="btn btn-danger"
                  onClick={() => deleteConnection(connection.id)}
                >
                  {t("common.delete")}
                </button>
              </div>
            </li>
          ))}
        </ul>

        <form className="todo-form" onSubmit={handleAddConnection}>
          <div className="todo-field">
            <label htmlFor="conn-name">{t("settings.connName")}</label>
            <input
              id="conn-name"
              value={connName}
              onChange={(e) => setConnName(e.target.value)}
              required
              maxLength={100}
            />
          </div>
          <div className="todo-field">
            <label htmlFor="conn-method">{t("settings.connMethod")}</label>
            <select
              id="conn-method"
              className="todo-select"
              value={connMethod}
              onChange={(e) => setConnMethod(e.target.value)}
            >
              <option value="api">API</option>
              <option value="webhook">Webhook</option>
              <option value="both">API + Webhook</option>
            </select>
          </div>
          {connMethod !== "api" && (
            <div className="todo-field">
              <label htmlFor="conn-webhook">{t("settings.connWebhookUrl")}</label>
              <input
                id="conn-webhook"
                type="url"
                value={connWebhookUrl}
                onChange={(e) => setConnWebhookUrl(e.target.value)}
                placeholder="https://example.com/hook"
                required
              />
            </div>
          )}
          <fieldset className="todo-field">
            <legend>{t("settings.connScopes")}</legend>
            {SCOPES.map((scope) => (
              <label key={scope} className="check-label">
                <input
                  type="checkbox"
                  checked={connScopes.includes(scope)}
                  onChange={() => toggleScope(scope)}
                />
                {t(`settings.scope.${scope}` as MessageKey)}
              </label>
            ))}
          </fieldset>
          <button type="submit" className="btn btn-primary">
            {t("settings.connAdd")}
          </button>
        </form>
      </section>
    </main>
  );
}
