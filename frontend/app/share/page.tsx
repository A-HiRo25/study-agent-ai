"use client";

/** Share card (PR-14).
 *
 * The PNG is drawn here with Canvas. Pillow is not a dependency of
 * this app, and Canvas uses the fonts on the device, so Japanese
 * subject names render correctly. The image is made on the device;
 * nothing is sent out. The user chooses which fields are shown.
 */

import { useCallback, useEffect, useRef, useState } from "react";
import { MessageKey, usePreferences } from "../i18n";
import { apiFetch } from "../api";


interface Stats {
  date: string;
  today_minutes: number;
  today_sessions: number;
  subjects_today: { name: string | null; minutes: number }[];
  streak_days: number;
  week_minutes: number;
  total_minutes: number;
}

const FIELDS = ["date", "today", "subjects", "streak", "week", "total"] as const;
type Field = (typeof FIELDS)[number];

export default function SharePage() {
  const { t } = usePreferences();
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const [stats, setStats] = useState<Stats | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [shown, setShown] = useState<Record<Field, boolean>>({
    date: true,
    today: true,
    subjects: true,
    streak: true,
    week: false,
    total: false,
  });
  const [canShare, setCanShare] = useState(false);

  useEffect(() => {
    let cancelled = false;
    apiFetch(`/share-card/stats`, { cache: "no-store" })
      .then((res) => {
        if (!res.ok) throw new Error("load failed");
        return res.json();
      })
      .then((data) => {
        if (!cancelled) {
          setStats(data);
          setError(null);
        }
      })
      .catch(() => {
        if (!cancelled) setError(t("share.loadError"));
      });
    return () => {
      cancelled = true;
    };
    // t is only used for the error text; refetching on language
    // change is not needed.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const draw = useCallback(() => {
    const canvas = canvasRef.current;
    if (!canvas || !stats) return;
    const ctx = canvas.getContext("2d");
    if (!ctx) return;
    // Fixed light colors: a shared image should look the same in
    // light and dark mode.
    ctx.fillStyle = "#ffffff";
    ctx.fillRect(0, 0, canvas.width, canvas.height);
    ctx.fillStyle = "#0969da";
    ctx.fillRect(0, 0, canvas.width, 16);
    ctx.strokeStyle = "#d8dee4";
    ctx.lineWidth = 2;
    ctx.strokeRect(1, 1, canvas.width - 2, canvas.height - 2);

    const lines: { text: string; size: number; bold?: boolean; muted?: boolean }[] = [
      { text: t("share.cardTitle"), size: 56, bold: true },
    ];
    if (shown.date) lines.push({ text: stats.date, size: 36, muted: true });
    if (shown.today) {
      lines.push({
        text: t("share.todayLine", {
          minutes: stats.today_minutes,
          sessions: stats.today_sessions,
        }),
        size: 64,
        bold: true,
      });
    }
    if (shown.subjects) {
      for (const subject of stats.subjects_today) {
        lines.push({
          text: t("share.subjectLine", {
            name: subject.name ?? t("share.noSubject"),
            minutes: subject.minutes,
          }),
          size: 40,
        });
      }
    }
    if (shown.streak) {
      lines.push({ text: t("share.streakLine", { days: stats.streak_days }), size: 44 });
    }
    if (shown.week) {
      lines.push({ text: t("share.weekLine", { minutes: stats.week_minutes }), size: 44 });
    }
    if (shown.total) {
      lines.push({ text: t("share.totalLine", { minutes: stats.total_minutes }), size: 44 });
    }

    // Scale all lines down together when many fields are shown, so
    // nothing runs off the bottom of the card.
    const needed = lines.reduce((sum, line) => sum + line.size + 36, 120);
    const scale = Math.min(1, (canvas.height - 110) / needed);
    let y = 120 * scale + 20;
    for (const line of lines) {
      const size = Math.round(line.size * scale);
      ctx.font = `${line.bold ? "700 " : ""}${size}px system-ui, sans-serif`;
      ctx.fillStyle = line.muted ? "#59636e" : "#1f2328";
      // Long subject names are cut to fit the card width.
      let chars = Array.from(line.text);
      let text = line.text;
      while (chars.length > 1 && ctx.measureText(text).width > canvas.width - 160) {
        chars = chars.slice(0, -1);
        text = `${chars.join("")}…`;
      }
      ctx.fillText(text, 80, y);
      y += (line.size + 36) * scale;
    }
    ctx.font = "32px system-ui, sans-serif";
    ctx.fillStyle = "#59636e";
    ctx.fillText("study-agent-ai", 80, canvas.height - 56);
  }, [stats, shown, t]);

  useEffect(() => {
    draw();
  }, [draw]);

  useEffect(() => {
    // Share sheet support is checked with a dummy file. The real
    // file is checked again when the button is pressed.
    try {
      const dummy = new File([""], "card.png", { type: "image/png" });
      setCanShare(
        typeof navigator !== "undefined" &&
          !!navigator.canShare &&
          navigator.canShare({ files: [dummy] }),
      );
    } catch {
      setCanShare(false);
    }
  }, []);

  function makeBlob(): Promise<Blob | null> {
    return new Promise((resolve) => {
      canvasRef.current?.toBlob(resolve, "image/png");
    });
  }

  async function download() {
    const blob = await makeBlob();
    if (!blob) return;
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = `study-record-${stats?.date ?? "today"}.png`;
    link.click();
    // Revoking at once can abort the download in some browsers.
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }

  async function share() {
    const blob = await makeBlob();
    if (!blob) return;
    const file = new File([blob], `study-record-${stats?.date ?? "today"}.png`, {
      type: "image/png",
    });
    if (navigator.canShare && navigator.canShare({ files: [file] })) {
      try {
        await navigator.share({ files: [file] });
      } catch {
        // The user closed the share sheet. Nothing to do.
      }
    } else {
      await download();
    }
  }

  return (
    <main>
      <h1>{t("share.title")}</h1>
      <p className="sub">{t("share.note")}</p>
      {error && (
        <p className="todo-error" role="alert">
          {error}
        </p>
      )}
      {!stats && !error && <p className="todo-message">{t("common.loading")}</p>}
      {stats && (
        <>
          <fieldset className="todo-field">
            <legend>{t("share.fields")}</legend>
            {FIELDS.map((field) => (
              <label key={field} className="check-label">
                <input
                  type="checkbox"
                  checked={shown[field]}
                  onChange={(event) =>
                    setShown((prev) => ({ ...prev, [field]: event.target.checked }))
                  }
                />
                {t(`share.field.${field}` as MessageKey)}
              </label>
            ))}
          </fieldset>
          <canvas
            ref={canvasRef}
            width={1200}
            height={630}
            className="share-canvas"
            role="img"
            aria-label={`${t("share.cardTitle")}: ${t("share.todayLine", {
              minutes: stats.today_minutes,
              sessions: stats.today_sessions,
            })}, ${t("share.streakLine", { days: stats.streak_days })}`}
          />
          <div className="todo-actions">
            <button type="button" className="btn btn-primary" onClick={download}>
              {t("share.download")}
            </button>
            {canShare && (
              <button type="button" className="btn" onClick={share}>
                {t("share.share")}
              </button>
            )}
          </div>
        </>
      )}
    </main>
  );
}
