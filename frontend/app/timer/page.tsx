"use client";

import Link from "next/link";
import { FormEvent, useCallback, useEffect, useState } from "react";
import { usePreferences } from "../i18n";
import { apiFetch } from "../api";

interface TimerState {
  running: boolean;
  id: number | null;
  assignment_id: number | null;
  assignment_title: string | null;
  subject_name: string | null;
  started_at: string | null;
  ended_at: string | null;
  minutes: number | null;
  elapsed_seconds: number;
}

interface Todo {
  id: number;
  title: string;
  status: string;
}


function formatClock(totalSeconds: number): string {
  const seconds = Math.max(0, Math.floor(totalSeconds));
  const h = Math.floor(seconds / 3600);
  const m = Math.floor((seconds % 3600) / 60);
  const s = seconds % 60;
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${pad(h)}:${pad(m)}:${pad(s)}`;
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

export default function TimerPage() {
  const { t } = usePreferences();
  const [timer, setTimer] = useState<TimerState | null>(null);
  const [logs, setLogs] = useState<TimerState[]>([]);
  const [todos, setTodos] = useState<Todo[]>([]);
  const [assignmentId, setAssignmentId] = useState("");
  const [subjectName, setSubjectName] = useState("");
  const [elapsed, setElapsed] = useState(0);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const load = useCallback(async () => {
    try {
      const [currentRes, logsRes, todosRes] = await Promise.all([
        apiFetch(`/timer/current`, { cache: "no-store" }),
        apiFetch(`/timer/logs`, { cache: "no-store" }),
        apiFetch(`/todos`, { cache: "no-store" }),
      ]);
      if (!currentRes.ok) throw new Error(await readError(currentRes));
      // Running state comes from the server, so reload restores it.
      setTimer((await currentRes.json()) as TimerState);
      if (logsRes.ok) setLogs((await logsRes.json()) as TimerState[]);
      if (todosRes.ok) {
        const all = (await todosRes.json()) as Todo[];
        setTodos(all.filter((todo) => todo.status !== "done"));
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load timer.");
    }
  }, []);

  useEffect(() => {
    load();
  }, [load]);

  useEffect(() => {
    if (!timer?.running || !timer.started_at) {
      setElapsed(0);
      return;
    }
    const started = new Date(timer.started_at).getTime();
    const tick = () => setElapsed((Date.now() - started) / 1000);
    tick();
    const id = setInterval(tick, 1000);
    return () => clearInterval(id);
  }, [timer]);

  async function handleStart(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const res = await apiFetch(`/timer/start`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          assignment_id: assignmentId === "" ? null : Number(assignmentId),
          subject_name: subjectName.trim() === "" ? null : subjectName.trim(),
        }),
      });
      if (!res.ok) throw new Error(await readError(res));
      setTimer((await res.json()) as TimerState);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to start timer.");
    } finally {
      setBusy(false);
    }
  }

  async function handleStop() {
    setBusy(true);
    setError(null);
    try {
      const res = await apiFetch(`/timer/stop`, { method: "POST" });
      if (!res.ok) throw new Error(await readError(res));
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to stop timer.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <main>
      <p className="todo-back">
        <Link href="/">{t("common.backToTop")}</Link>
      </p>
      <h1>{t("timer.title")}</h1>
      {error && <p className="todo-error">{error}</p>}

      {timer === null ? (
        <p className="todo-message">{t("common.loading")}</p>
      ) : timer.running ? (
        <section className="todo-card">
          <p className="timer-clock" aria-live="off">
            {formatClock(elapsed)}
          </p>
          <p className="todo-message">
            {timer.assignment_title ?? timer.subject_name ?? t("timer.studying")}
            {timer.assignment_title && timer.subject_name
              ? ` (${timer.subject_name})`
              : ""}
          </p>
          <button
            type="button"
            className="btn btn-primary timer-stop"
            onClick={handleStop}
            disabled={busy}
          >
            {t("timer.stop")}
          </button>
        </section>
      ) : (
        <section className="todo-card">
          <form className="todo-form" onSubmit={handleStart}>
            <div className="todo-field">
              <label htmlFor="timer-assignment">{t("timer.assignment")}</label>
              <select
                id="timer-assignment"
                className="todo-select"
                value={assignmentId}
                onChange={(event) => setAssignmentId(event.target.value)}
              >
                <option value="">{t("timer.noAssignment")}</option>
                {todos.map((todo) => (
                  <option key={todo.id} value={todo.id}>
                    {todo.title}
                  </option>
                ))}
              </select>
            </div>
            <div className="todo-field">
              <label htmlFor="timer-subject">{t("timer.subject")}</label>
              <input
                id="timer-subject"
                value={subjectName}
                onChange={(event) => setSubjectName(event.target.value)}
                placeholder="Math"
              />
            </div>
            <button type="submit" className="btn btn-primary" disabled={busy}>
              {t("timer.start")}
            </button>
          </form>
        </section>
      )}

      <h2 className="todo-heading">{t("timer.recent")}</h2>
      {logs.length === 0 ? (
        <p className="todo-message">{t("timer.noRecords")}</p>
      ) : (
        <ul className="todo-list">
          {logs.map((log) => (
            <li key={log.id} className="todo-item">
              <div className="todo-title">
                {log.assignment_title ?? log.subject_name ?? t("timer.studying")}
              </div>
              <div className="todo-meta">
                <span>{t("timer.minutes", { minutes: log.minutes ?? 0 })}</span>
                <span>
                  {log.started_at
                    ? new Date(log.started_at).toLocaleString(undefined, {
                        month: "short",
                        day: "numeric",
                        hour: "2-digit",
                        minute: "2-digit",
                      })
                    : ""}
                </span>
                {log.subject_name && log.assignment_title && (
                  <span>{log.subject_name}</span>
                )}
              </div>
            </li>
          ))}
        </ul>
      )}
    </main>
  );
}
