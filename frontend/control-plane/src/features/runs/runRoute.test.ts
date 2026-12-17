import { describe, expect, it } from 'vitest';
import { parseRunRoute, runHash } from './runRoute';

describe('durable Runs identity', () => {
  it('resolves an encoded legacy step address to the same canonical iOS report', () => {
    const route = parseRunRoute('#runs?workspace=quick-test&platform=ios&run=old-run&step=call%2F2');
    expect(route).toEqual({ platform: 'ios', run: 'old-run', step: 'call/2' });
    expect(runHash(route!)).toBe('#runs?platform=ios&run=old-run&step=call%2F2');
  });
  it('supports a unified list and iOS filtering without a Run ID', () => {
    expect(parseRunRoute('#runs')).toEqual({});
    expect(parseRunRoute('#runs?platform=ios')).toEqual({ platform: 'ios' });
  });
  it.each(['run=run-1', 'step=call', 'platform=other', 'workspace=other&platform=web&run=r', 'workspace=quick-test&workspace=quick-test', 'platform=web&run=%0A', 'platform=web&run=..', 'platform=web&run=bad%2Fname'])('rejects an invalid or ambiguous scope: %s', query => {
    expect(parseRunRoute('#runs?' + query)).toHaveProperty('error');
  });
});
