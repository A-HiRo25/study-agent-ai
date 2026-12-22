"use client";

import { useCallback, useEffect, useState } from "react";
import { MessageKey, usePreferences } from "../i18n";
import { apiFetch } from "../api";

interface NotificationItem {
  id: number;
  assignment_id: number | null;
  assignment_title: string | null;
  due_at: string | null;
  kind: string;
  title: string;
  body: string;
  scheduled_at: string;
  read_at: string | null;
  created_at: string;
}


export default function NotificationsPage() {
  const { t } = usePreferences();
  const [items, setItems] = useState<NotificationItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [message, setMessage] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const res = await apiFetch(`/notifications`, { cache: "no-store" });
      if (!res.ok) throw new Error(t("notifications.loadError"));
      setItems((await res.json()) as NotificationItem[]);
      setError(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : t("notifications.loadError"));
    } finally {
      setLoading(false);
    }
  }, [t]);

  useEffect(() => {
    load();
  }, [load]);

  async function runCheck() {
    setBusy(true);
    setMessage(null);
    try {
      const res = await apiFetch(`/notifications/run`, { method: "POST" });
      if (!res.ok) throw new Error(t("notifications.loadError"));
      const data = await res.json();
      setMessage(t("notifications.created", { count: data.created }));
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : t("notifications.loadError"));
    } finally {
      setBusy(false);
    }
  }

  async function markRead(id: number) {
    await apiFetch(`/notifications/${id}/read`, { method: "POST" });
    await load();
  }

  async function markAllRead() {
    await apiFetch(`/notifications/read-all`, { method: "POST" });
    await load();
  }

  function heading(item: NotificationItem): string {
    const key = `notif.kind.${item.kind}` as MessageKey;
    return t(key, { title: item.assignment_title ?? "" });
  }

  const unread = items.filter((item) => item.read_at === null).length;

  return (
    <main>
      <h1>{t("notifications.title")}</h1>
      {error && <p className="todo-error">{error}</p>}
      {message && <p className="todo-message">{message}</p>}
      <div className="todo-actions" style={{ margin: "16px 0" }}>
        <button type="button" className="btn btn-primary" onClick={runCheck} disabled={busy}>
          {t("notifications.run")}
        </button>
        <button
          type="button"
          className="btn"
          onClick={markAllRead}
          disabled={busy || unread === 0}
        >
          {t("notifications.markAllRead")}
        </button>
      </div>

      {loading ? (
        <p className="todo-message">{t("common.loading")}</p>
      ) : items.length === 0 ? (
        <p className="todo-message">{t("notifications.empty")}</p>
      ) : (
        <ul className="todo-list">
          {items.map((item) => (
            <li
              key={item.id}
              className={`todo-item${item.read_at === null ? " notif-unread" : ""}`}
            >
              <div className="todo-title">{heading(item)}</div>
              <div className="todo-meta">
                {item.read_at === null && <span>{t("notifications.unread")}</span>}
                {item.due_at && (
                  <span>{new Date(item.due_at).toLocaleString()}</span>
                )}
              </div>
              {item.kind === "morning_summary" && <p>{item.body}</p>}
              {item.read_at === null && (
                <div className="todo-actions">
                  <button type="button" className="btn" onClick={() => markRead(item.id)}>
                    {t("notifications.markRead")}
                  </button>
                </div>
              )}
            </li>
          ))}
        </ul>
      )}
    </main>
  );
}
