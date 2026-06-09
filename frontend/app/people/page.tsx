"use client";

import { useEffect, useState } from "react";
import { apiGet, apiPost, PersonSummary } from "../../lib/api";

export default function PeoplePage() {
  const [people, setPeople] = useState<PersonSummary[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [syncing, setSyncing] = useState(false);

  async function load() {
    try {
      setPeople(await apiGet<PersonSummary[]>("/api/people"));
      setError(null);
    } catch (e) {
      setError(String(e));
    }
  }

  useEffect(() => {
    load();
  }, []);

  async function syncNow(source: "gmail" | "calendar") {
    setSyncing(true);
    try {
      await apiPost(`/api/sync/${source}`);
    } finally {
      setSyncing(false);
    }
  }

  return (
    <main style={{ maxWidth: 760 }}>
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
        <h1>People</h1>
        <div style={{ display: "flex", gap: 8 }}>
          <button onClick={() => syncNow("gmail")} disabled={syncing} style={btn}>
            {syncing ? "Syncing…" : "Sync Gmail"}
          </button>
          <button onClick={() => syncNow("calendar")} disabled={syncing} style={btn}>
            {syncing ? "Syncing…" : "Sync Calendar"}
          </button>
        </div>
      </div>
      {error && <p style={{ color: "#f08" }}>Not signed in or API error: {error}</p>}
      <ul style={{ listStyle: "none", padding: 0 }}>
        {people.map((p) => (
          <li key={p.id} style={row}>
            <a href={`/people/${p.id}`} style={{ color: "#6ea8fe", textDecoration: "none" }}>
              <strong>{p.display_name ?? p.primary_email ?? "Unknown"}</strong>
            </a>
            <span style={{ color: "#9aa0aa" }}>{p.organization ?? ""}</span>
            <span style={{ color: "#6b7280", fontSize: 13 }}>
              {p.last_interaction_at ? new Date(p.last_interaction_at).toLocaleDateString() : "—"}
            </span>
          </li>
        ))}
      </ul>
      {people.length === 0 && !error && <p style={{ color: "#9aa0aa" }}>No people yet. Sync Gmail to populate.</p>}
    </main>
  );
}

const row: React.CSSProperties = {
  display: "grid",
  gridTemplateColumns: "1fr 1fr auto",
  gap: 12,
  padding: "10px 0",
  borderBottom: "1px solid #1c1f26",
  alignItems: "center",
};
const btn: React.CSSProperties = {
  background: "#1f6feb",
  color: "white",
  border: 0,
  borderRadius: 6,
  padding: "8px 14px",
  cursor: "pointer",
};
