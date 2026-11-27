import type { APIRoute } from 'astro';
import { fetchJson } from '../../lib/api';

export const prerender = false;

export const GET: APIRoute = async ({ url }) => {
  const field = url.searchParams.get('field') || '';
  const q = (url.searchParams.get('q') || '').trim();
  if ((field !== 'state' && field !== 'city') || q.length < 2) {
    return new Response(JSON.stringify({ values: [] }), {
      headers: { 'content-type': 'application/json' },
    });
  }
  try {
    const data = await fetchJson<{ values: { value: string; count: number }[] }>(
      `/api/facets?field=${encodeURIComponent(field)}&q=${encodeURIComponent(q)}`,
    );
    return new Response(JSON.stringify(data), {
      headers: { 'content-type': 'application/json', 'cache-control': 'no-store' },
    });
  } catch {
    return new Response(JSON.stringify({ values: [] }), {
      headers: { 'content-type': 'application/json' },
    });
  }
};
