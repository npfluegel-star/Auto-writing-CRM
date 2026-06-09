"use client";

import { useEffect, useState } from "react";
import { apiGet, apiPost, apiPostBody, MergeCandidate } from "../../lib/api";

export default function MergeQueuePage() {
  const [candidates, setCandidates] = useState<MergeCandidate[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function load() {
    try {
      setCandidates(await apiGet<MergeCandidate[]>("/api/merge-candidates"));
      setError(null);
    } catch (e) {
      setError(String(e));
    }
  }

  useEffect(() => {
    load();
  }, []);

  async function scan() {
    setBusy(true);
    try {
      // auto_merge:false → everything routes to the queue for review.
      await apiPostBody("/api/resolution/scan", { auto_merge: false });
      setTimeout(load, 1200); // give the worker a moment
    } finally {
      setBusy(false);
    }
  }

  async function confirm(id: string, surviving_id: string) {
    await apiPostBody(`/api/merge-candidates/${id}/confirm`, { surviving_id });
    await load();
  }

  async function reject(id: string) {
    await apiPost(`/api/merge-candidates/${id}/reject`);
    await load();
  }

  return (
    <main style={{ maxWidth: 820 }}>
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
        <h1>Merge queue</h1>
        <div style={{ display: "flex", gap: 8 }}>
          <a href="/people" style={{ color: "#6ea8fe", alignSelf: "center" }}>People</a>
          <button onClick={scan} disabled={busy} style={btn}>
            {busy ? "Scanning…" : "Scan for duplicates"}
          </button>
        </div>
      </div>
      {error && <p style={{ color: "#f08" }}>{error}</p>}
      {candidates.length === 0 && !error && (
        <p style={{ color: "#9aa0aa" }}>No pending duplicates. Run a scan to find some.</p>
      )}
      {candidates.map((c) => (
        <div key={c.id} style={card}>
          <div style={{ color: "#6b7280", fontSize: 13 }}>
            match probability {(c.score * 100).toFixed(1)}%
          </div>
          <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 12, marginTop: 8 }}>
            {[c.person_low, c.person_high].map((p) => (
              <div key={p.id} style={{ border: "1px solid #1c1f26", borderRadius: 6, padding: 10 }}>
                <strong>{p.display_name ?? "Unknown"}</strong>
                <div style={{ color: "#9aa0aa", fontSize: 13 }}>{p.primary_email ?? "—"}</div>
                <button onClick={() => confirm(c.id, p.id)} style={{ ...btn, marginTop: 8 }}>
                  Keep this one
                </button>
              </div>
            ))}
          </div>
          <button onClick={() => reject(c.id)} style={{ ...btnGhost, marginTop: 10 }}>
            Not a match
          </button>
        </div>
      ))}
    </main>
  );
}

const card: React.CSSProperties = {
  border: "1px solid #1c1f26",
  borderRadius: 8,
  padding: "14px",
  marginTop: 12,
};
const btn: React.CSSProperties = {
  background: "#1f6feb",
  color: "white",
  border: 0,
  borderRadius: 6,
  padding: "8px 14px",
  cursor: "pointer",
};
const btnGhost: React.CSSProperties = {
  background: "transparent",
  color: "#9aa0aa",
  border: "1px solid #2a2f3a",
  borderRadius: 6,
  padding: "6px 12px",
  cursor: "pointer",
};
