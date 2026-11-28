export function accountToken(cookies: { get(name: string): { value: string } | undefined }) {
  return cookies.get('setu_account')?.value || '';
}

export function saveAccount(cookies: { set(name: string, value: string, options: Record<string, unknown>): void }, token: string) {
  cookies.set('setu_account', token, {
    httpOnly: true,
    path: '/',
    sameSite: 'lax',
    maxAge: 60 * 60 * 24 * 14,
  });
}

export function clearAccount(cookies: { delete(name: string, options: { path: string }): void }) {
  cookies.delete('setu_account', { path: '/' });
}
