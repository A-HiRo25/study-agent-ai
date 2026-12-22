"use client";

/** Forced study mode (PR-15).
 *
 * The unlock rule is checked on the server: planned time passed
 * plus a recorded progress proof. This page only shows the state.
 * Restricting other apps is an optional external connection.
 */

import Link from "next/link";
import { useCallback, useEffect, useRef, useState } from "react";
import { usePreferences } from "../i18n";
import { apiFetch } from "../api";


interface Session {
  id: number;
  assignment_id: number | null;
  assignment_title: string | null;
  planned_minutes: number;
  started_at: string;
  ends_at: string;
  status: "active" | "completed" | "abandoned";
  proof_text: string | null;
  abandon_reason: string | null;
  external_locked: boolean | null;
  remaining_seconds: number;
  can_complete: boolean;
  unlock_reasons: string[];
}

interface Todo {
  id: number;
  title: string;
  status: string;
}

function formatClock(seconds: number): string {
  const safe = Math.max(0, seconds);
  const minutes = Math.floor(safe / 60);
  const rest = safe % 60;
  return `${minutes}:${String(rest).padStart(2, "0")}`;
}

export default function FocusPage() {
  const { t } = usePreferences();
  const [session, setSession] = useState<Session | null>(null);
  const [history, setHistory] = useState<Session[]>([]);
  const [todos, setTodos] = useState<Todo[]>([]);
  const [minutes, setMinutes] = useState(25);
  const [assignmentId, setAssignmentId] = useState("");
  const [proof, setProof] = useState("");
  const [reason, setReason] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [now, setNow] = useState(() => Date.now());
  const [busy, setBusy] = useState(false);
  const proofLoadedFor = useRef<number | null>(null);

  const load = useCallback(async () => {
    try {
      const [currentRes, historyRes, todosRes] = await Promise.all([
        apiFetch(`/focus/current`, { cache: "no-store" }),
        apiFetch(`/focus/history`, { cache: "no-store" }),
        apiFetch(`/todos`, { cache: "no-store" }),
      ]);
      if (!currentRes.ok || !historyRes.ok) throw new Error("load failed");
      const current = await currentRes.json();
      setSession(current.session);
      setNow(Date.now());
      // Load saved proof once per session, so a reload does not
      // overwrite text the user is still editing.
      if (
        current.session?.proof_text &&
        proofLoadedFor.current !== current.session.id
      ) {
        proofLoadedFor.current = current.session.id;
        setProof(current.session.proof_text);
      }
      if (!current.session) {
        proofLoadedFor.current = null;
        setProof("");
        setReason("");
      }
      setHistory(await historyRes.json());
      if (todosRes.ok) {
        const all: Todo[] = await todosRes.json();
        setTodos(all.filter((todo) => todo.status !== "done"));
      }
      setError(null);
    } catch {
      setError(t("focus.loadError"));
    } finally {
      setLoading(false);
    }
  }, [t]);

  useEffect(() => {
    load();
  }, [load]);

  // Tick once a second while a session is active, so the countdown
  // and the finish button state stay current. The server is asked
  // again when the planned time runs out.
  useEffect(() => {
    if (!session) return;
    const timer = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(timer);
  }, [session]);

  const endsAtMs = session ? new Date(session.ends_at).getTime() : 0;
  const remaining = session
    ? Math.max(0, Math.ceil((endsAtMs - now) / 1000))
    : 0;
  const timePassed = session !== null && endsAtMs <= now;
  const hasProof = !!session?.proof_text?.trim();
  const canComplete = !!session && timePassed && hasProof;

  useEffect(() => {
    if (session && timePassed && !session.can_complete) load();
    // Only when the countdown reaches zero.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [timePassed]);

  async function post(path: string, body?: unknown) {
    if (busy) return false;
    setBusy(true);
    setError(null);
    try {
      const res = await apiFetch(`${path}`, {
        method: "POST",
        headers: body ? { "Content-Type": "application/json" } : undefined,
        body: body ? JSON.stringify(body) : undefined,
      });
      if (!res.ok) {
        setError(t("focus.loadError"));
        await load();
        return false;
      }
      await load();
      return true;
    } catch {
      setError(t("focus.loadError"));
      return false;
    } finally {
      setBusy(false);
    }
  }

  async function start() {
    const ok = await post("/focus/start", {
      planned_minutes: minutes,
      assignment_id: assignmentId ? Number(assignmentId) : null,
    });
    if (ok) {
      setProof("");
      setReason("");
    }
  }

  return (
    <main>
      <h1>{t("focus.title")}</h1>
      <p className="sub">{t("focus.note")}</p>
      {error && (
        <p className="todo-error" role="alert">
          {error}
        </p>
      )}
      {loading && <p className="todo-message">{t("common.loading")}</p>}

      {!loading && !session && (
        <section className="todo-card">
          <div className="todo-form">
            <div className="todo-field">
              <label htmlFor="focus-minutes">{t("focus.minutes")}</label>
              <input
                id="focus-minutes"
                type="number"
                min={1}
                max={480}
                step={1}
                value={minutes}
                onChange={(event) => setMinutes(Number(event.target.value))}
              />
            </div>
            <div className="todo-field">
              <label htmlFor="focus-assignment">{t("focus.assignment")}</label>
              <select
                id="focus-assignment"
                className="todo-select"
                value={assignmentId}
                onChange={(event) => setAssignmentId(event.target.value)}
              >
                <option value="">{t("focus.noAssignment")}</option>
                {todos.map((todo) => (
                  <option key={todo.id} value={todo.id}>
                    {todo.title}
                  </option>
                ))}
              </select>
            </div>
            <button
              type="button"
              className="btn btn-primary"
              disabled={
                busy ||
                !Number.isInteger(minutes) ||
                minutes < 1 ||
                minutes > 480
              }
              onClick={start}
            >
              {t("focus.start")}
            </button>
          </div>
        </section>
      )}

      {!loading && session && (
        <section className="todo-card" aria-live="polite">
          <p className="todo-message">
            {t("focus.plannedLine", { minutes: session.planned_minutes })}
            {session.assignment_title ? ` / ${session.assignment_title}` : ""}
          </p>
          <p className="timer-clock" aria-label={t("focus.remaining")}>
            {formatClock(remaining)}
          </p>
          <p className="todo-message">
            {session.external_locked === true
              ? t("focus.externalLocked")
              : session.external_locked === false
                ? t("focus.externalUnlocked")
                : t("focus.externalUnknown")}{" "}
            <Link href="/settings">{t("ai.goSettings")}</Link>
          </p>
          <div className="todo-form">
            <div className="todo-field">
              <label htmlFor="focus-proof">{t("focus.proof")}</label>
              <textarea
                id="focus-proof"
                rows={3}
                maxLength={2000}
                value={proof}
                onChange={(event) => setProof(event.target.value)}
              />
            </div>
            <button
              type="button"
              className="btn"
              disabled={busy || !proof.trim()}
              onClick={() => post("/focus/proof", { proof_text: proof })}
            >
              {t("focus.saveProof")}
            </button>
            {hasProof && <p className="todo-message">{t("focus.proofSaved")}</p>}
            {!timePassed && <p className="todo-message">{t("focus.needTime")}</p>}
            {timePassed && !hasProof && (
              <p className="todo-message">{t("focus.needProof")}</p>
            )}
            {canComplete && <p className="todo-message">{t("focus.ready")}</p>}
            <button
              type="button"
              className="btn btn-primary timer-stop"
              disabled={busy || !canComplete}
              onClick={() => post("/focus/complete")}
            >
              {t("focus.complete")}
            </button>
            <div className="todo-field">
              <label htmlFor="focus-reason">{t("focus.abandonReason")}</label>
              <input
                id="focus-reason"
                type="text"
                maxLength={2000}
                value={reason}
                onChange={(event) => setReason(event.target.value)}
              />
            </div>
            <button
              type="button"
              className="btn btn-danger"
              disabled={busy || !reason.trim()}
              onClick={() => post("/focus/abandon", { reason })}
            >
              {t("focus.abandon")}
            </button>
          </div>
        </section>
      )}

      {!loading && (
        <section>
          <h2 className="todo-heading">{t("focus.history")}</h2>
          {history.length === 0 ? (
            <p className="todo-message">{t("focus.noHistory")}</p>
          ) : (
            <ul className="todo-list">
              {history.map((item) => (
                <li key={item.id} className="todo-item">
                  <div className="todo-title">
                    {item.status === "completed"
                      ? t("focus.status.completed")
                      : t("focus.status.abandoned")}
                    {" / "}
                    {t("focus.plannedLine", { minutes: item.planned_minutes })}
                    {item.assignment_title ? ` / ${item.assignment_title}` : ""}
                  </div>
                  <div className="todo-meta">
                    <span>{new Date(item.started_at).toLocaleString()}</span>
                    {item.proof_text && <span>{item.proof_text}</span>}
                    {item.abandon_reason && <span>{item.abandon_reason}</span>}
                  </div>
                </li>
              ))}
            </ul>
          )}
        </section>
      )}
    </main>
  );
}
