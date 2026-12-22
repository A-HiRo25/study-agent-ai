"use client";

import Link from "next/link";
import { ChangeEvent, FormEvent, useCallback, useEffect, useState } from "react";
import { MessageKey, usePreferences } from "../i18n";
import { apiFetch } from "../api";
import { BreakdownPanel, TutorPanel } from "../todo-ai";

type TodoStatus = "not_started" | "working" | "waiting_check" | "done";

interface Todo {
  id: number;
  title: string;
  due_at: string;
  status: TodoStatus;
  subject_name: string | null;
  estimated_minutes: number | null;
  source: string;
  created_at: string;
  updated_at: string;
}


const STATUS_OPTIONS: { value: TodoStatus; labelKey: MessageKey }[] = [
  { value: "not_started", labelKey: "status.not_started" },
  { value: "working", labelKey: "status.working" },
  { value: "waiting_check", labelKey: "status.waiting_check" },
  { value: "done", labelKey: "status.done" },
];

function toDatetimeLocal(iso: string): string {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return "";
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}T${pad(date.getHours())}:${pad(date.getMinutes())}`;
}

function fromDatetimeLocal(value: string): string {
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? value : date.toISOString();
}

function formatDueDate(iso: string): string {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return iso;
  return date.toLocaleString(undefined, {
    year: "numeric",
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
}

async function readErrorMessage(res: Response): Promise<string> {
  try {
    const data = await res.json();
    if (typeof data?.detail === "string") return data.detail;
    if (Array.isArray(data?.detail) && data.detail[0]?.msg) {
      return String(data.detail[0].msg);
    }
  } catch {
    // Ignore JSON parse errors and fall back to status text.
  }
  return `Request failed (${res.status}).`;
}

export default function TodosPage() {
  const { t } = usePreferences();
  const [todos, setTodos] = useState<Todo[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);

  // Create form state
  const [title, setTitle] = useState("");
  const [dueAt, setDueAt] = useState("");
  const [subjectName, setSubjectName] = useState("");
  const [estimatedMinutes, setEstimatedMinutes] = useState("");

  // Inline edit state
  const [editingId, setEditingId] = useState<number | null>(null);
  const [aiPanel, setAiPanel] = useState<{ id: number; kind: "breakdown" | "tutor" } | null>(null);
  const [icsMessage, setIcsMessage] = useState<string | null>(null);
  const [icsCandidates, setIcsCandidates] = useState<
    { assignment_id: number; title: string; detected_subject: string | null; candidates: string[] }[]
  >([]);
  const [editTitle, setEditTitle] = useState("");
  const [editDueAt, setEditDueAt] = useState("");
  const [editSubjectName, setEditSubjectName] = useState("");
  const [editEstimatedMinutes, setEditEstimatedMinutes] = useState("");

  const loadTodos = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const res = await apiFetch(`/todos`, { cache: "no-store" });
      if (!res.ok) {
        throw new Error(await readErrorMessage(res));
      }
      const data: Todo[] = await res.json();
      setTodos(data);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load TODOs.");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    loadTodos();
  }, [loadTodos]);

  async function handleIcsFile(event: ChangeEvent<HTMLInputElement>) {
    const file = event.target.files?.[0];
    event.target.value = "";
    if (!file) return;
    setError(null);
    setIcsMessage(null);
    try {
      const res = await apiFetch(`/imports/ics`, {
        method: "POST",
        headers: { "Content-Type": "text/calendar" },
        body: await file.text(),
      });
      if (!res.ok) throw new Error(await readErrorMessage(res));
      const data = await res.json();
      setIcsMessage(
        t("ics.done", {
          created: data.created,
          updated: data.updated,
          unchanged: data.unchanged,
          skipped: data.skipped,
        }),
      );
      setIcsCandidates(data.subject_candidates ?? []);
      await loadTodos();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to import.");
    }
  }

  async function chooseIcsSubject(assignmentId: number, subjectName: string | null) {
    if (subjectName !== null) {
      await apiFetch(`/todos/${assignmentId}`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ subject_name: subjectName }),
      });
      await loadTodos();
    }
    setIcsCandidates((prev) => prev.filter((c) => c.assignment_id !== assignmentId));
  }

  async function handleCreate(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError(null);

    const trimmedTitle = title.trim();
    if (!trimmedTitle || !dueAt) {
      setError("Title and due date are required.");
      return;
    }

    const minutesValue =
      estimatedMinutes.trim() === "" ? null : Number(estimatedMinutes);
    if (minutesValue !== null && (Number.isNaN(minutesValue) || minutesValue < 0 || minutesValue > 1000000)) {
      setError("Estimated minutes must be between 0 and 1000000.");
      return;
    }

    setSubmitting(true);
    try {
      const res = await apiFetch(`/todos`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          title: trimmedTitle,
          due_at: fromDatetimeLocal(dueAt),
          subject_name: subjectName.trim() || null,
          estimated_minutes: minutesValue,
        }),
      });
      if (!res.ok) {
        throw new Error(await readErrorMessage(res));
      }
      setTitle("");
      setDueAt("");
      setSubjectName("");
      setEstimatedMinutes("");
      await loadTodos();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to create TODO.");
    } finally {
      setSubmitting(false);
    }
  }

  async function handleStatusChange(todoId: number, status: TodoStatus) {
    setError(null);
    try {
      const res = await apiFetch(`/todos/${todoId}`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ status }),
      });
      if (!res.ok) {
        throw new Error(await readErrorMessage(res));
      }
      const updated: Todo = await res.json();
      setTodos((prev) => prev.map((item) => (item.id === todoId ? updated : item)));
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to update status.");
    }
  }

  function startEdit(todo: Todo) {
    setEditingId(todo.id);
    setEditTitle(todo.title);
    setEditDueAt(toDatetimeLocal(todo.due_at));
    setEditSubjectName(todo.subject_name ?? "");
    setEditEstimatedMinutes(
      todo.estimated_minutes !== null ? String(todo.estimated_minutes) : ""
    );
    setError(null);
  }

  function cancelEdit() {
    setEditingId(null);
  }

  async function handleSaveEdit(event: FormEvent<HTMLFormElement>, todoId: number) {
    event.preventDefault();
    setError(null);

    const trimmedTitle = editTitle.trim();
    if (!trimmedTitle || !editDueAt) {
      setError("Title and due date are required.");
      return;
    }

    const minutesValue =
      editEstimatedMinutes.trim() === "" ? null : Number(editEstimatedMinutes);
    if (minutesValue !== null && (Number.isNaN(minutesValue) || minutesValue < 0 || minutesValue > 1000000)) {
      setError("Estimated minutes must be between 0 and 1000000.");
      return;
    }

    try {
      const res = await apiFetch(`/todos/${todoId}`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          title: trimmedTitle,
          due_at: fromDatetimeLocal(editDueAt),
          subject_name: editSubjectName.trim() || null,
          estimated_minutes: minutesValue,
        }),
      });
      if (!res.ok) {
        throw new Error(await readErrorMessage(res));
      }
      setEditingId(null);
      await loadTodos();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to update TODO.");
    }
  }

  async function handleDelete(todoId: number) {
    setError(null);
    try {
      const res = await apiFetch(`/todos/${todoId}`, {
        method: "DELETE",
      });
      if (!res.ok) {
        throw new Error(await readErrorMessage(res));
      }
      if (editingId === todoId) setEditingId(null);
      setTodos((prev) => prev.filter((item) => item.id !== todoId));
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to delete TODO.");
    }
  }

  return (
    <main>
      <p className="todo-back">
        <Link href="/">{t("common.backToTop")}</Link>
      </p>
      <h1>{t("todos.title")}</h1>
      <p className="sub">{t("todos.sorted")}</p>

      <section className="todo-card" aria-labelledby="add-todo-heading">
        <h2 id="add-todo-heading" className="todo-heading">
          {t("todos.add")}
        </h2>
        <form onSubmit={handleCreate} className="todo-form">
          <div className="todo-field">
            <label htmlFor="todo-title">{t("todos.titleLabel")}</label>
            <input
              id="todo-title"
              type="text"
              value={title}
              onChange={(e) => setTitle(e.target.value)}
              placeholder="e.g. Homework 2"
              required
            />
          </div>
          <div className="todo-field">
            <label htmlFor="todo-due">{t("todos.due")}</label>
            <input
              id="todo-due"
              type="datetime-local"
              value={dueAt}
              onChange={(e) => setDueAt(e.target.value)}
              required
            />
          </div>
          <div className="todo-row">
            <div className="todo-field">
              <label htmlFor="todo-subject">{t("todos.subject")}</label>
              <input
                id="todo-subject"
                type="text"
                value={subjectName}
                onChange={(e) => setSubjectName(e.target.value)}
                placeholder="e.g. CIS 1068"
              />
            </div>
            <div className="todo-field">
              <label htmlFor="todo-minutes">{t("todos.minutes")}</label>
              <input
                id="todo-minutes"
                type="number" max="1000000"
                min="0"
                step="1"
                value={estimatedMinutes}
                onChange={(e) => setEstimatedMinutes(e.target.value)}
                placeholder="e.g. 60"
              />
            </div>
          </div>
          <button type="submit" className="btn btn-primary" disabled={submitting}>
            {submitting ? t("todos.adding") : t("todos.add")}
          </button>
        </form>
      </section>

      <section className="todo-card" aria-labelledby="ics-heading">
        <h2 id="ics-heading" className="todo-heading">
          {t("ics.title")}
        </h2>
        <label className="btn file-btn">
          {t("ics.attach")}
          <input type="file" accept=".ics,text/calendar" onChange={handleIcsFile} hidden />
        </label>
        {icsMessage && <p className="todo-message">{icsMessage}</p>}
        {icsCandidates.length > 0 && (
          <>
            <p className="todo-message">{t("ics.candidates")}</p>
            <ul className="todo-list">
              {icsCandidates.map((candidate) => (
                <li key={candidate.assignment_id} className="todo-item">
                  <div className="todo-title">{candidate.title}</div>
                  <div className="todo-actions" role="group" aria-label={t("ics.chooseSubject", { title: candidate.title })}>
                    {candidate.candidates.map((name) => (
                      <button
                        key={name}
                        type="button"
                        className="btn"
                        onClick={() => chooseIcsSubject(candidate.assignment_id, name)}
                      >
                        {name}
                      </button>
                    ))}
                    <button
                      type="button"
                      className="btn"
                      onClick={() => chooseIcsSubject(candidate.assignment_id, null)}
                    >
                      {t("ics.keepDetected")}
                    </button>
                  </div>
                </li>
              ))}
            </ul>
          </>
        )}
      </section>

      {error && (
        <p className="todo-error" role="alert">
          {error}
        </p>
      )}

      <section aria-label={t("todos.list")}>
        {loading ? (
          <p className="todo-message">{t("common.loading")}</p>
        ) : todos.length === 0 ? (
          <p className="todo-message">{t("todos.empty")}</p>
        ) : (
          <ul className="todo-list">
            {todos.map((todo) => (
              <li
                key={todo.id}
                className={`todo-item${todo.status === "done" ? " todo-item-done" : ""}`}
              >
                {editingId === todo.id ? (
                  <form
                    onSubmit={(e) => handleSaveEdit(e, todo.id)}
                    className="todo-form"
                  >
                    <div className="todo-field">
                      <label htmlFor={`edit-title-${todo.id}`}>Title</label>
                      <input
                        id={`edit-title-${todo.id}`}
                        type="text"
                        value={editTitle}
                        onChange={(e) => setEditTitle(e.target.value)}
                        required
                      />
                    </div>
                    <div className="todo-field">
                      <label htmlFor={`edit-due-${todo.id}`}>Due date</label>
                      <input
                        id={`edit-due-${todo.id}`}
                        type="datetime-local"
                        value={editDueAt}
                        onChange={(e) => setEditDueAt(e.target.value)}
                        required
                      />
                    </div>
                    <div className="todo-row">
                      <div className="todo-field">
                        <label htmlFor={`edit-subject-${todo.id}`}>
                          Subject (optional)
                        </label>
                        <input
                          id={`edit-subject-${todo.id}`}
                          type="text"
                          value={editSubjectName}
                          onChange={(e) => setEditSubjectName(e.target.value)}
                        />
                      </div>
                      <div className="todo-field">
                        <label htmlFor={`edit-minutes-${todo.id}`}>
                          Minutes (optional)
                        </label>
                        <input
                          id={`edit-minutes-${todo.id}`}
                          type="number" max="1000000"
                          min="0"
                          step="1"
                          value={editEstimatedMinutes}
                          onChange={(e) => setEditEstimatedMinutes(e.target.value)}
                        />
                      </div>
                    </div>
                    <div className="todo-actions">
                      <button type="submit" className="btn btn-primary">
                        Save
                      </button>
                      <button
                        type="button"
                        className="btn"
                        onClick={cancelEdit}
                      >
                        Cancel
                      </button>
                    </div>
                  </form>
                ) : (
                  <>
                    <div className="todo-item-top">
                      <div className="todo-title">{todo.title}</div>
                      <div className="todo-meta">
                        <span>Due: {formatDueDate(todo.due_at)}</span>
                        {todo.subject_name && <span>{todo.subject_name}</span>}
                        {todo.estimated_minutes !== null && (
                          <span>{todo.estimated_minutes} min</span>
                        )}
                      </div>
                    </div>
                    <div className="todo-actions">
                      <select
                        className="todo-select"
                        aria-label={`Status for ${todo.title}`}
                        value={todo.status}
                        onChange={(e) =>
                          handleStatusChange(todo.id, e.target.value as TodoStatus)
                        }
                      >
                        {STATUS_OPTIONS.map((opt) => (
                          <option key={opt.value} value={opt.value}>
                            {t(opt.labelKey)}
                          </option>
                        ))}
                      </select>
                      <button
                        type="button"
                        className="btn"
                        onClick={() => startEdit(todo)}
                      >
                        Edit
                      </button>
                      <button
                        type="button"
                        className="btn btn-danger"
                        onClick={() => handleDelete(todo.id)}
                      >
                        Delete
                      </button>
                      <button
                        type="button"
                        className="btn"
                        aria-expanded={aiPanel?.id === todo.id && aiPanel.kind === "breakdown"}
                        onClick={() =>
                          setAiPanel(
                            aiPanel?.id === todo.id && aiPanel.kind === "breakdown"
                              ? null
                              : { id: todo.id, kind: "breakdown" },
                          )
                        }
                      >
                        {t("ai.breakdown")}
                      </button>
                      <button
                        type="button"
                        className="btn"
                        aria-expanded={aiPanel?.id === todo.id && aiPanel.kind === "tutor"}
                        onClick={() =>
                          setAiPanel(
                            aiPanel?.id === todo.id && aiPanel.kind === "tutor"
                              ? null
                              : { id: todo.id, kind: "tutor" },
                          )
                        }
                      >
                        {t("ai.askTutor")}
                      </button>
                    </div>
                    {aiPanel?.id === todo.id && aiPanel.kind === "breakdown" && (
                      <BreakdownPanel todo={todo} onApplied={loadTodos} />
                    )}
                    {aiPanel?.id === todo.id && aiPanel.kind === "tutor" && (
                      <TutorPanel todo={todo} />
                    )}
                  </>
                )}
              </li>
            ))}
          </ul>
        )}
      </section>
    </main>
  );
}
