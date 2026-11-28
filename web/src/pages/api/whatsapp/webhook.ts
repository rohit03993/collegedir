import type { APIRoute } from 'astro';

export const prerender = false;

function apiBase() {
  return import.meta.env.API_URL || 'http://127.0.0.1:8000';
}

async function forward(request: Request) {
  const incoming = new URL(request.url);
  const headers = new Headers();
  const signature = request.headers.get('x-hub-signature-256');
  if (signature) headers.set('x-hub-signature-256', signature);
  const contentType = request.headers.get('content-type');
  if (contentType) headers.set('content-type', contentType);
  const response = await fetch(`${apiBase()}/api/whatsapp/webhook${incoming.search}`, {
    method: request.method,
    headers,
    body: request.method === 'GET' ? undefined : Buffer.from(await request.arrayBuffer()),
  });
  return new Response(await response.arrayBuffer(), {
    status: response.status,
    headers: { 'content-type': response.headers.get('content-type') || 'text/plain' },
  });
}

export const GET: APIRoute = ({ request }) => forward(request);
export const POST: APIRoute = ({ request }) => forward(request);
