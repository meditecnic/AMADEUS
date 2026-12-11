import { afterEach, describe, expect, it } from 'vitest';
import { getOrCreateAmadeusSessionId } from './useAmadeusWS';

afterEach(() => {
  localStorage.clear();
});

describe('getOrCreateAmadeusSessionId', () => {
  it('keeps one session id for this browser once it has made it', () => {
    const first = getOrCreateAmadeusSessionId();
    expect(first).not.toBe('');
    expect(localStorage.getItem('amadeus_pc_session_id')).toBe(first);
    expect(getOrCreateAmadeusSessionId()).toBe(first);
  });

  it('reuses an id that is already stored', () => {
    localStorage.setItem('amadeus_pc_session_id', 'kept-session');
    expect(getOrCreateAmadeusSessionId()).toBe('kept-session');
  });
});
