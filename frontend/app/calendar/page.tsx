"use client";

import Link from "next/link";
import { useCallback, useEffect, useMemo, useState } from "react";
import { usePreferences } from "../i18n";
import { apiFetch } from "../api";
import OverloadBanner from "../overload-banner";

type TodoStatus = "not_started" | "working" | "waiting_check" | "done";

interface Deadline {
  id: number;
  title: string;
  due_at: string;
  status: TodoStatus;
  subject_name: string | null;
  estimated_minutes: number | null;
}

interface StudyDay {
  date: string;
  minutes: number;
  sessions: number;
}

interface JobDeadline {
  id: number;
  company_name: string;
  stage: string;
  title: string;
  due_at: string;
  status: string;
  estimated_minutes: number | null;
}

interface CalendarData {
  month: string;
  deadlines: Deadline[];
  study_days: StudyDay[];
  job_deadlines?: JobDeadline[];
}

const WEEKDAYS = {
  en: ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"],
  ja: ["日", "月", "火", "水", "木", "金", "土"],
};

function pad(n: number): string {
  return String(n).padStart(2, "0");
}

function dateKey(year: number, month: number, day: number): string {
  return `${year}-${pad(month + 1)}-${pad(day)}`;
}

function heatClass(minutes: number): string {
  if (minutes <= 0) return "";
  if (minutes < 30) return " heat-1";
  if (minutes < 60) return " heat-2";
  if (minutes < 120) return " heat-3";
  return " heat-4";
}

function chipClass(deadline: Deadline, now: Date): string {
  if (deadline.status === "done") return "chip chip-done";
  const due = new Date(deadline.due_at).getTime();
  if (due < now.getTime()) return "chip chip-overdue";
  if (due - now.getTime() < 48 * 60 * 60 * 1000) return "chip chip-soon";
  return "chip chip-normal";
}

