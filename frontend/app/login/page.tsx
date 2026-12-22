"use client";

/** Login / register. Errors are always generic so the response never
 * reveals whether an account exists for an email address. */

import Link from "next/link";
import { FormEvent, useEffect, useState } from "react";
import { useRouter } from "next/navigation";
import { ApiError, apiJson } from "../api";
import { useAuth } from "../auth";
import { usePreferences } from "../i18n";
import PasswordField from "../password-field";

export default function LoginPage() {
  const { t } = usePreferences();
  const { status, loading, statusError, refresh } = useAuth();
  const router = useRouter();
  const [mode, setMode] = useState<"login" | "register">("login");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [passwordConfirm, setPasswordConfirm] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  // Local mode or already signed in: no login screen needed.
  useEffect(() => {
    if (status && (!status.authRequired || status.authenticated)) {
      router.replace("/");
    }
  }, [status, router]);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError(null);
    if (mode === "register") {
      if (password.length < 12) {
        setError(t("auth.passwordTooShort"));
        return;
      }
      if (password !== passwordConfirm) {
        setError(t("auth.passwordMismatch"));
        return;
      }
    }
    setBusy(true);
    try {
      await apiJson(mode === "login" ? "/auth/login" : "/auth/register", {
        method: "POST",
        json: { email: email.trim(), password },
      });
      setPassword("");
      setPasswordConfirm("");
      const next = await refresh();
      if (next && (!next.authRequired || next.authenticated)) {
        router.replace("/");
      } else {
        // Registration succeeded but no session yet: ask to log in.
        setMode("login");
        setError(t("auth.failed"));
      }
    } catch (err) {
      if (err instanceof ApiError && err.status === 429) {
        setError(t("auth.rateLimited"));
      } else if (err instanceof ApiError) {
        setError(mode === "login" ? t("auth.failed") : t("auth.registerFailed"));
      } else {
        setError(t("auth.networkError"));
      }
    } finally {
      setBusy(false);
    }
  }

  if (loading || (status && (!status.authRequired || status.authenticated))) {
    return (
      <main>
        <p className="todo-message">{t("auth.checking")}</p>
      </main>
    );
  }

  if (!status && statusError) {
    return (
      <main>
        <h1>{t("auth.title")}</h1>
        <p className="todo-error" role="alert">
          {t("auth.networkError")}
        </p>
        <div className="todo-actions">
          <button type="button" className="btn btn-primary" onClick={() => void refresh()}>
            {t("auth.retry")}
          </button>
          <Link className="btn file-btn" href="/">
            {t("auth.goHome")}
          </Link>
        </div>
      </main>
    );
  }

  return (
    <main>
      <h1>{mode === "login" ? t("auth.title") : t("auth.registerTitle")}</h1>
      {error && (
        <p className="todo-error" role="alert">
          {error}
        </p>
      )}
      <form className="todo-form" onSubmit={submit}>
        <div className="todo-field">
          <label htmlFor="login-email">{t("auth.email")}</label>
          <input
            id="login-email"
            type="email"
            autoComplete="email"
            inputMode="email"
            required
            maxLength={254}
            value={email}
            onChange={(e) => setEmail(e.target.value)}
          />
        </div>
        <PasswordField
          id="login-password"
          label={t("auth.password")}
          value={password}
          onChange={setPassword}
          autoComplete={mode === "login" ? "current-password" : "new-password"}
          hint={mode === "register" ? t("auth.passwordHint") : undefined}
        />
        {mode === "register" && (
          <PasswordField
            id="login-password-confirm"
            label={t("auth.passwordConfirm")}
            value={passwordConfirm}
            onChange={setPasswordConfirm}
            autoComplete="new-password"
          />
        )}
        <button type="submit" className="btn btn-primary" disabled={busy}>
          {mode === "login" ? t("auth.login") : t("auth.register")}
        </button>
      </form>
      <p className="todo-message">
        <button
          type="button"
          className="btn"
          onClick={() => {
            setMode(mode === "login" ? "register" : "login");
            setError(null);
            setPassword("");
            setPasswordConfirm("");
          }}
        >
          {mode === "login" ? t("auth.toRegister") : t("auth.toLogin")}
        </button>
      </p>
    </main>
  );
}
