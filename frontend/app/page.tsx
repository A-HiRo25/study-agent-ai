const links = [
  { href: "#todos", label: "TODOs" },
  { href: "#calendar", label: "Calendar" },
  { href: "#timer", label: "Study timer" },
  { href: "#tutor", label: "Tutor" },
];

async function getHealth(): Promise<string> {
  const base = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";
  try {
    const res = await fetch(`${base}/health`, { cache: "no-store" });
    if (!res.ok) return "backend: error";
    const data = await res.json();
    return `backend: ${data.status}, database: ${data.database}`;
  } catch {
    return "backend: not connected. Please start backend first.";
  }
}

export default async function Home() {
  const health = await getHealth();
  return (
    <main>
      <h1>study-agent-ai</h1>
      <p className="sub">Deadlines and study plan in one place.</p>
      <nav>
        <ul>
          {links.map((link) => (
            <li key={link.href}>
              <a href={link.href}>{link.label}</a>
            </li>
          ))}
        </ul>
      </nav>
      <p className="status">{health}</p>
    </main>
  );
}
