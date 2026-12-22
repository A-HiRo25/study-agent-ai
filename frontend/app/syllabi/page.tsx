"use client";

import { ChangeEvent, FormEvent, useCallback, useEffect, useState } from "react";
import { usePreferences } from "../i18n";
import { apiFetch } from "../api";
import { AiNotConfigured, useAiConfigured } from "../todo-ai";


interface Syllabus {
  id: number;
  subject_name: string;
  raw_text: string;
  grading_text: string;
  schedule_text: string;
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


interface ExtractedItem {
  name: string;
  weight_percent: number;
  max_points: number;
}

function ExtractPanel({ syllabusId }: { syllabusId: number }) {
  const { t, locale } = usePreferences();
  const configured = useAiConfigured();
  const [items, setItems] = useState<ExtractedItem[] | null>(null);
  const [gradingText, setGradingText] = useState("");
  const [scheduleText, setScheduleText] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [message, setMessage] = useState<string | null>(null);

  if (configured === null) return null;
  if (!configured) return <AiNotConfigured />;

  async function extract() {
    setBusy(true);
    setError(null);
    setMessage(null);
    try {
      const res = await apiFetch(`/syllabi/${syllabusId}/extract-grades`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ language: locale }),
      });
      if (!res.ok) throw new Error(await readError(res));
      const data = await res.json();
      setItems(data.items);
      setGradingText(data.grading_text ?? "");
      setScheduleText(data.schedule_text ?? "");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed.");
    } finally {
      setBusy(false);
    }
  }

  async function apply() {
    if (!items) return;
    setBusy(true);
    setError(null);
    try {
      const res = await apiFetch(`/syllabi/${syllabusId}/apply-grades`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          items,
          grading_text: gradingText,
          schedule_text: scheduleText,
        }),
      });
      if (!res.ok) throw new Error(await readError(res));
      setItems(null);
      setMessage(t("grades.applied"));
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed.");
    } finally {
      setBusy(false);
    }
  }

  function updateItem(index: number, patch: Partial<ExtractedItem>) {
    setItems((prev) =>
      prev ? prev.map((item, i) => (i === index ? { ...item, ...patch } : item)) : prev,
    );
  }

  return (
    <div className="ai-panel">
      {error && (
        <p className="todo-error" role="alert">
          {error}
        </p>
      )}
      {message && <p className="todo-message">{message}</p>}
      <button type="button" className="btn" onClick={extract} disabled={busy}>
        {busy ? t("grades.extracting") : t("grades.extract")}
      </button>
      {items && (
        <>
          <p className="todo-message">{t("grades.extractNote")}</p>
          <ul className="todo-list">
            {items.map((item, index) => (
              <li key={index} className="todo-item">
                <div className="todo-row">
                  <div className="todo-field">
                    <label htmlFor={`extract-name-${syllabusId}-${index}`}>
                      {t("grades.itemName")}
                    </label>
                    <input
                      id={`extract-name-${syllabusId}-${index}`}
                      value={item.name}
                      maxLength={200}
                      onChange={(e) => updateItem(index, { name: e.target.value })}
                    />
                  </div>
                  <div className="todo-field">
                    <label htmlFor={`extract-weight-${syllabusId}-${index}`}>
                      {t("grades.weight")}
                    </label>
                    <input
                      id={`extract-weight-${syllabusId}-${index}`}
                      type="number"
                      min={0}
                      max={100}
                      step="any"
                      value={item.weight_percent}
                      onChange={(e) =>
                        updateItem(index, { weight_percent: Number(e.target.value) })
                      }
                    />
                  </div>
                  <div className="todo-field">
                    <label htmlFor={`extract-max-${syllabusId}-${index}`}>
                      {t("grades.maxPoints")}
                    </label>
                    <input
                      id={`extract-max-${syllabusId}-${index}`}
                      type="number"
                      min={0}
                      step="any"
                      value={item.max_points}
                      onChange={(e) =>
                        updateItem(index, { max_points: Number(e.target.value) })
                      }
                    />
                  </div>
                </div>
                <button
                  type="button"
                  className="btn btn-danger"
                  aria-label={`${t("common.delete")}: ${item.name}`}
                  onClick={() =>
                    setItems((prev) => (prev ? prev.filter((_, i) => i !== index) : prev))
                  }
                >
                  {t("common.delete")}
                </button>
              </li>
            ))}
          </ul>
          <div className="todo-field">
            <label htmlFor={`extract-grading-${syllabusId}`}>{t("syllabus.grading")}</label>
            <textarea
              id={`extract-grading-${syllabusId}`}
              value={gradingText}
              rows={3}
              onChange={(e) => setGradingText(e.target.value)}
            />
          </div>
          <div className="todo-field">
            <label htmlFor={`extract-schedule-${syllabusId}`}>{t("syllabus.schedule")}</label>
            <textarea
              id={`extract-schedule-${syllabusId}`}
              value={scheduleText}
              rows={3}
              onChange={(e) => setScheduleText(e.target.value)}
            />
          </div>
          <button
            type="button"
            className="btn btn-primary"
            onClick={apply}
            disabled={busy || items.length === 0}
          >
            {t("grades.applyExtract")}
          </button>
        </>
      )}
    </div>
  );
}

