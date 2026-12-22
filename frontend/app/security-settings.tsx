"use client";

/** Settings sections for account, Google connection, and Web Push.
 * All server error details are replaced with generic messages. */

import { FormEvent, useCallback, useEffect, useState } from "react";
import { ApiError, apiJson, resolveGoogleConnectUrl } from "./api";
import { useAuth } from "./auth";
import { usePreferences } from "./i18n";
import PasswordField from "./password-field";
import {
  getPushStatus,
  isPushSupported,
  PushStatus,
  subscribeToPush,
  unsubscribeFromPush,
} from "./push";

interface GoogleStatus {
  configured: boolean;
  connected: boolean;
  email: string | null;
}

async function loadGoogleStatus(): Promise<GoogleStatus> {
  try {
    const data = await apiJson<Record<string, unknown> | null>("/google/status", {
      cache: "no-store",
    });
    return {
      configured: Boolean(data?.configured),
      connected: Boolean(data?.connected),
      email: typeof data?.email === "string" ? data.email : null,
    };
  } catch (err) {
    if (err instanceof ApiError && err.status === 404) {
      return { configured: false, connected: false, email: null };
    }
    throw err;
  }
}

export default function SecuritySettings() {
  const { t } = usePreferences();
  const { status, user, refresh, logout } = useAuth();
  const [message, setMessage] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  // Password change / account deletion
  const [currentPassword, setCurrentPassword] = useState("");
  const [newPassword, setNewPassword] = useState("");
  const [newPasswordConfirm, setNewPasswordConfirm] = useState("");
  const [deletePassword, setDeletePassword] = useState("");
  const [deleteUnderstood, setDeleteUnderstood] = useState(false);

  const [google, setGoogle] = useState<GoogleStatus | null>(null);
  const [push, setPush] = useState<PushStatus | null>(null);
  const [pushPermission, setPushPermission] = useState<string>("default");
  const [pushLocal, setPushLocal] = useState<boolean | null>(null);

  const loadExternal = useCallback(async () => {
    const [g, p] = await Promise.allSettled([loadGoogleStatus(), getPushStatus()]);
    if (g.status === "fulfilled") setGoogle(g.value);
    if (p.status === "fulfilled") setPush(p.value);
    if (typeof Notification !== "undefined") {
      setPushPermission(Notification.permission);
    }
    if (isPushSupported()) {
      try {
        const registration = await navigator.serviceWorker.getRegistration("/");
        const subscription = await registration?.pushManager.getSubscription();
        setPushLocal(Boolean(subscription));
      } catch {
        setPushLocal(false);
      }
    }
  }, []);

  useEffect(() => {
    void loadExternal();
  }, [loadExternal]);

  async function run(action: () => Promise<void>, failKey: Parameters<typeof t>[0]) {
    setError(null);
    setMessage(null);
    setBusy(true);
    try {
      await action();
    } catch (err) {
      if (err instanceof ApiError && err.status === 429) {
        setError(t("auth.rateLimited"));
      } else {
        setError(t(failKey));
      }
    } finally {
      setBusy(false);
    }
  }

  async function changePassword(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (newPassword.length < 12) {
      setError(t("auth.passwordTooShort"));
      return;
    }
    if (newPassword !== newPasswordConfirm) {
      setError(t("auth.passwordMismatch"));
      return;
    }
    await run(async () => {
      await apiJson("/auth/change-password", {
        method: "POST",
        json: { current_password: currentPassword, new_password: newPassword },
      });
      setCurrentPassword("");
      setNewPassword("");
      setNewPasswordConfirm("");
      setMessage(t("account.passwordChanged"));
    }, "account.passwordChangeFailed");
  }

  async function deleteAccount(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!deleteUnderstood) return;
    if (!window.confirm(t("account.deleteConfirm"))) return;
    await run(async () => {
      // Detach push while still signed in, like logout does.
      await unsubscribeFromPush().catch(() => undefined);
      await apiJson("/auth/delete-account", {
        method: "POST",
        json: { password: deletePassword },
      });
      setDeletePassword("");
      if (typeof caches !== "undefined") {
        const keys = await caches.keys().catch(() => [] as string[]);
        await Promise.all(keys.map((key) => caches.delete(key))).catch(
          () => undefined,
        );
      }
      // Status refresh sends the user to /login in auth mode.
      await refresh();
    }, "account.deleteFailed");
  }

  async function googleAction(path: string, confirmKey?: Parameters<typeof t>[0]) {
    if (confirmKey && !window.confirm(t(confirmKey))) return;
    await run(async () => {
      await apiJson(path, { method: "POST" });
      setMessage(t("google.done"));
      await loadExternal();
    }, "google.failed");
  }

  async function restoreDrive() {
    await run(async () => {
      const listed = await apiJson<{ files?: Array<{ file_id?: string }> }>(
        "/google/drive/files",
        { cache: "no-store" },
      );
      const fileId = listed.files?.[0]?.file_id;
      if (!fileId) throw new Error("No backup file.");
      const preview = await apiJson<{
        md5_checksum?: string;
        exported_at?: string;
        modified_time?: string;
      }>("/google/drive/download-preview", {
        method: "POST",
        json: { file_id: fileId },
      });
      // No checksum, no restore: the import must be the exact
      // file that was previewed (backend enforces this too).
      if (!preview.md5_checksum) throw new Error("No checksum.");
      const when = preview.exported_at ?? preview.modified_time ?? "";
      if (
        !window.confirm(
          `${t("google.restoreConfirm")}${when ? ` (${when})` : ""}`,
        )
      )
        return;
      await apiJson("/google/drive/import", {
        method: "POST",
        json: {
          file_id: fileId,
          confirm: true,
          md5_checksum: preview.md5_checksum,
        },
      });
      setMessage(t("google.done"));
      await loadExternal();
    }, "google.failed");
  }

  async function connectGoogle() {
    await run(async () => {
      const url = await resolveGoogleConnectUrl();
      window.location.assign(url);
    }, "google.failed");
  }

  async function enablePush() {
    setError(null);
    setMessage(null);
    setBusy(true);
    try {
      await subscribeToPush();
      setMessage(t("google.done"));
      await loadExternal();
    } catch (err) {
      if (err instanceof Error && err.message === "denied") {
        setError(t("push.denied"));
      } else if (err instanceof Error && err.message === "unsupported") {
        setError(t("push.unsupported"));
      } else {
        setError(t("push.failed"));
      }
      await loadExternal();
    } finally {
      setBusy(false);
    }
  }

  async function disablePush() {
    await run(async () => {
      await unsubscribeFromPush();
      setMessage(t("google.done"));
      await loadExternal();
    }, "push.failed");
  }

  return (
    <>
      {error && (
        <p className="todo-error" role="alert">
          {error}
        </p>
      )}
      {message && <p className="todo-message">{message}</p>}

      <section className="todo-card">
        <h2 className="todo-heading">{t("account.title")}</h2>
        {status && !status.authRequired ? (
          <p className="todo-message">{t("auth.localMode")}</p>
        ) : status?.authenticated ? (
          <>
            {user && (
              <p className="todo-message">
                {t("auth.loggedInAs", { email: user.email })}
              </p>
            )}
            <div className="todo-actions">
              <button type="button" className="btn" disabled={busy} onClick={() => void logout()}>
                {t("auth.logout")}
              </button>
            </div>

            <h3 className="todo-heading">{t("account.passwordChange")}</h3>
            <form className="todo-form" onSubmit={changePassword}>
              <PasswordField
                id="pw-current"
                label={t("account.currentPassword")}
                value={currentPassword}
                onChange={setCurrentPassword}
                autoComplete="current-password"
              />
              <PasswordField
                id="pw-new"
                label={t("account.newPassword")}
                value={newPassword}
                onChange={setNewPassword}
                autoComplete="new-password"
                hint={t("auth.passwordHint")}
              />
              <PasswordField
                id="pw-new-confirm"
                label={t("auth.passwordConfirm")}
                value={newPasswordConfirm}
                onChange={setNewPasswordConfirm}
                autoComplete="new-password"
              />
              <button type="submit" className="btn btn-primary" disabled={busy}>
                {t("account.passwordChange")}
              </button>
            </form>

            <h3 className="todo-heading">{t("account.delete")}</h3>
            <p className="todo-error">{t("account.deleteWarning")}</p>
            <form className="todo-form" onSubmit={deleteAccount}>
              <PasswordField
                id="delete-password"
                label={t("account.deletePassword")}
                value={deletePassword}
                onChange={setDeletePassword}
                autoComplete="current-password"
              />
              <label className="check-label">
                <input
                  type="checkbox"
                  checked={deleteUnderstood}
                  onChange={(e) => setDeleteUnderstood(e.target.checked)}
                />
                {t("account.deleteConfirmCheck")}
              </label>
              <button
                type="submit"
                className="btn btn-danger"
                disabled={busy || !deleteUnderstood || deletePassword === ""}
              >
                {t("account.delete")}
              </button>
            </form>
          </>
        ) : (
          <p className="todo-message">{t("auth.checking")}</p>
        )}
      </section>

      <section className="todo-card">
        <h2 className="todo-heading">{t("google.title")}</h2>
        <p className="todo-message">{t("google.note")}</p>
        {google === null ? (
          <p className="todo-message">{t("common.loading")}</p>
        ) : !google.configured ? (
          <p className="todo-message">{t("google.notConfigured")}</p>
        ) : google.connected ? (
          <>
            <p className="todo-message">
              {google.email
                ? t("google.connected", { email: google.email })
                : t("google.connectedNoEmail")}
            </p>
            <div className="todo-actions">
              <button
                type="button"
                className="btn"
                disabled={busy}
                onClick={() => void googleAction("/google/calendar/sync")}
              >
                {t("google.calendarSync")}
              </button>
              <button
                type="button"
                className="btn"
                disabled={busy}
                onClick={() => void googleAction("/google/drive/upload")}
              >
                {t("google.driveBackup")}
              </button>
              <button
                type="button"
                className="btn"
                disabled={busy}
                onClick={() => void restoreDrive()}
              >
                {t("google.driveRestore")}
              </button>
              <button
                type="button"
                className="btn btn-danger"
                disabled={busy}
                onClick={() =>
                  void googleAction("/google/disconnect", "google.disconnectConfirm")
                }
              >
                {t("google.disconnect")}
              </button>
            </div>
          </>
        ) : (
          <>
            <p className="todo-message">{t("google.notConnected")}</p>
            <div className="todo-actions">
              <button
                type="button"
                className="btn btn-primary"
                disabled={busy}
                onClick={() => void connectGoogle()}
              >
                {t("google.connect")}
              </button>
            </div>
          </>
        )}
      </section>

      <section className="todo-card">
        <h2 className="todo-heading">{t("push.title")}</h2>
        <p className="todo-message">{t("push.note")}</p>
        {!isPushSupported() ? (
          <p className="todo-message">{t("push.unsupported")}</p>
        ) : push === null ? (
          <p className="todo-message">{t("common.loading")}</p>
        ) : !push.configured ? (
          <p className="todo-message">{t("push.notConfigured")}</p>
        ) : (
          <>
            <p className="todo-message">
              {push.subscribed && pushLocal
                ? t("push.subscribed")
                : t("push.notSubscribed")}
            </p>
            {pushPermission === "denied" && (
              <p className="todo-error">{t("push.denied")}</p>
            )}
            <div className="todo-actions">
              {push.subscribed && pushLocal ? (
                <button
                  type="button"
                  className="btn"
                  disabled={busy}
                  onClick={() => void disablePush()}
                >
                  {t("push.disable")}
                </button>
              ) : (
                <button
                  type="button"
                  className="btn btn-primary"
                  disabled={busy}
                  onClick={() => void enablePush()}
                >
                  {t("push.enable")}
                </button>
              )}
            </div>
          </>
        )}
      </section>
    </>
  );
}
