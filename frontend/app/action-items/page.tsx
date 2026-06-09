"use client";

import { useEffect, useState } from "react";
import { ActionItemRow, apiGet, apiPatch } from "../../lib/api";

export default function ActionItemsPage() {
  const [items, setItems] = useState<ActionItemRow[]>([]);
  const [error, setError] = useState<string | null>(null);

  async function load() {
    try {
      setItems(await apiGet<ActionItemRow[]>("/api/action-items?status=open"));
      setError(null);
    } catch (e) {
      setError(String(e));
    }
  }

  useEffect(() => {
    load();
  }, []);

  async function mark(id: string, status: string) {
    await apiPatch(`/api/action-items/${id}`, { status });
    await load();
  }

  return (
    <main style={{ maxWidth: 760 }}>
      <h1>Action items</h1>
      {error && <p style={{ color: "#f08" }}>{error}</p>}
      {items.length === 0 && !error && <p style={{ color: "#9aa0aa" }}>No open action items.</p>}
      {items.map((it) => (
        <div key={it.id} style={row}>
          <div>
            <div>{it.description}</div>
            {it.interaction_subject && (
              <div style={{ color: "#6b7280", fontSize: 13 }}>from: {it.interaction_subject}</div>
            )}
          </div>
          <button onClick={() => mark(it.id, "done")} style={btn}>Done</button>
          <button onClick={() => mark(it.id, "dismissed")} style={btnGhost}>Dismiss</button>
        </div>
      ))}
    </main>
  );
}

const row: React.CSSProperties = {
  display: "grid",
  gridTemplateColumns: "1fr auto auto",
  gap: 10,
  padding: "12px 0",
  borderBottom: "1px solid #1c1f26",
  alignItems: "center",
};
const btn: React.CSSProperties = { background: "#1f6feb", color: "white", border: 0, borderRadius: 6, padding: "6px 12px", cursor: "pointer" };
const btnGhost: React.CSSProperties = { background: "transparent", color: "#9aa0aa", border: "1px solid #2a2f3a", borderRadius: 6, padding: "6px 12px", cursor: "pointer" };