export default function SyllabiPage() {
  const { t } = usePreferences();
  const [items, setItems] = useState<Syllabus[]>([]);
  const [editingId, setEditingId] = useState<number | null>(null);
  const [subject, setSubject] = useState("");
  const [rawText, setRawText] = useState("");
  const [grading, setGrading] = useState("");
  const [schedule, setSchedule] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [message, setMessage] = useState<string | null>(null);

  const load = useCallback(async () => {
    const res = await apiFetch(`/syllabi`, { cache: "no-store" });
    if (res.ok) setItems((await res.json()) as Syllabus[]);
  }, []);

  useEffect(() => {
    load().catch(() => undefined);
  }, [load]);

  function resetForm() {
    setEditingId(null);
    setSubject("");
    setRawText("");
    setGrading("");
    setSchedule("");
  }

  function startEdit(item: Syllabus) {
    setEditingId(item.id);
    setSubject(item.subject_name);
    setRawText(item.raw_text);
    setGrading(item.grading_text);
    setSchedule(item.schedule_text);
    setError(null);
    setMessage(null);
  }

  async function handleFile(event: ChangeEvent<HTMLInputElement>) {
    const file = event.target.files?.[0];
    event.target.value = "";
    if (!file) return;
    setError(null);
    try {
      const isPdf = file.name.toLowerCase().endsWith(".pdf");
      const res = await apiFetch(`/syllabi/extract-file`, {
        method: "POST",
        headers: {
          "Content-Type": isPdf ? "application/pdf" : "text/plain",
        },
        body: await file.arrayBuffer(),
      });
      if (!res.ok) throw new Error(await readError(res));
      const data = await res.json();
      setRawText(data.text);
      setMessage(t("syllabus.extracted"));
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to read file.");
    }
  }

  async function handleSave(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError(null);
    try {
      const res = await apiFetch(
        editingId === null ? `/syllabi` : `/syllabi/${editingId}`,
        {
          method: editingId === null ? "POST" : "PUT",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            subject_name: subject.trim(),
            raw_text: rawText,
            grading_text: grading,
            schedule_text: schedule,
          }),
        },
      );
      if (!res.ok) throw new Error(await readError(res));
      resetForm();
      setMessage(t("common.saved"));
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to save.");
    }
  }

  async function handleDelete(id: number) {
    await apiFetch(`/syllabi/${id}`, { method: "DELETE" });
    if (editingId === id) resetForm();
    await load();
  }

  return (
    <main>
      <h1>{t("syllabus.title")}</h1>
      <p className="sub">{t("syllabus.note")}</p>
      {error && (
        <p className="todo-error" role="alert">
          {error}
        </p>
      )}
      {message && <p className="todo-message">{message}</p>}

      <section className="todo-card">
        <form className="todo-form" onSubmit={handleSave}>
          <div className="todo-field">
            <label htmlFor="syllabus-subject">{t("syllabus.subject")}</label>
            <input
              id="syllabus-subject"
              value={subject}
              maxLength={200}
              required
              onChange={(e) => setSubject(e.target.value)}
              placeholder="e.g. CIS 1068"
            />
          </div>
          <div className="todo-field">
            <label className="btn file-btn">
              {t("syllabus.attach")}
              <input
                type="file"
                accept=".txt,.md,.csv,.pdf,text/plain,application/pdf"
                onChange={handleFile}
                hidden
              />
            </label>
          </div>
          <div className="todo-field">
            <label htmlFor="syllabus-raw">{t("syllabus.rawText")}</label>
            <textarea
              id="syllabus-raw"
              value={rawText}
              rows={10}
              onChange={(e) => setRawText(e.target.value)}
            />
          </div>
          <div className="todo-field">
            <label htmlFor="syllabus-grading">{t("syllabus.grading")}</label>
            <textarea
              id="syllabus-grading"
              value={grading}
              rows={3}
              onChange={(e) => setGrading(e.target.value)}
            />
          </div>
          <div className="todo-field">
            <label htmlFor="syllabus-schedule">{t("syllabus.schedule")}</label>
            <textarea
              id="syllabus-schedule"
              value={schedule}
              rows={3}
              onChange={(e) => setSchedule(e.target.value)}
            />
          </div>
          <div className="todo-actions">
            <button type="submit" className="btn btn-primary">
              {editingId === null ? t("syllabus.add") : t("common.save")}
            </button>
            {editingId !== null && (
              <button type="button" className="btn" onClick={resetForm}>
                {t("common.cancel")}
              </button>
            )}
          </div>
        </form>
      </section>

      {items.length === 0 ? (
        <p className="todo-message">{t("syllabus.empty")}</p>
      ) : (
        <ul className="todo-list">
          {items.map((item) => (
            <li key={item.id} className="todo-item">
              <div className="todo-title">{item.subject_name}</div>
              {item.grading_text && (
                <p className="todo-message">{item.grading_text}</p>
              )}
              <div className="todo-actions">
                <button type="button" className="btn" onClick={() => startEdit(item)}>
                  {t("todos.edit")}
                </button>
                <button
                  type="button"
                  className="btn btn-danger"
                  onClick={() => handleDelete(item.id)}
                >
                  {t("common.delete")}
                </button>
              </div>
              <ExtractPanel syllabusId={item.id} />
            </li>
          ))}
        </ul>
      )}
    </main>
  );
}
