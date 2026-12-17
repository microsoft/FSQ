import { PLATFORM_IDS, type PlatformId } from '../../api/types';

export interface RunRoute { platform?: PlatformId; run?: string; step?: string; error?: string }
const routeKeys = ['platform', 'run', 'step'] as const;
const invalid = { error: 'Invalid Run address. Use a valid platform and Run identity.' };
const unsafeIdentity = /[\p{Cc}\p{Zl}\p{Zp}]/u;

export function isRunId(value: string) {
  return Boolean(value.trim()) && value !== '.' && value !== '..' && !/[\\/]/.test(value) && !unsafeIdentity.test(value);
}

export function parseRunRoute(hash: string): RunRoute | null {
  if (hash !== '#runs' && !hash.startsWith('#runs?')) return null;
  const query = new URLSearchParams(hash.slice(6));
  const legacyScope = query.getAll('workspace');
  if (legacyScope.length && !(legacyScope.length === 1 && legacyScope[0] === 'quick-test')) return invalid;
  query.delete('workspace');
  const route: RunRoute = {};
  for (const [key, value] of query) {
    if (!value.trim() || unsafeIdentity.test(value) || query.getAll(key).length !== 1) return invalid;
    if (key === 'platform' && PLATFORM_IDS.includes(value as PlatformId)) route.platform = value as PlatformId;
    else if (key === 'run' && isRunId(value)) route.run = value;
    else if (key === 'step') route.step = value;
    else return invalid;
  }
  if ((route.run && !route.platform) || (route.step && !route.run)) return invalid;
  return route;
}

export function runHash(route: RunRoute): string {
  const query = new URLSearchParams();
  for (const key of routeKeys) if (route[key]) query.set(key, route[key]);
  return `#runs${query.size ? `?${query}` : ''}`;
}
