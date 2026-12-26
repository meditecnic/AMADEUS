import type { IdentityMode, Worldline } from './types';

/** Whose memory is being browsed: one session, one worldline, one identity. Nothing of another scope is shown in it. */
export type ChartScope = { sessionId: string; worldline: Worldline; identityMode: IdentityMode };

export function chartScopeKey(scope: ChartScope): string {
  return `${scope.sessionId}|${scope.worldline}|${scope.identityMode}`;
}
