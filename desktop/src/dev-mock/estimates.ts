import type { SheetEstimate } from '../protocol.generated';
import type { Estimate, EstimateLine, Result, TrailStep } from '../workstation/working/estimate';
import { nearer, Stopped, workOut, type Figures, type Who } from '../workstation/working/working';
import type { Reply } from './data';
import type { Script } from './drafting';

/*
 * Working sheets (backend/app/services/estimates.py): the moves, and everything read from them. She plays from a script:
 * asked to guess, she lays out the coffee sheet; shown a figure that is not hers, she gives in when she is told she is
 * wrong and stands by hers otherwise; asked for another way, she proposes one.
 */

type Written = { name: string; unit: string; value: number | null };
type Played = { at: number; by: Who; act: TrailStep['act'] | 'undo'; told?: boolean; held?: boolean; name?: string; value?: number;
  question?: string; unit?: string; answer?: string; lines?: Written[]; of?: number; root?: string };
type Laid = { id: string; no: number; moves: Played[] };
type Lying = { question: string; unit: string; formula: string; lines: Map<string, EstimateLine>; offer: Estimate['offer']; guess: Record<Who, number | null>; void: boolean };

const COFFEE: Played[] = [
  { at: 0, by: 'her', act: 'guess', value: 7 },
  { at: 0, by: 'her', act: 'frame', unit: '公斤', answer: '每天几杯 * 每杯用豆 * 一年几天', lines: [
    { name: '每天几杯', unit: '杯/天', value: null }, { name: '每杯用豆', unit: '克/杯', value: 10 }, { name: '一年几天', unit: '天', value: 300 },
  ] },
];
const ANOTHER_WAY: Played = { at: 0, by: 'her', act: 'offer', answer: '每天几杯 * 每杯用豆 * 一年几天 * 不倒掉的', lines: [{ name: '不倒掉的', unit: '%', value: 90 }] };
const FINAL = new Set(['open', 'bring', 'guess', 'frame', 'void']);
const refused = (why: string): Reply => ({ status: 422, body: { detail: { code: 'move_refused', why } } });
const missing = (code: string): Reply => ({ status: 404, body: { detail: { code } } });

const line = ({ name, unit, value }: Written): EstimateLine => ({ name, unit, value, by: value === null ? null : 'her', measured: false, other: null });
const standing = (moves: Played[]) => {
  const back = new Set(moves.filter((move) => move.act === 'undo').map((move) => move.of));
  return moves.filter((move) => move.act !== 'undo' && !back.has(move.at));
};
const untold = (moves: Played[]) => moves.filter((move) => move.by === 'you' && !move.told);

function write(row: EstimateLine, move: Played) {
  const { by, act } = move;
  const value = move.value ?? null;
  if (act === 'agree') {
    if (row.other !== null && row.by === by) Object.assign(row, { value: row.other, by: by === 'you' ? 'her' : 'you', measured: false });
    row.other = null;
  } else if (act === 'measure') Object.assign(row, { value, by, measured: true, other: null });
  else if (row.value === null || row.by === by) Object.assign(row, { value, by, measured: false });
  else row.other = value;
  if (row.other === row.value) row.other = null;
}

function play(sheet: Lying, move: Played) {
  if (move.act === 'open') sheet.question = move.question!;
  else if (move.act === 'guess') sheet.guess[move.by] = move.value!;
  else if (move.act === 'frame') {
    Object.assign(sheet, { unit: move.unit, formula: move.answer, lines: new Map(move.lines!.map((row) => [row.name, line(row)])) });
  } else if (move.act === 'offer') sheet.offer = { answer: move.answer!, lines: move.lines! };
  else if (move.act === 'accept' || move.act === 'decline') {
    if (move.act === 'accept' && sheet.offer) {
      sheet.formula = sheet.offer.answer;
      for (const row of sheet.offer.lines) if (!sheet.lines.has(row.name)) sheet.lines.set(row.name, line(row));
      for (const name of sheet.lines.keys()) if (!sheet.formula.includes(name)) sheet.lines.delete(name);
    }
    sheet.offer = null;
  } else if (move.act === 'void') sheet.void = true;
  else if (move.name && sheet.lines.has(move.name)) write(sheet.lines.get(move.name)!, move);
}

