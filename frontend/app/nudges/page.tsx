"use client";

import { useEffect, useState } from "react";
import { apiGet, Nudge } from "../../lib/api";

export default function NudgesPage() {
  const [nudges, setNudges] = useState<Nudge[]>([]);
  const [days, setDays] = useState(30);
  const [error, setError] = useState<string | null>(null);

  async function load(d: number) {
    try {
      setNudges(await apiGet<Nudge[]>(`/api/nudges?days=${d}`));
      setError(null);
    } catch (e) {
      setError(String(e));
    }
  }

  useEffect(() => {
    load(days);
  }, [days]);

  return (
    <main style={{ maxWidth: 760 }}>
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
        <h1>Reconnect nudges</h1>
        <label style={{ color: "#9aa0aa", fontSize: 14 }}>
          stale after{" "}
          <select value={days} onChange={(e) => setDays(Number(e.target.value))} style={{ background: "#11141a", color: "#e8e8ea", border: "1px solid #2a2f3a", borderRadius: 4 }}>
            {[14, 30, 60, 90].map((d) => <option key={d} value={d}>{d} days</option>)}
          </select>
        </label>
      </div>
      {error && <p style={{ color: "#f08" }}>{error}</p>}
      {nudges.length === 0 && !error && <p style={{ color: "#9aa0aa" }}>Nobody's gone stale. Nice.</p>}
      {nudges.map((n) => (
        <div key={n.id} style={row}>
          <a href={`/people/${n.id}`} style={{ color: "#6ea8fe", textDecoration: "none" }}>
            <strong>{n.display_name ?? n.primary_email ?? "Unknown"}</strong>
          </a>
          <span style={{ color: "#9aa0aa" }}>{n.days_since}d ago</span>
          <span style={{ color: "#6b7280", fontSize: 13 }}>{n.strength} interactions</span>
        </div>
      ))}
    </main>
  );
}

const row: React.CSSProperties = {
  display: "grid",
  gridTemplateColumns: "1fr auto auto",
  gap: 12,
  padding: "10px 0",
  borderBottom: "1px solid #1c1f26",
  alignItems: "center",
};
