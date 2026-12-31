import { API_URL } from '@/lib/api';

export const kinds = ['individual', 'sole_trader', 'business'] as const;
const statuses = ['not_selected', 'verification_required', 'review_expired', 'policy_required',
  'restricted', 'wallet_missing', 'wallet_paused', 'eligible_preview'] as const;
type Status = typeof statuses[number];
export type Agent = { id: string; name: string; selected: boolean; ASPORE: Status; USDT: Status };
export type Profile = { version: number; country: string | null; kind: typeof kinds[number] | null; agents: Agent[] };
export type Draft = { version: number; country: string; kind: string; agent_ids: string[] };

// ISO 3166-1 alpha-2, localized by the browser.
const codes = 'AD AE AF AG AI AL AM AO AQ AR AS AT AU AW AX AZ BA BB BD BE BF BG BH BI BJ BL BM BN BO BQ BR BS BT BV BW BY BZ CA CC CD CF CG CH CI CK CL CM CN CO CR CU CV CW CX CY CZ DE DJ DK DM DO DZ EC EE EG EH ER ES ET FI FJ FK FM FO FR GA GB GD GE GF GG GH GI GL GM GN GP GQ GR GS GT GU GW GY HK HM HN HR HT HU ID IE IL IM IN IO IQ IR IS IT JE JM JO JP KE KG KH KI KM KN KP KR KW KY KZ LA LB LC LI LK LR LS LT LU LV LY MA MC MD ME MF MG MH MK ML MM MN MO MP MQ MR MS MT MU MV MW MX MY MZ NA NC NE NF NG NI NL NO NP NR NU NZ OM PA PE PF PG PH PK PL PM PN PR PS PT PW PY QA RE RO RS RU RW SA SB SC SD SE SG SH SI SJ SK SL SM SN SO SR SS ST SV SX SY SZ TC TD TF TG TH TJ TK TL TM TN TO TR TT TV TW TZ UA UG UM US UY UZ VA VC VE VG VI VN VU WF WS YE YT ZA ZM ZW'.split(' ');
export function countries(locale: string) {
  const names = new Intl.DisplayNames(locale, { type: 'region' });
  return codes.map(code => ({ code, name: names.of(code) ?? code }))
    .sort((a, b) => a.name.localeCompare(b.name, locale));
}

function valid(profile: Profile) {
  return Number.isSafeInteger(profile.version) && profile.version >= 0
    && (profile.country === null || codes.includes(profile.country))
    && (profile.kind === null || kinds.some(kind => kind === profile.kind))
    && Array.isArray(profile.agents) && profile.agents.every(a => typeof a.id === 'string'
      && typeof a.name === 'string' && typeof a.selected === 'boolean'
      && statuses.includes(a.ASPORE) && statuses.includes(a.USDT))
    && new Set(profile.agents.map(a => a.id)).size === profile.agents.length;
}

function send(token: string, signal: AbortSignal, update?: Draft | number) {
  const url = API_URL + '/api/v1/users/me/recipient-profile';
  const headers = { Authorization: 'Bearer ' + token };
  const shared: RequestInit = { signal, cache: 'no-store', redirect: 'error', headers };
  if (typeof update === 'number') return fetch(url + '?version=' + update, { ...shared, method: 'DELETE' });
  if (!update) return fetch(url, { ...shared, method: 'GET' });
  return fetch(url, { ...shared, method: 'PUT', body: JSON.stringify(update),
    headers: { ...headers, 'Content-Type': 'application/json' } });
}

export async function requestProfile(token: string, signal: AbortSignal, update?: Draft | number) {
  try {
    const response = await send(token, signal, update);
    if (response.status === 404 && update === undefined) return 'hidden';
    if (response.status === 409) return 'conflict';
    if (response.ok) {
      const result: Profile = await response.json();
      if (valid(result)) return result;
    }
  } catch { /* Never surface transport details or private response bodies. */ }
  return update === undefined ? 'error' : 'failed';
}