const blank = (): Lying => ({ question: '', unit: '', formula: '', lines: new Map(), offer: null, guess: { you: null, her: null }, void: false });
function lay(moves: Played[]) {
  const sheet = blank();
  for (const move of standing(moves)) play(sheet, move);
  return sheet;
}

function comesTo(sheet: Lying): Result {
  const found: Result = { answer: {}, nearer: {}, stopped: null, waiting: false };
  try {
    if (!sheet.formula) throw new Stopped('还没有拆开', true);
    for (const whose of ['you', 'her'] as const) {
      const figures: Figures = Object.fromEntries([...sheet.lines].map(([name, row]) => [name, [row.other === null || row.by === whose ? row.value : row.other, row.unit]]));
      const theirs = whose === 'her' && sheet.offer;
      if (theirs) for (const row of theirs.lines) figures[row.name] ??= [row.value, row.unit];
      const answer = found.answer[whose] = workOut(theirs ? theirs.answer : sheet.formula, figures, sheet.unit);
      if (sheet.guess.you !== null && sheet.guess.her !== null && !sheet.void) found.nearer[whose] = nearer(sheet.guess.you, sheet.guess.her, answer);
    }
  } catch (error) {
    if (!(error instanceof Stopped)) throw error;
    return { answer: {}, nearer: {}, stopped: error.message, waiting: error.waiting };
  }
  return found;
}

const undoable = (moves: Played[]) => standing(moves).reverse().find((move) => move.by === 'you' && !FINAL.has(move.act));

function view({ id, no, moves }: Laid): Estimate {
  const sheet = lay(moves);
  const hidden = sheet.guess.you === null && !sheet.void;
  const before = blank();
  const trail = standing(moves).map((move): TrailStep => {
    const row = before.lines.get(move.name ?? '');
    const from = row ? row.other ?? row.value : null;
    play(before, move);
    return { at: move.at, by: move.by, act: move.act as TrailStep['act'], name: move.name ?? null, from,
      to: move.act === 'guess' ? null : move.value ?? null, answer: hidden ? {} : comesTo(before).answer };
  });
  const news = untold(moves);
  return {
    id, no, question: sheet.question, unit: sheet.unit, formula: hidden ? '' : sheet.formula, lines: hidden ? [] : [...sheet.lines.values()],
    offer: hidden ? null : sheet.offer, guess: { you: sheet.guess.you, her: hidden ? null : sheet.guess.her },
    her_guess_down: sheet.guess.her !== null, void: sheet.void,
    result: hidden ? { answer: {}, nearer: {}, stopped: null, waiting: true } : comesTo(sheet),
    trail, undo: undoable(moves)?.at ?? null, untold: news.map((move) => move.at), held: news.length > 0 && news.every((move) => move.held),
  };
}

const s = (ja: string, zh: string, emotion: string, delayMs: number) => ({ ja, zh, emotion, delayMs });

