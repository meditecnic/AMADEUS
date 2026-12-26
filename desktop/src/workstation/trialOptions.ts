import { useEffect, useSyncExternalStore } from 'react';
import { apiFetch } from '../apiBase';

/** Trial branch only, never for main: what the person can switch between in the complete trial copy. */
export type TrialOptions = { available: boolean; persona: 'grounded' | 'usual'; old_talk: boolean; pacing: boolean };
export type TrialChange = Partial<Omit<TrialOptions, 'available'>>;

export const RECOMMENDED: Required<TrialChange> = { persona: 'grounded', old_talk: true, pacing: true };

let current: TrialOptions = { available: false, persona: 'usual', old_talk: true, pacing: true };
const listeners = new Set<() => void>();

const take = (options: TrialOptions) => {
  current = options;
  listeners.forEach((listener) => listener());
};

async function ask(init?: RequestInit): Promise<boolean> {
  try {
    const response = await apiFetch('/api/trial/options', init);
    if (response.ok) take(await response.json() as TrialOptions);
    return response.ok;
  } catch {
    return false;
  }
}

export const changeTrialOptions = (change: TrialChange) => ask({
  method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(change),
});

const subscribe = (listener: () => void) => {
  listeners.add(listener);
  return () => { listeners.delete(listener); };
};

/** The switches as the backend has them; asked for once it can be reached. */
export function useTrialOptions(ready = false): TrialOptions {
  useEffect(() => { if (ready) void ask(); }, [ready]);
  return useSyncExternalStore(subscribe, () => current);
}
