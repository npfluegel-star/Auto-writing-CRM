"use client";

import { useState } from "react";
import { apiPostBody, SearchResult } from "../../lib/api";

export default function SearchPage() {
  const [query, setQuery] = useState("");
  const [results, setResults] = useState<SearchResult[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function run(e: React.FormEvent) {
    e.preventDefault();
    if (!query.trim()) return;
    setBusy(true);
    try {
      setResults(await apiPostBody<SearchResult[]>("/api/search", { query, k: 10 }));
      setError(null);
    } catch (e) {
      setError(String(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <main style={{ maxWidth: 760 }}>
      <h1>Semantic search</h1>
      <form onSubmit={run} style={{ display: "flex", gap: 8, marginBottom: 16 }}>
        <input
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          placeholder="Search across emails, meetings, transcripts…"
          style={{ flex: 1, padding: "10px 12px", borderRadius: 6, border: "1px solid #2a2f3a", background: "#11141a", color: "#e8e8ea" }}
        />
        <button disabled={busy} style={btn}>{busy ? "…" : "Search"}</button>
      </form>
      {error && <p style={{ color: "#f08" }}>{error}</p>}
      {results.map((r, i) => (
        <div key={i} style={card}>
          <div style={{ display: "flex", justifyContent: "space-between", color: "#6b7280", fontSize: 13 }}>
            <span>{r.interaction?.type ?? r.source}{r.interaction?.subject ? ` · ${r.interaction.subject}` : ""}</span>
            <span>{(r.score * 100).toFixed(0)}%</span>
          </div>
          <div style={{ color: "#cdd2da", marginTop: 6 }}>{r.snippet}</div>
        </div>
      ))}
    </main>
  );
}

const card: React.CSSProperties = { border: "1px solid #1c1f26", borderRadius: 8, padding: "12px 14px", marginTop: 10 };
const btn: React.CSSProperties = { background: "#1f6feb", color: "white", border: 0, borderRadius: 6, padding: "8px 14px", cursor: "pointer" };