export function createEstimates() {
  const desks = new Map<string, Laid[]>();
  let made = 0;
  let clock = Date.now();
  const deskOf = (conversationId: string) => {
    if (!desks.has(conversationId)) desks.set(conversationId, []);
    return desks.get(conversationId)!;
  };
  const now = () => { clock = Math.max(clock + 1, Date.now()); return clock; };
  const put = (conversationId: string, moves: Played[]): Laid => {
    const desk = deskOf(conversationId);
    const laid = { id: `mock-estimate-${++made}`, no: Math.max(0, ...desk.map((row) => row.no)) + 1, moves };
    desk.push(laid);
    return laid;
  };
  const rootOf = (laid: Laid) => laid.moves.find((move) => move.act === 'bring')?.root ?? laid.id;

  function deskView(conversationId: string, others: string[]) {
    const here = deskOf(conversationId);
    const elsewhere = others.flatMap((other) => deskOf(other).map((laid) => ({ other, laid })));
    const last = (laid: Laid) => laid.moves[laid.moves.length - 1].at;
    const latest = new Map<string, Laid>();
    for (const laid of [...here, ...elsewhere.map((row) => row.laid)]) {
      const seen = latest.get(rootOf(laid));
      if (!seen || last(laid) > last(seen)) latest.set(rootOf(laid), laid);
    }
    const taken = new Set(here.map(rootOf));
    const won = [...latest.values()].map((laid) => comesTo(lay(laid.moves)).nearer).map(({ you, her }) => (you === her ? you : undefined));
    return {
      estimates: here.map(view),
      shelf: elsewhere.filter(({ laid }) => !taken.has(rootOf(laid)) && latest.get(rootOf(laid)) === laid)
        .map(({ other, laid }) => ({ conversation_id: other, estimate_id: laid.id, question: lay(laid.moves).question, at: last(laid) }))
        .sort((a, b) => b.at - a.at),
      score: { you: won.filter((who) => who === 'you').length, her: won.filter((who) => who === 'her').length },
    };
  }

  function yourMove(laid: Laid, asked: Record<string, unknown>): Played | string {
    const sheet = lay(laid.moves);
    const act = asked.act as Played['act'];
    const move: Played = { at: now(), by: 'you', act };
    if (act === 'undo') {
      const last = undoable(laid.moves);
      return last ? { ...move, of: last.at } : 'nothing_to_undo';
    }
    if (sheet.void) return 'void';
    if (act === 'void') return sheet.guess.you !== null && sheet.guess.her !== null ? move : 'not_yet';
    const value = typeof asked.value === 'number' && asked.value > 0 && asked.value < 1e18 ? asked.value : null;
    if (act === 'guess') {
      if (!sheet.unit) return 'not_laid_out';
      if (sheet.guess.you !== null) return 'locked';
      return value === null ? 'not_a_number' : { ...move, value };
    }
    if (sheet.guess.you === null) return 'guess_first';
    if (act === 'accept' || act === 'decline') return sheet.offer ? move : 'no_offer';
    const row = sheet.lines.get(String(asked.name));
    if (!row) return 'no_such_line';
    if (act === 'agree') return row.other === null ? 'nothing_to_agree' : { ...move, name: row.name };
    return value === null ? 'not_a_number' : { ...move, name: row.name, value };
  }

  /** `known` tells whose conversations these are: the ones of the same identity the person has on this worldline. */
  function handle(path: string, method: string, body: Record<string, unknown>, known: Array<{ id: string; identity_mode: string }>): Reply | null {
    const asked = path.match(/^\/api\/conversations\/([^/]+)\/estimates(?:\/([^/]+)\/moves)?$/);
    if (!asked) return null;
    const conversation = known.find((row) => row.id === asked[1]);
    if (!conversation) return missing('conversation_not_found');
    const others = known.filter((row) => row.id !== conversation.id && row.identity_mode === conversation.identity_mode).map((row) => row.id);
    if (!asked[2]) {
      if (method === 'GET') return { status: 200, body: deskView(conversation.id, others) };
      const from = body.from as { conversation_id: string; estimate_id: string } | undefined;
      if (!from) {
        const question = String(body.question ?? '').trim();
        if (!question || question.length > 60) return refused('question');
        return { status: 201, body: view(put(conversation.id, [{ at: now(), by: 'you', act: 'open', question }])) };
      }
      const source = others.includes(from.conversation_id) ? deskOf(from.conversation_id).find((row) => row.id === from.estimate_id) : undefined;
      if (!source) return missing('estimate_not_found');
      const kept = source.moves.filter((move) => move.act !== 'bring').map(({ held: _held, ...move }) => move);
      return { status: 201, body: view(put(conversation.id, [...kept, { at: now(), by: 'you', act: 'bring', root: rootOf(source) }])) };
    }
    const laid = deskOf(conversation.id).find((row) => row.id === asked[2]);
    if (!laid) return missing('estimate_not_found');
    if (body.act === 'hold' || body.act === 'show') {
      for (const move of untold(laid.moves)) move.held = body.act === 'hold';
    } else {
      const move = yourMove(laid, body);
      if (typeof move === 'string') return refused(move);
      laid.moves.push(move);
    }
    return { status: 200, body: view(laid) };
  }

  /** The person's moves that go out with a line, now known to her. */
  function tell(conversationId: string) {
    return deskOf(conversationId).flatMap((laid) => {
      const fresh = untold(laid.moves);
      if (!fresh.some((move) => !move.held)) return [];
      for (const move of fresh) move.told = true;
      return [{ estimate_id: laid.id, moves: fresh.map((move) => move.at) }];
    });
  }

  /** Her reply to a line, when it has to do with a sheet. `hand` writes what she does on it into `script.sheets`. */
  function begin(conversationId: string, turnId: string, content: string, shown: boolean): (Script & { hand?: () => void }) | null {
    const desk = deskOf(conversationId);
    const laid = desk[desk.length - 1];
    const sheet = laid ? lay(laid.moves) : null;
    const sheets: SheetEstimate[] = [];
    const wrote = (on: Laid, moves: Played[]) => {
      const mine = moves.map((move) => ({ ...move, at: now() }));
      on.moves.push(...mine);
      sheets.push({ id: `${turnId}-${on.id}`, kind: 'estimate', no: on.no, title: lay(on.moves).question, estimate_id: on.id, moves: mine.map((move) => move.at) });
    };
    const split = sheet ? [...sheet.lines.values()].find((row) => row.other !== null) : undefined;
    if (sheet?.question && !sheet.unit && shown) {
      return { searchMs: 0, sheets, acts: [{ ms: 900 }], hand: () => wrote(laid, COFFEE), sentences: [
        s('分けておいたわ。先に伏せなさい。', '拆好了。你先扣。', 'intellectual', 500),
      ] };
    }
    if (!shown && /估|猜|赌/.test(content) && !sheet?.unit) {
      return { searchMs: 0, sheets, acts: [{ ms: 900 }], hand: () => wrote(put(conversationId, [{ at: now(), by: 'her', act: 'open', question: '你一年喝掉多少咖啡豆' }]), COFFEE), sentences: [
        s('いいわ、受けて立つ。', '行，我接了。', 'happy', 500),
        s('私のはもう伏せたから、次はあなた。', '我的已经扣下了，该你了。', 'intellectual', 1000),
      ] };
    }
    if (split && /错|不对|服/.test(content)) {
      return { searchMs: 0, sheets, acts: [{ ms: 700 }], hand: () => wrote(laid, [{ at: 0, by: 'her', act: 'agree', name: split.name }]), sentences: [
        s('……わかったわよ。そこは譲る。', '……知道了。那一行我让。', 'annoyed', 600),
      ] };
    }
    if (sheet?.formula && !sheet.offer && /换.*算/.test(content)) {
      return { searchMs: 0, sheets, acts: [{ ms: 700 }], hand: () => wrote(laid, [ANOTHER_WAY]), sentences: [
        s('飲み残しを忘れてない？', '你是不是忘了没喝完倒掉的？', 'intellectual', 600),
      ] };
    }
    if (split && shown) {
      return { searchMs: 0, sheets, sentences: [
        s(`「${split.name}」、本気でそう思ってるの？`, `「${split.name}」，你当真这么觉得？`, 'annoyed', 600),
        s('私は変えないから。', '我不改。', 'annoyed', 900),
      ] };
    }
    return shown ? { searchMs: 0, sheets, sentences: [s('ふうん、見たわ。', '嗯，看到了。', 'neutral', 600)] } : null;
  }

  /** Messages were erased: what she did in them goes, and a sheet that was opened there with it. */
  function erase(conversationId: string, sheets?: SheetEstimate[]) {
    if (!sheets) { desks.delete(conversationId); return; }
    const gone = new Set(sheets.flatMap((sheet) => sheet.moves));
    desks.set(conversationId, deskOf(conversationId).map((laid) => ({ ...laid, moves: laid.moves.filter((move) => !gone.has(move.at)) }))
      .filter((laid) => laid.moves.some((move) => move.act === 'open')));
  }

  return { handle, tell, begin, erase };
}
