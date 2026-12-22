"use client";

import { useEffect, useState } from "react";
import { usePreferences } from "./i18n";
import { apiFetch } from "./api";

interface Overload {
  days: number;
  available_minutes: number;
  needed_minutes: number;
  shortage_minutes: number;
  shortage_minutes_per_day: number;
  is_overloaded: boolean;
  sources: { missing_estimate_count: number }[];
}


export default function OverloadBanner() {
  const { t } = usePreferences();
  const [data, setData] = useState<Overload | null>(null);

  useEffect(() => {
    let cancelled = false;
    apiFetch(`/overload`, { cache: "no-store" })
      .then((res) => (res.ok ? res.json() : null))
      .then((json) => {
        if (!cancelled) setData(json as Overload | null);
      })
      .catch(() => {
        if (!cancelled) setData(null);
      });
    return () => {
      cancelled = true;
    };
  }, []);

  if (!data) return null;
  const missing = data.sources.reduce(
    (sum, source) => sum + source.missing_estimate_count,
    0,
  );
  return (
    <section
      className={data.is_overloaded ? "overload overload-warn" : "overload"}
      role={data.is_overloaded ? "alert" : undefined}
    >
      <p>
        {data.is_overloaded
          ? t("overload.warn", {
              days: data.days,
              needed: data.needed_minutes,
              available: data.available_minutes,
              shortage: data.shortage_minutes,
              perDay: data.shortage_minutes_per_day,
            })
          : t("overload.ok", {
              days: data.days,
              needed: data.needed_minutes,
              available: data.available_minutes,
            })}
      </p>
      {missing > 0 && <p>{t("overload.missing", { count: missing })}</p>}
    </section>
  );
}
