"use client";

import { FormEvent, useCallback, useEffect, useState } from "react";
import { usePreferences } from "../i18n";
import { apiFetch } from "../api";


interface GradeItem {
  id: number;
  subject_name: string;
  name: string;
  weight_percent: number;
  max_points: number;
  earned_points: number | null;
}

interface Summary {
  total_weight: number;
  weight_ok: boolean;
  current_pace_percent: number | null;
  projected_percent: number | null;
  projected_grade: string | null;
  max_percent: number | null;
  target_percent: number;
  needed_remaining_percent: number | null;
  reachable: boolean;
  already_secured: boolean;
}

interface Group {
  subject_name: string;
  items: GradeItem[];
  summary: Summary;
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

export default function GradesPage() {
  const { t } = usePreferences();
  const [groups, setGroups] = useState<Group[]>([]);
  const [target, setTarget] = useState("90");
  const [subject, setSubject] = useState("");
  const [name, setName] = useState("");
  const [weight, setWeight] = useState("");
  const [maxPoints, setMaxPoints] = useState("100");
  const [earned, setEarned] = useState("");
  const [editing, setEditing] = useState<GradeItem | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    const targetValue = Number(target);
    const query = Number.isNaN(targetValue) ? 90 : Math.min(100, Math.max(0, targetValue));
    const res = await apiFetch(`/grades?target=${query}`, {
      cache: "no-store",
    });
    if (res.ok) setGroups((await res.json()) as Group[]);
  }, [target]);

  useEffect(() => {
    load().catch(() => undefined);
  }, [load]);

  function resetForm() {
    setEditing(null);
    setName("");
    setWeight("");
    setMaxPoints("100");
    setEarned("");
  }

  function startEdit(item: GradeItem) {
    setEditing(item);
    setSubject(item.subject_name);
    setName(item.name);
    setWeight(String(item.weight_percent));
    setMaxPoints(String(item.max_points));
    setEarned(item.earned_points === null ? "" : String(item.earned_points));
  }

  async function handleSave(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError(null);
    try {
      const res = await apiFetch(
        editing === null
          ? `/grades/items`
          : `/grades/items/${editing.id}`,
        {
          method: editing === null ? "POST" : "PUT",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            subject_name: subject.trim(),
            name: name.trim(),
            weight_percent: Number(weight),
            max_points: Number(maxPoints) || 100,
            earned_points: earned.trim() === "" ? null : Number(earned),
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
    await apiFetch(`/grades/items/${id}`, { method: "DELETE" });
    await load();
  }

  return (
    <main>
      <h1>{t("grades.title")}</h1>
      <p className="sub">{t("grades.note")}</p>
      {error && (
        <p className="todo-error" role="alert">
          {error}
        </p>
      )}

      <section className="todo-card">
        <div className="todo-field">
          <label htmlFor="grades-target">{t("grades.target")}</label>
          <input
            id="grades-target"
            type="number"
            min={0}
            max={100}
            value={target}
            onChange={(e) => setTarget(e.target.value)}
          />
        </div>
      </section>

      <section className="todo-card">
        <form className="todo-form" onSubmit={handleSave}>
          <div className="todo-row">
            <div className="todo-field">
              <label htmlFor="grade-subject">{t("syllabus.subject")}</label>
              <input
                id="grade-subject"
                value={subject}
                required
                maxLength={200}
                onChange={(e) => setSubject(e.target.value)}
                placeholder="e.g. CIS 1068"
              />
            </div>
            <div className="todo-field">
              <label htmlFor="grade-name">{t("grades.itemName")}</label>
              <input
                id="grade-name"
                value={name}
                required
                maxLength={200}
                onChange={(e) => setName(e.target.value)}
              />
            </div>
          </div>
          <div className="todo-row">
            <div className="todo-field">
              <label htmlFor="grade-weight">{t("grades.weight")}</label>
              <input
                id="grade-weight"
                type="number"
                min={0}
                max={100}
                step="any"
                required
                value={weight}
                onChange={(e) => setWeight(e.target.value)}
              />
            </div>
            <div className="todo-field">
              <label htmlFor="grade-max">{t("grades.maxPoints")}</label>
              <input
                id="grade-max"
                type="number"
                min={0}
                step="any"
                value={maxPoints}
                onChange={(e) => setMaxPoints(e.target.value)}
              />
            </div>
            <div className="todo-field">
              <label htmlFor="grade-earned">{t("grades.earned")}</label>
              <input
                id="grade-earned"
                type="number"
                min={0}
                step="any"
                value={earned}
                onChange={(e) => setEarned(e.target.value)}
              />
            </div>
          </div>
          <div className="todo-actions">
            <button type="submit" className="btn btn-primary">
              {editing === null ? t("grades.add") : t("common.save")}
            </button>
            {editing !== null && (
              <button type="button" className="btn" onClick={resetForm}>
                {t("common.cancel")}
              </button>
            )}
          </div>
        </form>
      </section>

      {groups.length === 0 ? (
        <p className="todo-message">{t("grades.empty")}</p>
      ) : (
        groups.map((group) => (
          <section key={group.subject_name} className="todo-card">
            <h2 className="todo-heading">{group.subject_name}</h2>
            {!group.summary.weight_ok && (
              <p className="todo-error" role="alert">
                {t("grades.weightWarning", { total: group.summary.total_weight })}
              </p>
            )}
            {group.summary.current_pace_percent !== null ? (
              <p className="todo-message">
                {t("grades.pace", {
                  pace: group.summary.current_pace_percent,
                  projected: group.summary.projected_percent ?? "-",
                  grade: group.summary.projected_grade ?? "-",
                })}
              </p>
            ) : (
              <p className="todo-message">{t("grades.noPace")}</p>
            )}
            {group.summary.already_secured ? (
              <p className="todo-message">
                {t("grades.secured", { target: group.summary.target_percent })}
              </p>
            ) : group.summary.needed_remaining_percent !== null &&
              !group.summary.reachable ? (
              <p className="todo-error" role="alert">
                {t("grades.notReachable", {
                  target: group.summary.target_percent,
                  needed: group.summary.needed_remaining_percent,
                  max: group.summary.max_percent ?? "-",
                })}
              </p>
            ) : group.summary.needed_remaining_percent !== null ? (
              <p className="todo-message">
                {t("grades.needed", {
                  target: group.summary.target_percent,
                  needed: group.summary.needed_remaining_percent,
                })}
              </p>
            ) : null}
            <ul className="todo-list">
              {group.items.map((item) => (
                <li key={item.id} className="todo-item">
                  <div className="todo-title">{item.name}</div>
                  <div className="todo-meta">
                    <span>{item.weight_percent}%</span>
                    <span>
                      {item.earned_points === null
                        ? `- / ${item.max_points}`
                        : `${item.earned_points} / ${item.max_points}`}
                    </span>
                  </div>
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
                </li>
              ))}
            </ul>
          </section>
        ))
      )}
    </main>
  );
}
