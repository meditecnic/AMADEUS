import type { SearchPool, Stage2Source, Stage2State, TurnExtras } from '../workstation/stage2/types';

/*
 * The page's end of the Stage 2 side channel (dev-mock/stage2.ts). Loaded only by workstation/stage2/source.ts behind
 * `import.meta.env.DEV`, so `npm run build` drops it with the branch; the cookies the scenario bridge writes pick the
 * scenario and the client, as for every other mock request.
 */

const OFF: Stage2State = { enabled: false, abilities: {} };

async function json<T>(response: Response): Promise<T | null> {
  if (!response.ok || !(response.headers.get('content-type') ?? '').includes('application/json')) return null;
  try { return await response.json() as T; } catch { return null; }
}

export const devStage2Source: Stage2Source = {
  async state() {
    try {
      const body = await json<Stage2State>(await fetch('/__mock/stage2/state', { cache: 'no-store' }));
      return body && typeof body.enabled === 'boolean' ? body : OFF;
    } catch {
      return OFF;
    }
  },
  async compose(request) {
    try {
      const response = await fetch('/__mock/stage2/compose', {
        method: 'POST', cache: 'no-store', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(request),
      });
      return response.ok;
    } catch {
      return false;
    }
  },
  async turns(conversationId) {
    try {
      const body = await json<{ turns: Record<string, TurnExtras> }>(
        await fetch(`/__mock/stage2/turns?conversation_id=${encodeURIComponent(conversationId)}`, { cache: 'no-store' }),
      );
      return body?.turns ?? {};
    } catch {
      return {};
    }
  },
  async searchPool() {
    try {
      return (await json<{ pool: SearchPool }>(await fetch('/__mock/stage2/search', { cache: 'no-store' })))?.pool ?? null;
    } catch {
      return null;
    }
  },
  async updateSearchPool(change) {
    try {
      const response = await fetch('/__mock/stage2/search', {
        method: 'POST', cache: 'no-store', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(change),
      });
      return (await json<{ pool: SearchPool }>(response))?.pool ?? null;
    } catch {
      return null;
    }
  },
};
