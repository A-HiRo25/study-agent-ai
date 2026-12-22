"use client";

/** AI panels on the TODO list: breakdown (PR-9) and tutor (PR-10).
 *
 * Both need the user's own API key. When no key is set, the panel
 * shows a short note and a link to Settings instead of failing.
 */

import Link from "next/link";
import { useEffect, useState } from "react";
import { usePreferences } from "./i18n";
import { apiFetch } from "./api";


export interface AiTodo {
  id: number;
  title: string;
  subject_name: string | null;
}

interface Step {
  title: string;
  detail: string;
  estimated_minutes: number;
  due_at: string; // datetime-local value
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

function toDatetimeLocal(iso: string): string {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return "";
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}T${pad(date.getHours())}:${pad(date.getMinutes())}`;
}

export function useAiConfigured(): boolean | null {
  const [configured, setConfigured] = useState<boolean | null>(null);
  useEffect(() => {
    apiFetch(`/settings/api-key`, { cache: "no-store" })
      .then((res) => (res.ok ? res.json() : null))
      .then((data) => setConfigured(Boolean(data?.configured)))
      .catch(() => setConfigured(false));
  }, []);
  return configured;
}

export function AiNotConfigured() {
  const { t } = usePreferences();
  return (
    <p className="todo-message">
      {t("ai.notConfigured")} <Link href="/settings">{t("ai.goSettings")}</Link>
    </p>
  );
}

export function BreakdownPanel({
  todo,
  onApplied,
}: {
  todo: AiTodo;
  onApplied: () => void;
}) {
  const { t, locale } = usePreferences();
  const configured = useAiConfigured();
  const [note, setNote] = useState("");
  const [steps, setSteps] = useState<Step[] | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [message, setMessage] = useState<string | null>(null);

  if (configured === null) return <p className="todo-message">{t("common.loading")}</p>;
  if (!configured) return <AiNotConfigured />;

  async function generate() {
    setBusy(true);
    setError(null);
    setMessage(null);
    try {
      const res = await apiFetch(`/todos/${todo.id}/breakdown`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ note, language: locale }),
      });
      if (!res.ok) throw new Error(await readError(res));
      const data = await res.json();
      setSteps(
        data.steps.map(
          (step: {
            title: string;
            detail: string;
            estimated_minutes: number;
            suggested_due_at: string;
          }) => ({
            title: step.title,
            detail: step.detail,
            estimated_minutes: step.estimated_minutes,
            due_at: toDatetimeLocal(step.suggested_due_at),
          }),
        ),
      );
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed.");
    } finally {
      setBusy(false);
    }
  }

  async function apply() {
    if (!steps || steps.length === 0) return;
    setBusy(true);
    setError(null);
    try {
      const res = await apiFetch(`/todos/${todo.id}/breakdown/apply`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          steps: steps.map((step) => ({
            title: step.title,
            detail: step.detail,
            estimated_minutes: step.estimated_minutes,
            due_at: new Date(step.due_at).toISOString(),
          })),
        }),
      });
      if (!res.ok) throw new Error(await readError(res));
      const created = await res.json();
      setMessage(t("breakdown.applied", { count: created.length }));
      setSteps(null);
      onApplied();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed.");
    } finally {
      setBusy(false);
    }
  }

  function updateStep(index: number, patch: Partial<Step>) {
    setSteps((prev) =>
      prev ? prev.map((step, i) => (i === index ? { ...step, ...patch } : step)) : prev,
    );
  }

  const total = steps?.reduce((sum, step) => sum + (step.estimated_minutes || 0), 0) ?? 0;

  return (
    <div className="ai-panel">
      {error && (
        <p className="todo-error" role="alert">
          {error}
        </p>
      )}
      {message && <p className="todo-message">{message}</p>}
      <div className="todo-field">
        <label htmlFor={`breakdown-note-${todo.id}`}>{t("breakdown.note")}</label>
        <input
          id={`breakdown-note-${todo.id}`}
          value={note}
          maxLength={2000}
          onChange={(e) => setNote(e.target.value)}
        />
      </div>
      <button type="button" className="btn" onClick={generate} disabled={busy}>
        {busy ? t("breakdown.generating") : t("breakdown.generate")}
      </button>
      {steps && (
        <>
          <p className="todo-message">{t("breakdown.total", { minutes: total })}</p>
          <ul className="todo-list">
            {steps.map((step, index) => (
              <li key={index} className="todo-item">
                <div className="todo-field">
                  <label htmlFor={`step-title-${todo.id}-${index}`}>
                    {t("breakdown.stepTitle")}
                  </label>
                  <input
                    id={`step-title-${todo.id}-${index}`}
                    value={step.title}
                    maxLength={200}
                    onChange={(e) => updateStep(index, { title: e.target.value })}
                  />
                </div>
                {step.detail && <p className="todo-message">{step.detail}</p>}
                <div className="todo-row">
                  <div className="todo-field">
                    <label htmlFor={`step-minutes-${todo.id}-${index}`}>
                      {t("breakdown.stepMinutes")}
                    </label>
                    <input
                      id={`step-minutes-${todo.id}-${index}`}
                      type="number"
                      min={0}
                      max={1000000}
                      value={step.estimated_minutes}
                      onChange={(e) =>
                        updateStep(index, { estimated_minutes: Number(e.target.value) })
                      }
                    />
                  </div>
                  <div className="todo-field">
                    <label htmlFor={`step-due-${todo.id}-${index}`}>
                      {t("breakdown.stepDue")}
                    </label>
                    <input
                      id={`step-due-${todo.id}-${index}`}
                      type="datetime-local"
                      value={step.due_at}
                      onChange={(e) => updateStep(index, { due_at: e.target.value })}
                    />
                  </div>
                </div>
                <button
                  type="button"
                  className="btn btn-danger"
                  aria-label={`${t("breakdown.removeStep")}: ${step.title}`}
                  onClick={() =>
                    setSteps((prev) => (prev ? prev.filter((_, i) => i !== index) : prev))
                  }
                >
                  {t("breakdown.removeStep")}
                </button>
              </li>
            ))}
          </ul>
          <button
            type="button"
            className="btn btn-primary"
            onClick={apply}
            disabled={busy || steps.length === 0}
          >
            {t("breakdown.apply")}
          </button>
        </>
      )}
    </div>
  );
}

interface ChatItem {
  role: "user" | "assistant";
  content: string;
}

export function TutorPanel({ todo }: { todo: AiTodo }) {
  const { t, locale } = usePreferences();
  const configured = useAiConfigured();
  const [question, setQuestion] = useState("");
  const [chat, setChat] = useState<ChatItem[]>([]);
  const [usedSyllabus, setUsedSyllabus] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  if (configured === null) return <p className="todo-message">{t("common.loading")}</p>;
  if (!configured) return <AiNotConfigured />;

  async function ask() {
    setBusy(true);
    setError(null);
    const asked = question.trim();
    try {
      const res = await apiFetch(`/tutor/ask`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          todo_id: todo.id,
          question: asked,
          history: chat.slice(-10),
          language: locale,
        }),
      });
      if (!res.ok) throw new Error(await readError(res));
      const data = await res.json();
      setUsedSyllabus(Boolean(data.used_syllabus));
      setChat((prev) => [
        ...prev,
        ...(asked ? [{ role: "user" as const, content: asked }] : []),
        { role: "assistant" as const, content: data.answer },
      ]);
      setQuestion("");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="ai-panel">
      {error && (
        <p className="todo-error" role="alert">
          {error}
        </p>
      )}
      {chat.map((item, index) => (
        <div key={index}>
          <p className="notif-kind">
            {item.role === "user" ? t("tutor.you") : t("tutor.answer")}
          </p>
          <p className="ai-answer">{item.content}</p>
        </div>
      ))}
      {usedSyllabus && <p className="todo-message">{t("tutor.usedSyllabus")}</p>}
      <div className="todo-field">
        <label htmlFor={`tutor-question-${todo.id}`}>{t("tutor.question")}</label>
        <textarea
          id={`tutor-question-${todo.id}`}
          value={question}
          rows={3}
          maxLength={4000}
          onChange={(e) => setQuestion(e.target.value)}
        />
      </div>
      <button type="button" className="btn btn-primary" onClick={ask} disabled={busy}>
        {busy ? t("tutor.asking") : t("tutor.ask")}
      </button>
    </div>
  );
}
