import streaming from './scenarios/streaming.json';
import loginSuccess from './scenarios/login-success.json';
import loginFailure from './scenarios/login-failure.json';
import sessionList from './scenarios/session-list.json';
import memory from './scenarios/memory.json';
import empty from './scenarios/empty.json';
import error from './scenarios/error.json';
import offline from './scenarios/offline.json';
import shiftFailure from './scenarios/shift-failure.json';
import shiftSlow from './scenarios/shift-slow.json';
import erasureStuck from './scenarios/erasure-stuck.json';
import workstationLong from './scenarios/workstation-long.json';
import readyDelay from './scenarios/ready-delay.json';
import transportClose from './scenarios/transport-close.json';
import slice from './scenarios/slice.json';
import loginPasscode from './scenarios/login-passcode.json';
import { workstationFixture } from './workstation-fixture';
import { model } from './fixtures';

import memoryNew from './scenarios/memory-new.json';
import memoryLarge from './scenarios/memory-large.json';
import memoryHuge from './scenarios/memory-huge.json';
import memoryMid from './scenarios/memory-mid.json';
import memoryLoading from './scenarios/memory-loading.json';
import memoryUnavailable from './scenarios/memory-unavailable.json';
import memoryError from './scenarios/memory-error.json';
import type { MemorySeed } from './memory';
import type { DataSeed } from './data';
import type { ReplyEnding } from '../protocol.generated';
import dataCorrupt from './scenarios/data-corrupt.json';
import dataRestoreFailed from './scenarios/data-restore-failed.json';
import updateAvailable from './scenarios/update-available.json';
import updateBroken from './scenarios/update-broken.json';
import loginPasscodeUnreadable from './scenarios/login-passcode-unreadable.json';
import rollback from './scenarios/rollback.json';
import drafting from './scenarios/drafting.json';
import spokenAloud from './scenarios/spoken-aloud.json';
import together from './scenarios/together.json';
import trial from './scenarios/trial.json';
import { draftingModels } from './drafting-fixture';

export type Scenario = Omit<typeof streaming, 'errors' | 'delays' | 'chatError' | 'authError' | 'conversations' | 'memory'> & {
  conversations: Array<typeof streaming.conversations[number] & { model_id?: string }>;
  models: typeof model[];
  transport: { readyDelayMs: number; closeAfterReadyMs: number | null };
  memory: MemorySeed;
  errors: Array<{ method: string; pathPrefix: string; status: number; body: unknown }>;
  /** Holds matching REST replies back, e.g. to show a reading state. */
  delays: Array<{ method: string; pathPrefix: string; ms: number }>;
  chatError: string | null;
  chatErrorTrigger?: string;
  /** A line containing this holds its reply back by `slowReplyMs` before the first sentence, so it is still
   * running while a journey switches sessions or queues another line, however slow the machine. */
  slowReplyTrigger?: string;
  slowReplyMs?: number;
  /** A line containing this holds its reply after the first sentence by `pauseAfterFirstMs`, so a half-way reply
   * stays on screen long enough to read it and stop it. */
  pauseAfterFirstTrigger?: string;
  pauseAfterFirstMs?: number;
  /** A line containing this delays `turn.started` by `startDelayMs` so pre-start `turn.cancel` can be exercised. */
  /** How long after a sentence its subtitle comes, and how long for a line with the trigger. */
  subtitleDelayMs: number;
  /** A trial copy: its switches are there. */
  trial?: boolean;
  /** A line containing this gets its whole reply in one go, the way a model writes it. */
  burstTrigger?: string;
  lateSubtitleTrigger?: string;
  lateSubtitleMs?: number;
  startDelayTrigger?: string;
  startDelayMs?: number;
  replayDurationSec?: number;
  /** With her voice on, each sentence is followed after this many milliseconds by a tone as long as saying it takes. */
  fakeVoiceMs?: number;
  authError: string | null;
  /** The data routes' state: backups, a corrupt store, a failed restore. */
  data?: DataSeed;
  /** What /__mock/update offers: a newer version, and where the check or the download fails. */
  update?: { version?: string; date?: string; notes?: string; fail?: string; size?: number };
  /** Her replies are picked from the words of your line and bring sheets (drafting.ts). */
  drafting?: boolean;
  /** She plays along on working sheets (estimates.ts). */
  together?: boolean;
  erasureStuck?: boolean;
};
/** In every scenario a line containing `trigger` gets only the first `sentences` of the reply; `ending` says why. */
export const brokenReplies: ReadonlyArray<{ trigger: string; sentences: number; ending: ReplyEnding }> = [
  { trigger: '[MOCK_LIMIT]', sentences: 1, ending: { reason: 'length' } },
  { trigger: '[MOCK_BALANCE]', sentences: 0, ending: { reason: 'balance', detail: 'Insufficient Balance' } },
];
type Override = Omit<Partial<Scenario>, 'login' | 'shift'> & {
  extends?: string;
  login?: Partial<Scenario['login']>;
  shift?: Partial<Scenario['shift']>;
};

export const scenarios: Record<string, Scenario> = Object.fromEntries(
  [streaming, loginSuccess, loginFailure, sessionList, memory, memoryNew, memoryLarge, memoryHuge, memoryMid, memoryLoading, memoryUnavailable,
    memoryError, empty, error, offline, shiftFailure, shiftSlow, erasureStuck, workstationLong, readyDelay, transportClose, slice, loginPasscode,
    dataCorrupt, dataRestoreFailed, updateAvailable, updateBroken, loginPasscodeUnreadable, rollback, drafting, spokenAloud, together, trial]
    .map((override: Override) => [override.name!, {
      ...streaming, ...override,
      login: { ...streaming.login, ...override.login },
      shift: { ...streaming.shift, ...override.shift },
      models: [model],
      transport: { readyDelayMs: 0, closeAfterReadyMs: null, ...override.transport },
      ...(override.name === 'workstation-long' ? workstationFixture : {}),
      ...(override.name === 'drafting' ? { models: draftingModels } : {}),
    }]),
);

export function readCookie(cookies: string, key: string): string | undefined {
  const value = cookies.split(';').map(part => part.trim()).find(part => part.startsWith(`${key}=`))?.slice(key.length + 1);
  try { return value === undefined ? undefined : decodeURIComponent(value); } catch { return undefined; }
}

export function selectScenario(url: URL, cookies = ''): string {
  const name = url.searchParams.get('scenario') ?? readCookie(cookies, 'amadeus_mock_scenario') ?? 'streaming';
  return Object.prototype.hasOwnProperty.call(scenarios, name) ? name : 'streaming';
}
