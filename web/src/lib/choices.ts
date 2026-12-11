import { adminFetch } from './admin';

export type SavedChoice = {
  position: number;
  seatKey: string;
  college: string;
  slug: string | null;
  branch: string;
  quota: string;
  roundName: string;
  gender: string;
  openingRank: number | null;
  closingRank: number | null;
  chance: string;
};

export async function readChoices(token: string) {
  return adminFetch<{ choices: SavedChoice[]; limit: number }>(token, '/api/account/choices');
}

export async function writeChoices(token: string, choices: SavedChoice[]) {
  await adminFetch(token, '/api/account/choices', {
    method: 'PUT',
    body: JSON.stringify({
      choices: choices.map((item) => ({
        seatKey: item.seatKey,
        college: item.college,
        slug: item.slug || '',
        branch: item.branch,
        quota: item.quota,
        roundName: item.roundName,
        gender: item.gender,
        openingRank: item.openingRank,
        closingRank: item.closingRank,
        chance: item.chance,
      })),
    }),
  });
}

export function choiceFromForm(form: FormData): SavedChoice {
  const opening = String(form.get('opening_rank') || '');
  const closing = String(form.get('closing_rank') || '');
  return {
    position: 0,
    seatKey: String(form.get('seat_key') || ''),
    college: String(form.get('college') || ''),
    slug: String(form.get('slug') || '') || null,
    branch: String(form.get('branch') || ''),
    quota: String(form.get('quota') || ''),
    roundName: String(form.get('round_name') || ''),
    gender: String(form.get('gender') || ''),
    openingRank: opening ? Number(opening) : null,
    closingRank: closing ? Number(closing) : null,
    chance: String(form.get('chance') || ''),
  };
}

export function changeChoices(list: SavedChoice[], intent: string, picked: SavedChoice) {
  const index = list.findIndex((item) => item.seatKey === picked.seatKey);
  if (intent === 'choice-add') {
    if (index >= 0) return { choices: list, error: '' };
    if (list.length >= 40) return { choices: list, error: 'The list already has 40 choices. Remove one to add another.' };
    return { choices: [...list, picked], error: '' };
  }
  if (index < 0) return { choices: list, error: '' };
  const next = list.slice();
  if (intent === 'choice-remove') next.splice(index, 1);
  if (intent === 'choice-up' && index > 0) {
    const [item] = next.splice(index, 1);
    next.splice(index - 1, 0, item);
  }
  if (intent === 'choice-down' && index < next.length - 1) {
    const [item] = next.splice(index, 1);
    next.splice(index + 1, 0, item);
  }
  return { choices: next, error: '' };
}
