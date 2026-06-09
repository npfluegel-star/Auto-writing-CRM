const API = process.env.NEXT_PUBLIC_API_BASE_URL ?? "http://localhost:8000";

async function getApiStatus(): Promise<string> {
  try {
    const res = await fetch(`${API}/health`, { cache: "no-store" });
    const data = await res.json();
    return data.status ?? "unknown";
  } catch {
    return "unreachable";
  }
}

export default async function Home() {
  const status = await getApiStatus();
  return (
    <main style={{ maxWidth: 640 }}>
      <h1>Auto-Capture CRM</h1>
      <p style={{ color: "#9aa0aa" }}>A CRM that writes itself.</p>
      <p>
        API status: <strong>{status}</strong>
      </p>
      <p style={{ marginTop: "2rem" }}>
        <a href={`${API}/api/auth/google/login`} style={{ color: "#6ea8fe" }}>
          Connect Google →
        </a>
      </p>
      <nav style={{ display: "flex", gap: 16, marginTop: "2rem", flexWrap: "wrap" }}>
        {[
          ["People", "/people"],
          ["Search", "/search"],
          ["Nudges", "/nudges"],
          ["Action items", "/action-items"],
          ["Merge queue", "/merge-candidates"],
        ].map(([label, href]) => (
          <a key={href} href={href} style={{ color: "#6ea8fe", textDecoration: "none" }}>
            {label}
          </a>
        ))}
      </nav>
    </main>
  );
}
