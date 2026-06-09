export const API_BASE =
  process.env.NEXT_PUBLIC_API_BASE_URL ?? "http://localhost:8000";

// All requests include the session cookie set by the FastAPI OAuth flow.
export async function apiGet<T>(path: string): Promise<T> {
  const res = await fetch(`${API_BASE}${path}`, {
    credentials: "include",
    cache: "no-store",
  });
  if (!res.ok) throw new Error(`${res.status} ${res.statusText}`);
  return res.json() as Promise<T>;
}

export async function apiPost<T>(path: string): Promise<T> {
  const res = await fetch(`${API_BASE}${path}`, {
    method: "POST",
    credentials: "include",
  });
  if (!res.ok) throw new Error(`${res.status} ${res.statusText}`);
  return res.json() as Promise<T>;
}

export type PersonSummary = {
  id: string;
  display_name: string | null;
  primary_email: string | null;
  organization: string | null;
  last_interaction_at: string | null;
};

export type Interaction = {
  id: string;
  type: string;
  role: string | null;
  subject: string | null;
  summary: string | null;
  sentiment: string | null;
  occurred_at: string | null;
};

export type PersonDetail = PersonSummary & {
  emails: string[];
  interactions: Interaction[];
};

export type PersonBrief = {
  id: string;
  display_name: string | null;
  primary_email: string | null;
};

export type MergeCandidate = {
  id: string;
  score: number;
  signals: Record<string, unknown> | null;
  person_low: PersonBrief;
  person_high: PersonBrief;
};

export async function apiPostBody<T>(path: string, body: unknown): Promise<T> {
  const res = await fetch(`${API_BASE}${path}`, {
    method: "POST",
    credentials: "include",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!res.ok) throw new Error(`${res.status} ${res.statusText}`);
  return res.json() as Promise<T>;
}
