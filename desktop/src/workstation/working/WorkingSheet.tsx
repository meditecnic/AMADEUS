import { useEffect, useRef, useState, type FormEvent, type KeyboardEvent, type PointerEvent, type ReactNode } from 'react';
import { type Estimate, type EstimateLine, type Move, type TrailStep, readNumber, resultWith, said, saidApart } from './estimate';
import { Ruler } from './Ruler';
import type { Who } from './working';

/*
 * A question both guess at and then take apart (services/estimates.py). Your number goes down face down before you see
 * hers or a single line; it cannot be changed. After that every figure is open: drag it, type it, or say that you
 * measured it. Where the two of you disagree both figures stay, and the rule shows what it comes to on either. Nobody
 * announces who is nearer; the sheet works it out.
 */

type Play = (move: Move) => void;
const VERDICT: Record<Who | 'even', string> = { you: '你更近', her: '她更近', even: '一样近' };

const written = (formula: string) => formula.replace(/\*/g, '×').replace(/\//g, '÷');

function verdict({ nearer: near, answer, stopped }: Estimate['result']): string | null {
  if (stopped || !near.you || !near.her) return null;
  if (near.you === near.her) return answer.you === answer.her ? VERDICT[near.you] : `不管听谁的，都是${VERDICT[near.you]}`;
  return `听你的，${VERDICT[near.you]}；听她的，${VERDICT[near.her]}`;
}

function NumberField({ label, unit, initial = '', autoFocus = false, onDone, onCancel, children }: {
  label: string; unit?: string; initial?: string; autoFocus?: boolean;
  onDone: (value: number) => void; onCancel?: () => void;
  children?: (submit: (then: (value: number) => void) => void) => ReactNode;
}) {
  const [text, setText] = useState(initial);
  const [wrong, setWrong] = useState(false);
  const field = useRef<HTMLInputElement>(null);
  useEffect(() => { if (autoFocus) field.current?.select(); }, [autoFocus]);
  const submit = (then: (value: number) => void) => {
    const value = readNumber(text);
    setWrong(value === null);
    if (value === null) field.current?.focus(); else then(value);
  };
  return (
    <form className="ws2-figure-form" data-wanted={initial ? undefined : ''} onSubmit={(event: FormEvent) => { event.preventDefault(); submit(onDone); }}
      onKeyDown={(event: KeyboardEvent) => { if (event.key === 'Escape' && onCancel) { event.preventDefault(); event.stopPropagation(); onCancel(); } }}>
      <span className="field">
        <input ref={field} aria-label={label} aria-invalid={wrong || undefined} inputMode="decimal" autoComplete="off" autoFocus={autoFocus}
          size={Math.max(4, text.length + 1)} value={text} onChange={(event) => { setText(event.target.value); setWrong(false); }} />
        {unit ? <span className="unit">{unit}</span> : null}
      </span>
      {children?.(submit)}
    </form>
  );
}

const PULL = 130;
const rounded = (value: number) => Number(value.toPrecision(2));

/** Your figure, or hers while you have none: pull it sideways, or press it to type. */
function Figure({ line, value, onTry, onSet, onEdit }: {
  line: EstimateLine; value: number; onTry: (value: number | null) => void; onSet: (value: number) => void; onEdit: () => void;
}) {
  const from = useRef<{ x: number; value: number; now: number } | null>(null);
  const pulled = useRef(false);
  const down = (event: PointerEvent<HTMLButtonElement>) => {
    if (event.button) return;
    from.current = { x: event.clientX, value, now: value };
    pulled.current = false;
    event.currentTarget.setPointerCapture?.(event.pointerId);
  };
  const move = (event: PointerEvent) => {
    if (!from.current) return;
    const far = event.clientX - from.current.x;
    if (!pulled.current && Math.abs(far) < 4) return;
    pulled.current = true;
    from.current.now = rounded(from.current.value * Math.exp(far / PULL));
    onTry(from.current.now);
  };
  const up = () => {
    const pull = from.current;
    from.current = null;
    if (!pull || !pulled.current) return;
    onTry(null);
    if (pull.now !== pull.value) onSet(pull.now);
  };
  return (
    <button type="button" className={`ws2-figure is-${line.by === 'you' || line.other !== null ? 'you' : 'her'}`}
      aria-label={`${line.name}，${said(value)} ${line.unit}，改`}
      onPointerDown={down} onPointerMove={move} onPointerUp={up}
      onPointerCancel={() => { from.current = null; pulled.current = false; onTry(null); }}
      onClick={() => { if (pulled.current) pulled.current = false; else onEdit(); }}
      onKeyDown={(event) => {
        const step = event.key === 'ArrowRight' || event.key === 'ArrowUp' ? 1 : event.key === 'ArrowLeft' || event.key === 'ArrowDown' ? -1 : 0;
        if (!step) return;
        event.preventDefault();
        const unitStep = 10 ** (Math.floor(Math.log10(value)) - 1);
        const next = Number((value + step * unitStep).toPrecision(6));
        if (next > 0) onSet(next);
      }}>
      {line.other !== null ? saidApart(value, line.by === 'you' ? line.other : line.value!) : said(value)}
    </button>
  );
}

function Line({ line, trying, busy, onTry, play }: {
  line: EstimateLine; trying: number | null; busy: boolean; onTry: (value: number | null) => void; play: Play;
}) {
  const [editing, setEditing] = useState(false);
  const yours = line.by === 'you' ? line.value : line.other;
  const hers = line.by === 'her' ? line.value : line.other;
  const split = line.other !== null || (trying !== null && line.by === 'her' && trying !== hers);
  const set = (value: number) => play({ act: 'set', name: line.name, value });
  if (line.value === null || editing) {
    return (
      <li className={`ws2-working-line${line.value === null ? ' is-empty' : ' is-editing'}`}>
        <span className="name">{line.name}</span>
        <NumberField label={line.name} unit={line.unit} autoFocus={editing} initial={editing ? String(yours ?? hers ?? '') : ''}
          onCancel={editing ? () => setEditing(false) : undefined} onDone={(value) => { setEditing(false); set(value); }}>
          {(submit) => (
            <>
              <button type="submit" disabled={busy}>写上</button>
              <button type="button" disabled={busy} onClick={() => submit((value) => { setEditing(false); play({ act: 'measure', name: line.name, value }); })}>量过的</button>
            </>
          )}
        </NumberField>
      </li>
    );
  }
  return (
    <li className={`ws2-working-line${split ? ' is-split' : ''}`}>
      <span className="name">{line.name}</span>
      <span className="figures">
        {split && hers !== null && (
          <button type="button" className="ws2-figure is-her is-rival" disabled={busy} aria-label={`${line.name}，听她的 ${said(hers)}`} onClick={() => play({ act: 'agree', name: line.name })}>
            {saidApart(hers, trying ?? yours ?? hers)}
          </button>
        )}
        <Figure line={trying !== null && line.by === 'her' ? { ...line, other: trying } : line} value={trying ?? yours ?? hers!} onTry={onTry} onSet={set} onEdit={() => setEditing(true)} />
        {line.measured && trying === null && <span className="measured" title="量过的">量</span>}
      </span>
      <span className="unit">{line.unit}</span>
    </li>
  );
}

const DID: Partial<Record<TrailStep['act'], string>> = {
  open: '出了题', bring: '从以前的对话拿来', guess: '扣下一个数', frame: '拆成几行', offer: '想换个算法', accept: '用了她的算法', decline: '没用她的算法', void: '这局不算了',
};

export function step({ by, act, name, from, to }: TrailStep): string {
  const who = by === 'you' ? '你' : '她';
  if (act === 'agree') return `${who}在「${name}」上让了`;
  if (act === 'measure') return `你量了「${name}」：${said(to!)}`;
  if (act === 'set') return from === null ? `${who}填了「${name}」：${said(to!)}` : `${who}把「${name}」从 ${saidApart(from, to!)} 写成 ${saidApart(to!, from)}`;
  return who + DID[act];
}

/** Every version of the sheet, newest first: what it came to then, and up to where she has seen it. */
function Trail({ estimate }: { estimate: Estimate }) {
  const unseen = new Set(estimate.untold);
  const lastSeen = [...estimate.trail].reverse().find((row) => !unseen.has(row.at))?.at;
  return (
    <ol className="ws2-trail" aria-label="改动">
      {[...estimate.trail].reverse().map((row) => {
        const { you, her } = row.answer;
        return (
          <li key={row.at} className={`is-${row.by}`}>
            {unseen.size > 0 && row.at === lastSeen && <em>她看到这里</em>}
            <span>{step(row)}</span>
            <span className="came-to">{you === undefined || her === undefined ? '' : you === her ? said(you) : `${said(you)} / ${said(her)}`}</span>
          </li>
        );
      })}
    </ol>
  );
}

export function WorkingSheet({ estimate, busy, canShow, onMove, onShow }: {
  estimate: Estimate;
  /** A move is on its way. */
  busy: boolean;
  /** She can be spoken to now. */
  canShow: boolean;
  onMove: Play;
  onShow: () => void;
}) {
  const [trying, setTrying] = useState<{ name: string; value: number } | null>(null);
  const [looking, setLooking] = useState(false);
  const { guess, unit } = estimate;
  const hers = estimate.trail.filter((row) => row.by === 'her').length;
  // What she just did to the sheet is looked at on the sheet.
  useEffect(() => { setLooking(false); }, [hers]);

  if (!unit) {
    return (
      <div className="ws2-working is-blank">
        <button type="button" className="ws2-working-key" disabled={!canShow} onClick={onShow}>让她拆</button>
      </div>
    );
  }
  if (guess.you === null) {
    return (
      <div className="ws2-working is-face-down">
        <NumberField label="你猜多少" unit={unit} onDone={(value) => onMove({ act: 'guess', value })}>
          {() => <button type="submit" className="ws2-working-key" disabled={busy}>扣下</button>}
        </NumberField>
        {estimate.her_guess_down && <p className="hers-down"><i aria-hidden="true" />她的已经扣着了</p>}
      </div>
    );
  }
  const result = trying ? resultWith(estimate, trying.name, trying.value) : estimate.result;
  const said_ = verdict(result);
  return (
    <div className={`ws2-working${estimate.void ? ' is-void' : ''}`}>
      <Ruler estimate={estimate} result={result} moving={trying !== null} />
      <p className="verdict" aria-live="polite">{estimate.void ? '这局不算' : said_ ?? (result.stopped ? result.stopped : '')}</p>
      <div className="scroll">
        {looking ? <Trail estimate={estimate} /> : (
          <>
            {estimate.offer && !estimate.void && (
              <div className="offer">
                <p>她想这样算：{written(estimate.offer.answer)}</p>
                {estimate.offer.lines.map((line) => <p key={line.name} className="added">{line.name}　{line.value === null ? '' : said(line.value)} {line.unit}</p>)}
                <button type="button" disabled={busy} onClick={() => onMove({ act: 'accept' })}>就这么算</button>
                <button type="button" disabled={busy} onClick={() => onMove({ act: 'decline' })}>不用</button>
              </div>
            )}
            <ul className="lines" inert={estimate.void || undefined}>
              {estimate.lines.map((line) => (
                <Line key={line.name} line={line} busy={busy} trying={trying?.name === line.name ? trying.value : null}
                  onTry={(value) => setTrying(value === null ? null : { name: line.name, value })} play={onMove} />
              ))}
            </ul>
            <p className="formula">{written(estimate.formula)}</p>
          </>
        )}
      </div>
      <footer className="keys">
        <button type="button" disabled={busy || estimate.undo === null} onClick={() => onMove({ act: 'undo' })}>撤销</button>
        {!estimate.void && guess.her !== null && <button type="button" disabled={busy} onClick={() => onMove({ act: 'void' })}>这局不算</button>}
        <button type="button" aria-expanded={looking} onClick={() => setLooking((on) => !on)}>改动 {estimate.trail.length}</button>
        {estimate.untold.length > 0 && <button type="button" className="show" disabled={!canShow} onClick={onShow}>让她看</button>}
      </footer>
    </div>
  );
}
