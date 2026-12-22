"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { useState } from "react";
import { useAuth } from "./auth";
import { MessageKey, usePreferences } from "./i18n";

const MAIN_LINKS: { href: string; key: MessageKey }[] = [
  { href: "/", key: "nav.home" },
  { href: "/todos", key: "nav.todos" },
  { href: "/calendar", key: "nav.calendar" },
  { href: "/focus", key: "nav.focus" },
  { href: "/settings", key: "nav.settings" },
];

const MORE_LINKS: { href: string; key: MessageKey }[] = [
  { href: "/timer", key: "nav.timer" },
  { href: "/notifications", key: "nav.notifications" },
  { href: "/syllabi", key: "nav.syllabi" },
  { href: "/grades", key: "nav.grades" },
  { href: "/jobs", key: "nav.jobs" },
  { href: "/share", key: "nav.share" },
];

export default function Header() {
  const { t } = usePreferences();
  const { status, user, logout } = useAuth();
  const pathname = usePathname();
  const [moreOpen, setMoreOpen] = useState(false);
  const mustLogin = Boolean(status?.authRequired && !status.authenticated);

  if (mustLogin) {
    return (
      <nav className="bottom-nav" aria-label="Main">
        <Link href="/login" className={pathname === "/login" ? "nav-current" : undefined}>
          {t("nav.login")}
        </Link>
      </nav>
    );
  }

  return (
    <>
      {moreOpen && (
        <div className="more-sheet">
          {MORE_LINKS.map((link) => (
            <Link key={link.href} href={link.href} onClick={() => setMoreOpen(false)}>
              {t(link.key)}
            </Link>
          ))}
          {user && (
            <button type="button" className="btn" onClick={() => void logout()}>
              {t("auth.logout")}
            </button>
          )}
        </div>
      )}
      <nav className="bottom-nav" aria-label="Main">
        {MAIN_LINKS.slice(0, 4).map((link) => (
          <Link
            key={link.href}
            href={link.href}
            className={pathname === link.href ? "nav-current" : undefined}
            aria-current={pathname === link.href ? "page" : undefined}
          >
            {t(link.key)}
          </Link>
        ))}
        <button type="button" onClick={() => setMoreOpen((open) => !open)} aria-expanded={moreOpen}>
          {t("home.more")}
        </button>
        <Link
          href="/settings"
          className={pathname === "/settings" ? "nav-current" : undefined}
          aria-current={pathname === "/settings" ? "page" : undefined}
        >
          {t("nav.settings")}
        </Link>
      </nav>
    </>
  );
}