export default function CalendarPage() {
  const { t, locale, weekStart } = usePreferences();
  const today = useMemo(() => new Date(), []);
  const [year, setYear] = useState(today.getFullYear());
  const [month, setMonth] = useState(today.getMonth()); // 0-11
  const [data, setData] = useState<CalendarData | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [exportJobs, setExportJobs] = useState(true);
  const [exportDone, setExportDone] = useState(false);
  const [selected, setSelected] = useState<string>(
    dateKey(today.getFullYear(), today.getMonth(), today.getDate()),
  );

  const monthParam = `${year}-${pad(month + 1)}`;

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const res = await apiFetch(`/calendar?month=${monthParam}`, {
        cache: "no-store",
      });
      if (!res.ok) throw new Error(t("calendar.loadError"));
      setData((await res.json()) as CalendarData);
    } catch (err) {
      setError(err instanceof Error ? err.message : t("calendar.loadError"));
    } finally {
      setLoading(false);
    }
  }, [monthParam, t]);

  useEffect(() => {
    load();
  }, [load]);

  async function downloadIcs() {
    // Fetch with credentials instead of a plain link, so the session
    // cookie is sent even when the API is on another origin.
    try {
      const res = await apiFetch(
        `/exports/calendar.ics?include=todos${exportJobs ? ",jobs" : ""}&include_done=${exportDone}`,
        { cache: "no-store" },
      );
      if (!res.ok) throw new Error(t("calendar.loadError"));
      const url = URL.createObjectURL(await res.blob());
      const link = document.createElement("a");
      link.href = url;
      link.download = "study-agent-ai.ics";
      link.click();
      URL.revokeObjectURL(url);
    } catch {
      setError(t("calendar.loadError"));
    }
  }

  function moveMonth(delta: number) {
    const next = new Date(year, month + delta, 1);
    setYear(next.getFullYear());
    setMonth(next.getMonth());
    setSelected(dateKey(next.getFullYear(), next.getMonth(), 1));
  }

  function goToday() {
    setYear(today.getFullYear());
    setMonth(today.getMonth());
    setSelected(dateKey(today.getFullYear(), today.getMonth(), today.getDate()));
  }

  const deadlinesByDay = useMemo(() => {
    const map = new Map<string, Deadline[]>();
    for (const deadline of data?.deadlines ?? []) {
      const due = new Date(deadline.due_at);
      if (Number.isNaN(due.getTime())) continue;
      const key = dateKey(due.getFullYear(), due.getMonth(), due.getDate());
      map.set(key, [...(map.get(key) ?? []), deadline]);
    }
    return map;
  }, [data]);

  const jobsByDay = useMemo(() => {
    const map = new Map<string, JobDeadline[]>();
    for (const job of data?.job_deadlines ?? []) {
      const due = new Date(job.due_at);
      if (Number.isNaN(due.getTime())) continue;
      const key = dateKey(due.getFullYear(), due.getMonth(), due.getDate());
      map.set(key, [...(map.get(key) ?? []), job]);
    }
    return map;
  }, [data]);

  const studyByDay = useMemo(() => {
    const map = new Map<string, StudyDay>();
    for (const day of data?.study_days ?? []) map.set(day.date, day);
    return map;
  }, [data]);

  const firstWeekday = (new Date(year, month, 1).getDay() - weekStart + 7) % 7;
  const daysInMonth = new Date(year, month + 1, 0).getDate();
  const cells: (number | null)[] = [
    ...Array.from({ length: firstWeekday }, () => null),
    ...Array.from({ length: daysInMonth }, (_, i) => i + 1),
  ];
  const selectedDeadlines = deadlinesByDay.get(selected) ?? [];
  const selectedJobs = jobsByDay.get(selected) ?? [];
  const selectedStudy = studyByDay.get(selected);

  return (
    <main className="wide">
      <p className="todo-back">
        <Link href="/">{t("common.backToTop")}</Link>
      </p>
      <h1>{t("calendar.title")}</h1>
      <OverloadBanner />
      <div className="cal-head">
        <button type="button" className="btn" onClick={() => moveMonth(-1)}>
          {t("calendar.prev")}
        </button>
        <strong>
          {year} / {month + 1}
        </strong>
        <button type="button" className="btn" onClick={goToday}>
          {t("calendar.today")}
        </button>
        <button type="button" className="btn" onClick={() => moveMonth(1)}>
          {t("calendar.next")}
        </button>
      </div>

      {error && <p className="todo-error">{error}</p>}
      {loading && <p className="todo-message">{t("common.loading")}</p>}

      {!loading && !error && (
        <>
          <div className="cal-grid cal-weekdays" aria-hidden="true">
            {[...WEEKDAYS[locale].slice(weekStart), ...WEEKDAYS[locale].slice(0, weekStart)].map((day) => (
              <div key={day} className="cal-weekday">
                {day}
              </div>
            ))}
          </div>
          <div className="cal-grid">
            {cells.map((day, index) => {
              if (day === null) return <div key={`blank-${index}`} className="cal-cell cal-blank" />;
              const key = dateKey(year, month, day);
              const study = studyByDay.get(key);
              const isToday =
                key === dateKey(today.getFullYear(), today.getMonth(), today.getDate());
              return (
                <button
                  key={key}
                  type="button"
                  className={`cal-cell${heatClass(study?.minutes ?? 0)}${
                    key === selected ? " cal-selected" : ""
                  }${isToday ? " cal-today" : ""}`}
                  onClick={() => setSelected(key)}
                  aria-label={`${key}${study ? `, studied ${study.minutes} minutes` : ""}`}
                >
                  <span className="cal-day">{day}</span>
                  {(deadlinesByDay.get(key) ?? []).slice(0, 3).map((deadline) => (
                    <span key={deadline.id} className={chipClass(deadline, today)}>
                      {deadline.title}
                    </span>
                  ))}
                  {(jobsByDay.get(key) ?? []).slice(0, 2).map((job) => (
                    <span key={`job-${job.id}`} className="chip chip-job">
                      {job.company_name}: {job.title}
                    </span>
                  ))}
                  {(deadlinesByDay.get(key) ?? []).length > 3 && (
                    <span className="cal-more">
                      {t("calendar.more", { count: (deadlinesByDay.get(key) ?? []).length - 3 })}
                    </span>
                  )}
                </button>
              );
            })}
          </div>

          <p className="cal-legend">
            <span className="chip chip-overdue">{t("calendar.overdue")}</span>{" "}
            <span className="chip chip-soon">{t("calendar.soon")}</span>{" "}
            <span className="chip chip-normal">{t("calendar.later")}</span>{" "}
            <span className="chip chip-done">{t("calendar.done")}</span>{" "}
            <span className="chip chip-job">{t("calendar.job")}</span>{" "}
            {t("calendar.legendHeat")}
          </p>

          <h2 className="todo-heading">{selected}</h2>
          {selectedStudy && (
            <p className="todo-message">
              {t("calendar.studied", { minutes: selectedStudy.minutes, sessions: selectedStudy.sessions })}
            </p>
          )}
          {selectedJobs.length > 0 && (
            <ul className="todo-list">
              {selectedJobs.map((job) => (
                <li key={job.id} className="todo-item">
                  <div className="todo-title">
                    {job.company_name}: {job.title}
                  </div>
                  <div className="todo-meta">
                    <span>{t("calendar.job")}</span>
                    <span>
                      {new Date(job.due_at).toLocaleTimeString(undefined, {
                        hour: "2-digit",
                        minute: "2-digit",
                      })}
                    </span>
                  </div>
                  <Link href="/jobs">{t("calendar.openInJobs")}</Link>
                </li>
              ))}
            </ul>
          )}
          {selectedDeadlines.length === 0 && selectedJobs.length === 0 ? (
            <p className="todo-message">{t("calendar.noDeadlines")}</p>
          ) : selectedDeadlines.length === 0 ? null : (
            <ul className="todo-list">
              {selectedDeadlines.map((deadline) => (
                <li key={deadline.id} className="todo-item">
                  <div className="todo-title">{deadline.title}</div>
                  <div className="todo-meta">
                    <span>
                      {new Date(deadline.due_at).toLocaleTimeString(undefined, {
                        hour: "2-digit",
                        minute: "2-digit",
                      })}
                    </span>
                    <span>{deadline.status.replace("_", " ")}</span>
                    {deadline.subject_name && <span>{deadline.subject_name}</span>}
                    {deadline.estimated_minutes !== null && (
                      <span>est. {deadline.estimated_minutes} min</span>
                    )}
                  </div>
                  <Link href="/todos">{t("calendar.openInTodos")}</Link>
                </li>
              ))}
            </ul>
          )}
        </>
      )}

      <section className="todo-card" aria-labelledby="export-heading">
        <h2 id="export-heading" className="todo-heading">{t("export.title")}</h2>
        <p className="todo-message">{t("export.note")}</p>
        <label className="check-label">
          <input
            type="checkbox"
            checked={exportJobs}
            onChange={(event) => setExportJobs(event.target.checked)}
          />
          {t("export.includeJobs")}
        </label>
        <label className="check-label">
          <input
            type="checkbox"
            checked={exportDone}
            onChange={(event) => setExportDone(event.target.checked)}
          />
          {t("export.includeDone")}
        </label>
        <button type="button" className="btn btn-primary" onClick={downloadIcs}>
          {t("export.download")}
        </button>
      </section>
    </main>
  );
}
