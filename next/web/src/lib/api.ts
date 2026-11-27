const API = import.meta.env.API_URL || "http://127.0.0.1:8020";

export async function api(path: string, init?: RequestInit) {
  const response = await fetch(`${API}${path}`, init);
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    const detail = typeof data.detail === "string" ? data.detail : "The request could not be completed.";
    throw new Error(detail);
  }
  return data;
}

export function media(path: string | null | undefined) {
  if (!path) return null;
  return `${API}${path}`;
}
