import { apiFetch } from '../../apiBase';
import { ApiError } from '../dataApi';
import { nearer, Stopped, workOut, type Figures, type Who } from './working';

/** contracts/protocol.v1.json, definitions `estimate` and `estimate_desk`. */
export interface EstimateLine { name: string; unit: string; value: number | null; by: Who | null; measured: boolean; other: number | null }
type By<T> = Partial<Record<Who, T>>;
export interface Result { answer: By<number>; nearer: By<Who | 'even'>; stopped: string | null; waiting: boolean }
export interface TrailStep {
  at: number; by: Who; name: string | null; from: number | null; to: number | null; answer: By<number>;
  act: 'open' | 'bring' | 'guess' | 'frame' | 'set' | 'measure' | 'agree' | 'offer' | 'accept' | 'decline' | 'void';
}
export interface Estimate {
  id: string; no: number; question: string; unit: string; formula: string; lines: EstimateLine[];
  offer: { answer: string; lines: Array<{ name: string; unit: string; value: number | null }> } | null;
  guess: Record<Who, number | null>; her_guess_down: boolean; void: boolean; result: Result;
  trail: TrailStep[]; undo: number | null; untold: number[]; held: boolean;
}
export interface ShelfRow { conversation_id: string; estimate_id: string; question: string; at: number }
export interface Desk { estimates: Estimate[]; shelf: ShelfRow[]; score: Record<Who, number> }
export type Move =
  | { act: 'guess'; value: number } | { act: 'set' | 'measure'; name: string; value: number } | { act: 'agree'; name: string }
  | { act: 'accept' | 'decline' | 'void' | 'undo' | 'hold' | 'show' };

export interface DeskScope { sessionId: string; worldline: string; conversationId: string }

async function ask<T>(scope: DeskScope, tail = '', body?: unknown): Promise<T> {
  const query = new URLSearchParams({ session_id: scope.sessionId, worldline: scope.worldline });
  const response = await apiFetch(`/api/conversations/${encodeURIComponent(scope.conversationId)}/estimates${tail}?${query}`, body === undefined
    ? undefined : { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
  if (!response.ok) throw new ApiError(response.status, `http_${response.status}`);
  return await response.json() as T;
}

export async function readDesk(scope: DeskScope): Promise<Desk> {
  const desk = await ask<Desk>(scope);
  if (!Array.isArray(desk?.estimates)) throw new ApiError(502, 'invalid_response');
  return desk;
}
export const openEstimate = (scope: DeskScope, question: string) => ask<Estimate>(scope, '', { question });
export const bringEstimate = (scope: DeskScope, row: ShelfRow) =>
  ask<Estimate>(scope, '', { from: { conversation_id: row.conversation_id, estimate_id: row.estimate_id } });
export const moveOn = (scope: DeskScope, id: string, move: Move) => ask<Estimate>(scope, `/${encodeURIComponent(id)}/moves`, move);

/** The result with one figure of yours held at `value` while you drag it. */
export function resultWith(estimate: Estimate, name: string, value: number): Result {
  const figures = (whose: Who): Figures => Object.fromEntries(estimate.lines.map((line) => {
    if (line.name !== name) return [line.name, [line.other === null || line.by === whose ? line.value : line.other, line.unit]];
    // Hers stays beside yours, unless the figure was yours to begin with and she has none.
    const hers = line.by === 'her' ? line.value : line.other;
    return [line.name, [whose === 'you' || hers === null ? value : hers, line.unit]];
  }));
  const found: Result = { answer: {}, nearer: {}, stopped: null, waiting: false };
  const { you, her } = estimate.guess;
  try {
    for (const whose of ['you', 'her'] as const) {
      const lines = figures(whose);
      if (whose === 'her') for (const line of estimate.offer?.lines ?? []) lines[line.name] ??= [line.value, line.unit];
      const answer = workOut(whose === 'her' && estimate.offer ? estimate.offer.answer : estimate.formula, lines, estimate.unit);
      found.answer[whose] = answer;
      if (you !== null && her !== null && !estimate.void) found.nearer[whose] = nearer(you, her, answer);
    }
  } catch (error) {
    if (!(error instanceof Stopped)) throw error;
    return { answer: {}, nearer: {}, stopped: error.message, waiting: error.waiting };
  }
  return found;
}

const trim = (value: number, digits = 3) => String(Number(value.toPrecision(digits)));

/** A number as it is written on the sheet. */
export function said(value: number): string {
  if (value >= 1e8) return `${trim(value / 1e8)} 亿`;
  if (value >= 1e4) return `${trim(value / 1e4)} 万`;
  return value >= 1000 ? String(Math.round(value)) : trim(value);
}

/** Two figures, said with as many digits as it takes to tell them apart. */
export function saidApart(value: number, other: number): string {
  if (said(value) !== said(other)) return said(value);
  return value >= 1e4 ? said(value) : trim(value, 5);
}

/** `9`, `1.5万`, `2亿`, with or without a comma. */
export function readNumber(text: string): number | null {
  const found = /^(\d+(?:\.\d+)?|\.\d+)\s*(万|亿)?$/.exec(text.trim().replace(/[,，]/g, ''));
  if (!found) return null;
  const value = Number(found[1]) * (found[2] === '万' ? 1e4 : found[2] === '亿' ? 1e8 : 1);
  return value > 0 && value < 1e18 ? value : null;
}

export const disputed = (estimate: Estimate) => estimate.lines.some((line) => line.other !== null) || estimate.offer !== null;
