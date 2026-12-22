"use client";

/** First-run guide for getting Gemini / OpenRouter API keys.
 * Shown on the home page when no key is configured, and in
 * Settings above the provider list. Official links only. */

import Link from "next/link";
import { useState } from "react";
import { apiFetch } from "./api";
import { usePreferences } from "./i18n";

interface TestResult {
  status: string;
  model?: string;
}

export default function ApiKeyGuide({
  configured,
  showSettingsLink = false,
}: {
  /** Provider ids that already have a saved key. */
  configured: string[];
  showSettingsLink?: boolean;
}) {
  const { t } = usePreferences();
  const [testing, setTesting] = useState<string | null>(null);
  const [results, setResults] = useState<Record<string, TestResult>>({});

  async function runTest(providerId: string) {
    setTesting(providerId);
    try {
      const res = await apiFetch(`/settings/llm/keys/${providerId}/test`, {
        method: "POST",
      });
      const data = (await res.json().catch(() => null)) as TestResult | null;
      setResults({
        ...results,
        [providerId]: data ?? { status: "error" },
      });
    } catch {
      setResults({ ...results, [providerId]: { status: "error" } });
    } finally {
      setTesting(null);
    }
  }

  function resultText(providerId: string): string | null {
    const result = results[providerId];
    if (!result) return null;
    switch (result.status) {
      case "ok":
        return t("guide.testOk", { model: result.model ?? "" });
      case "busy":
        return t("guide.testBusy");
      case "rate_limited":
        return t("guide.testRateLimited");
      case "invalid_key":
        return t("guide.testInvalid");
      case "not_configured":
        return t("guide.testNotConfigured");
      default:
        return t("guide.testError");
    }
  }

  function testButton(providerId: string) {
    if (!configured.includes(providerId)) return null;
    const text = resultText(providerId);
    return (
      <div className="todo-actions">
        <button
          type="button"
          className="btn"
          disabled={testing === providerId}
          onClick={() => void runTest(providerId)}
        >
          {testing === providerId ? t("guide.testing") : t("guide.test")}
        </button>
        {text && (
          <p className="todo-message" role="status">
            {text}
          </p>
        )}
      </div>
    );
  }

  return (
    <section className="todo-card">
      <h2 className="todo-heading">{t("guide.title")}</h2>
      <p className="todo-message">{t("guide.intro")}</p>

      <h3 className="todo-heading">{t("guide.geminiTitle")}</h3>
      <ol>
        <li>{t("guide.geminiStep1")}</li>
        <li>{t("guide.geminiStep2")}</li>
        <li>{t("guide.geminiStep3")}</li>
        <li>{t("guide.geminiStep4")}</li>
      </ol>
      <p>
        <a
          href="https://aistudio.google.com/apikey"
          target="_blank"
          rel="noopener noreferrer"
        >
          {t("guide.geminiLink")}
        </a>
      </p>
      {testButton("gemini")}

      <h3 className="todo-heading">{t("guide.openrouterTitle")}</h3>
      <ol>
        <li>{t("guide.openrouterStep1")}</li>
        <li>{t("guide.openrouterStep2")}</li>
        <li>{t("guide.openrouterStep3")}</li>
        <li>{t("guide.openrouterStep4")}</li>
      </ol>
      <p>
        <a
          href="https://openrouter.ai/keys"
          target="_blank"
          rel="noopener noreferrer"
        >
          {t("guide.openrouterLink")}
        </a>
      </p>
      {testButton("openrouter")}

      <h3 className="todo-heading">{t("guide.errorsTitle")}</h3>
      <ul>
        <li>{t("guide.error503")}</li>
        <li>{t("guide.error429")}</li>
        <li>{t("guide.errorKey")}</li>
      </ul>
      <p className="todo-error">{t("guide.warning")}</p>
      {showSettingsLink && (
        <p>
          <Link href="/settings">{t("guide.goSettings")}</Link>
        </p>
      )}
    </section>
  );
}
