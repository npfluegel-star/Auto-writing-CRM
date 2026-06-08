"use client";

import { use, useEffect, useState } from "react";
import { apiGet, PersonDetail } from "../../../lib/api";

export default function PersonPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = use(params);
  const [person, setPerson] = useState<PersonDetail | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    apiGet<PersonDetail>(`/api/people/${id}`)
      .then(setPerson)
      .catch((e) => setError(String(e)));
  }, [id]);

  if (error) return <main><p style={{ color: "#f08" }}>{error}</p></main>;
  if (!person) return <main><p>Loading…</p></main>;

  return (
    <main style={{ maxWidth: 760 }}>
      <a href="/people" style={{ color: "#6ea8fe" }}>← People</a>
      <h1>{person.display_name ?? person.primary_email ?? "Unknown"}</h1>
      <p style={{ color: "#9aa0aa" }}>
        {person.organization ?? "—"} · {person.emails.join(", ")}
      </p>

      <h2 style={{ marginTop: "2rem" }}>Interaction history</h2>
      {person.interactions.length === 0 && <p style={{ color: "#9aa0aa" }}>No interactions yet.</p>}
      {person.interactions.map((i) => (
        <div key={i.id} style={card}>
          <div style={{ display: "flex", justifyContent: "space-between", color: "#6b7280", fontSize: 13 }}>
            <span>{i.type} · {i.role}</span>
            <span>{i.occurred_at ? new Date(i.occurred_at).toLocaleString() : ""}</span>
          </div>
          {i.subject && <div style={{ fontWeight: 600, marginTop: 4 }}>{i.subject}</div>}
          {i.summary && <div style={{ color: "#cdd2da", marginTop: 4 }}>{i.summary}</div>}
        </div>
      ))}
    </main>
  );
}

const card: React.CSSProperties = {
  border: "1px solid #1c1f26",
  borderRadius: 8,
  padding: "12px 14px",
  marginTop: 10,
};
