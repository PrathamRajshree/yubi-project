// Every figure on screen comes from these calls; the UI computes nothing it displays as a fact.
export type Json = Record<string, any>;

async function req(path: string, init?: RequestInit): Promise<Json | Json[]> {
  const r = await fetch(path, init);
  const body = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(`${r.status}: ${JSON.stringify(body)}`);
  return body;
}

export const api = {
  runs: () => req("/api/v1/runs") as Promise<Json[]>,
  summary: (id: string) => req(`/api/v1/runs/${id}/summary`) as Promise<Json>,
  portfolios: (id: string) => req(`/api/v1/runs/${id}/portfolios`) as Promise<Json[]>,
  portfolio: (id: string, cid: string) =>
    req(`/api/v1/runs/${id}/portfolios/${cid}`) as Promise<Json>,
  rejections: (id: string) => req(`/api/v1/runs/${id}/rejections?limit=200`) as Promise<Json>,
  verify: (id: string) => req(`/api/v1/runs/${id}/verify`) as Promise<Json>,
  stress: (body: Json) =>
    req("/api/v1/stress", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    }) as Promise<Json>,
  order: (id: string, key: string, body: Json) =>
    req(`/api/v1/runs/${id}/orders`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "Idempotency-Key": key },
      body: JSON.stringify(body),
    }) as Promise<Json>,
};
