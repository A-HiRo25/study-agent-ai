"use client";

import { FormEvent, useCallback, useEffect, useState } from "react";
import { MessageKey, usePreferences } from "../i18n";
import { apiFetch } from "../api";

const STAGES = [
  "entry",
  "screening",
  "test",
  "interview",
  "final_interview",
  "offer",
  "other",
] as const;
const STATUSES = ["not_started", "working", "waiting_check", "done"] as const;

interface Job {
  id: number;
  company_name: string;
  stage: string;
  title: string;
  due_at: string;
  status: string;
  estimated_minutes: number | null;
  note: string;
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

export default function JobsPage() {
  const { t } = usePreferences();
  const [jobs, setJobs] = useState<Job[]>([]);
  const [editing, setEditing] = useState<Job | null>(null);
  const [company, setCompany] = useState("");
  const [stage, setStage] = useState<string>("entry");
  const [title, setTitle] = useState("");
  const [dueAt, setDueAt] = useState("");
  const [statusValue, setStatusValue] = useState<string>("not_started");
  const [minutes, setMinutes] = useState("");
  const [note, setNote] = useState("");
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    const res = await apiFetch(`/jobs`, { cache: "no-store" });
    if (res.ok) setJobs((await res.json()) as Job[]);
  }, []);

  useEffect(() => {
    load().catch(() => undefined);
  }, [load]);

  function resetForm() {
    setEditing(null);
    setCompany("");
    setStage("entry");
    setTitle("");
    setDueAt("");
    setStatusValue("not_started");
    setMinutes("");
    setNote("");
  }

  function startEdit(job: Job) {
    setEditing(job);
    setCompany(job.company_name);
    setStage(job.stage);
    setTitle(job.title);
    setDueAt(toDatetimeLocal(job.due_at));
    setStatusValue(job.status);
    setMinutes(job.estimated_minutes === null ? "" : String(job.estimated_minutes));
    setNote(job.note);
  }

  async function handleSave(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError(null);
    try {
      const res = await apiFetch(
        editing === null ? `/jobs` : `/jobs/${editing.id}`,
        {
          method: editing === null ? "POST" : "PUT",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            company_name: company.trim(),
            stage,
            title: title.trim(),
            due_at: new Date(dueAt).toISOString(),
            status: statusValue,
            estimated_minutes: minutes.trim() === "" ? null : Number(minutes),
            note,
          }),
        },
      );
      if (!res.ok) throw new Error(await readError(res));
      resetForm();
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to save.");
    }
  }

  async function handleDelete(id: number) {
    await apiFetch(`/jobs/${id}`, { method: "DELETE" });
    await load();
  }

  return (
    <main>
      <h1>{t("jobs.title")}</h1>
      <p className="sub">{t("jobs.note")}</p>
      {error && (
        <p className="todo-error" role="alert">
          {error}
        </p>
      )}

      <section className="todo-card">
        <form className="todo-form" onSubmit={handleSave}>
          <div className="todo-row">
            <div className="todo-field">
              <label htmlFor="job-company">{t("jobs.company")}</label>
              <input
                id="job-company"
                value={company}
                required
                maxLength={200}
                onChange={(e) => setCompany(e.target.value)}
              />
            </div>
            <div className="todo-field">
              <label htmlFor="job-stage">{t("jobs.stage")}</label>
              <select
                id="job-stage"
                className="todo-select"
                value={stage}
                onChange={(e) => setStage(e.target.value)}
              >
                {STAGES.map((value) => (
                  <option key={value} value={value}>
                    {t(`stage.${value}` as MessageKey)}
                  </option>
                ))}
              </select>
            </div>
          </div>
          <div className="todo-row">
            <div className="todo-field">
              <label htmlFor="job-title">{t("todos.titleLabel")}</label>
              <input
                id="job-title"
                value={title}
                required
                maxLength={200}
                onChange={(e) => setTitle(e.target.value)}
              />
            </div>
            <div className="todo-field">
              <label htmlFor="job-due">{t("todos.due")}</label>
              <input
                id="job-due"
                type="datetime-local"
                value={dueAt}
                required
                onChange={(e) => setDueAt(e.target.value)}
              />
            </div>
          </div>
          <div className="todo-row">
            <div className="todo-field">
              <label htmlFor="job-status">{t("settings.scope.todo_status")}</label>
              <select
                id="job-status"
                className="todo-select"
                value={statusValue}
                onChange={(e) => setStatusValue(e.target.value)}
              >
                {STATUSES.map((value) => (
                  <option key={value} value={value}>
                    {t(`status.${value}` as MessageKey)}
                  </option>
                ))}
              </select>
            </div>
            <div className="todo-field">
              <label htmlFor="job-minutes">{t("todos.minutes")}</label>
              <input
                id="job-minutes"
                type="number"
                min={0}
                max={1000000}
                value={minutes}
                onChange={(e) => setMinutes(e.target.value)}
              />
            </div>
          </div>
          <div className="todo-field">
            <label htmlFor="job-note">{t("jobs.noteLabel")}</label>
            <input
              id="job-note"
              value={note}
              maxLength={2000}
              onChange={(e) => setNote(e.target.value)}
            />
          </div>
          <div className="todo-actions">
            <button type="submit" className="btn btn-primary">
              {editing === null ? t("jobs.add") : t("common.save")}
            </button>
            {editing !== null && (
              <button type="button" className="btn" onClick={resetForm}>
                {t("common.cancel")}
              </button>
            )}
          </div>
        </form>
      </section>

      {jobs.length === 0 ? (
        <p className="todo-message">{t("jobs.empty")}</p>
      ) : (
        <ul className="todo-list">
          {jobs.map((job) => (
            <li
              key={job.id}
              className={`todo-item${job.status === "done" ? " todo-item-done" : ""}`}
            >
              <div className="todo-title">
                {job.company_name}: {job.title}
              </div>
              <div className="todo-meta">
                <span>{t(`stage.${job.stage}` as MessageKey)}</span>
                <span>{new Date(job.due_at).toLocaleString()}</span>
                <span>{t(`status.${job.status}` as MessageKey)}</span>
                {job.estimated_minutes !== null && (
                  <span>{job.estimated_minutes} min</span>
                )}
              </div>
              {job.note && <p className="todo-message">{job.note}</p>}
              <div className="todo-actions">
                <button type="button" className="btn" onClick={() => startEdit(job)}>
                  {t("todos.edit")}
                </button>
                <button
                  type="button"
                  className="btn btn-danger"
                  onClick={() => handleDelete(job.id)}
                >
                  {t("common.delete")}
                </button>
              </div>
            </li>
          ))}
        </ul>
      )}
    </main>
  );
}
