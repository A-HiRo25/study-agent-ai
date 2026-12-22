"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { usePreferences } from "./i18n";
import { apiFetch } from "./api";
import OverloadBanner from "./overload-banner";
import ApiKeyGuide from "./api-key-guide";

interface Todo {
  id: number;
  title: string;
  due_at: string;
  status: string;
  subject_name: string | null;
}

export default function Home() {
  const { t, locale } = usePreferences();
  const [todos, setTodos] = useState<Todo[]>([]);
  const [configured, setConfigured] = useState<string[] | null>(null);
  const [now, setNow] = useState(() => new Date());

  useEffect(() => {
    const timer = setInterval(() => setNow(new Date()), 30000);
    return () => clearInterval(timer);
  }, []);

  useEffect(() => {
    apiFetch(`/todos`, { cache: "no-store" })
      .then((res) => (res.ok ? res.json() : []))
      .then((data) => setTodos(Array.isArray(data) ? data : []))
      .catch(() => setTodos([]));
  }, []);

  useEffect(() => {
    apiFetch(`/settings/llm`, { cache: "no-store" })
      .then((res) => (res.ok ? res.json() : null))
      .then((data) => {
        const providers = data?.providers;
        setConfigured(
          Array.isArray(providers)
            ? providers.filter((p) => p?.configured).map((p) => String(p.id))
            : [],
        );
      })
      .catch(() => setConfigured([]));
  }, []);

  const open = todos
    .filter((todo) => todo.status !== "done")
    .sort((a, b) => a.due_at.localeCompare(b.due_at));
  const next = open[0];
  const endOfToday = new Date(now);
  endOfToday.setHours(23, 59, 59, 999);
  const today = open.filter((todo) => new Date(todo.due_at) <= endOfToday).slice(0, 3);
  const todoPreview = open.slice(0, 2);
  const dateLabel = now.toLocaleDateString(locale === "ja" ? "ja-JP" : "en-US", {
    month: "long",
    day: "numeric",
    weekday: "short",
  });
  const clock = now.toLocaleTimeString(locale === "ja" ? "ja-JP" : "en-US", {
    hour: "numeric",
    minute: "2-digit",
  });

  async function toggleDone(todo: Todo) {
    const res = await apiFetch(`/todos/${todo.id}`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ status: "done" }),
    }).catch(() => null);
    if (res?.ok) {
      setTodos((prev) =>
        prev.map((item) => (item.id === todo.id ? { ...item, status: "done" } : item)),
      );
    }
  }

  return (
    <main>
      <span className="home-date">{dateLabel}</span>
      <span className="home-clock">{clock}</span>

      <section className="glass-card home-hero" aria-label={t("home.nextDeadline")}>
        <div className="home-hero-label">{t("home.nextDeadline")}</div>
        <div className="home-hero-title">{next ? next.title : t("home.noToday")}</div>
        {next && (
          <div className="sub" style={{ margin: 0 }}>
            {new Date(next.due_at).toLocaleString(locale === "ja" ? "ja-JP" : "en-US", {
              month: "short",
              day: "numeric",
              hour: "2-digit",
              minute: "2-digit",
            })}
            {next.subject_name ? ` · ${next.subject_name}` : ""}
          </div>
        )}
      </section>

      <Link href="/focus" className="btn btn-primary home-focus" style={{ display: "block", textAlign: "center", textDecoration: "none" }}>
        {t("home.focusStart")}
      </Link>

      {next && (
        <section className="glass-card home-row home-deadline" aria-label={t("home.deadline")}>
          <div>
            <div className="home-hero-label">{t("home.deadline")}</div>
            <div>{next.title}</div>
          </div>
        </section>
      )}

      <section aria-label={t("home.today")}>
        <div className="home-section-label">{t("home.today")}</div>
        {today.length === 0 && <p className="sub">{t("home.noToday")}</p>}
        {today.map((todo) => (
          <div key={todo.id} className="glass-card home-row">
            <span className="home-row-time">
              {new Date(todo.due_at).toLocaleTimeString(locale === "ja" ? "ja-JP" : "en-US", {
                hour: "2-digit",
                minute: "2-digit",
              })}
            </span>
            <span>{todo.title}</span>
          </div>
        ))}
      </section>

      <section aria-label={t("nav.todos")}>
        <div className="home-section-label">{t("nav.todos")}</div>
        {todoPreview.map((todo) => (
          <label key={todo.id} className="glass-card home-row">
            <input type="checkbox" onChange={() => void toggleDone(todo)} />
            <span>{todo.title}</span>
          </label>
        ))}
      </section>

      <OverloadBanner />
      {configured !== null && configured.length === 0 && (
        <ApiKeyGuide configured={configured} showSettingsLink />
      )}
    </main>
  );
}
