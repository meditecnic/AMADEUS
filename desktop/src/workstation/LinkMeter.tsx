import { useEffect, useRef, useState, type CSSProperties } from 'react';
import { useReducedMotion } from '../design-system/useReducedMotion';
import { DIVERGENCE, Nixie, WORLDLINE_NAME, type TubeState } from './Nixie';
import './linkMeter.css';

/*
 * The link, told by the instrument that hangs on it (U 12-31): a switch, eight tubes, and a word that has no light of
 * its own. While the link is up the switch is closed, and the tubes light the word under them. When it drops, the
 * switch springs open, the tubes go out from its end, and what is wrong is written under them. While it is sought the
 * filaments are barely red and look for the reading; back up, they lock onto it from the left. SG keeps the second and
 * writes in chalk; β cools slowly, breathes, and throws a spark at the contact.
 */

type Worldline = 'steins_gate' | 'beta';
/** What the server says of the link (Workstation.tsx), and what that means for the current. */
export type Link = 'up' | 'connecting' | 'setup' | 'down';
type Power = 'up' | 'seek' | 'down';
/** `power` is what the instrument does, `tone` what the word means: a link just lost goes dark before it is sought. */
export interface Shown { power: Power; tone: Power; word: string }

const powerOf = (link: Link): Power => (link === 'up' ? 'up' : link === 'connecting' ? 'seek' : 'down');

/** A link renewed within this never shows as lost: changing the model reopens it, and the tubes would only flicker. */
const RENEWED_MS = 400;
/** The dark between losing the link and looking for it. */
const DARK_MS = 900;

export function useShownLink(link: Link, word: string): Shown {
  const [shown, setShown] = useState<Shown>(() => ({ power: powerOf(link), tone: powerOf(link), word }));
  useEffect(() => {
    const tone = powerOf(link);
    if (shown.power === tone && shown.tone === tone && shown.word === word) return;
    const lost = tone === 'seek' && shown.power === 'up';
    const dark = tone === 'seek' && shown.tone === 'seek' && shown.power === 'down';
    const timer = window.setTimeout(() => setShown({ power: lost ? 'down' : tone, tone, word }), lost ? RENEWED_MS : dark ? DARK_MS : 0);
    return () => window.clearTimeout(timer);
  }, [link, word, shown]);
  return shown;
}

/** When each tube finds its digit once the current is back, as a share of LOCK_MS: Nixie's own order. */
const LOCK_SHARE = [0, 0, .07, .33, .5, .67, .83, 1];
const LOCK_FROM = 130;
const LOCK_MS = 720;
const lockAt = (i: number) => LOCK_FROM + LOCK_SHARE[i] * LOCK_MS;

const lot = (a: number, b: number) => { const x = Math.sin(a * 127.1 + b * 311.7) * 43758.5453; return x - Math.floor(x); };
const digits = (reading: string, pick: (i: number) => number) => reading.replace(/\d/g, (_, i: number) => String(Math.floor(pick(i) * 10)));

/** What the tubes show: the reading, digits being looked for, or digits locking back onto the reading. */
function useTubes(meter: TubeState, power: Power, worldline: Worldline, settled: boolean): TubeState {
  const reducedMotion = useReducedMotion();
  const [own, setOwn] = useState<TubeState | null>(null);
  const before = useRef(power);
  const reading = useRef(meter);
  reading.current = meter;
  useEffect(() => {
    const was = before.current;
    before.current = power;
    if (power === 'down' || reducedMotion || settled || (power === 'up' && was === 'up')) { setOwn(null); return; }
    const { text, run } = reading.current;
    const start = performance.now();
    const all = <T,>(value: T) => Array<T>(text.length).fill(value);
    const step = () => {
      const t = performance.now() - start;
      if (power === 'seek') {
        // SG turns every digit on the second; β lets them go one after another.
        const turn = (i: number) => Math.floor(worldline === 'beta' ? t / 1300 - i * .11 : t / 1000);
        const seen = digits(text, (i) => lot(turn(i) + 3, i));
        setOwn((last) => (last?.text === seen ? last : { text: seen, locked: all(true), volt: all(1), run: 0, tuning: false }));
        return;
      }
      const locked = all(false).map((_, i) => t >= lockAt(i) || text[i] === '.');
      if (locked.every(Boolean)) { window.clearInterval(timer); setOwn(null); return; }
      const beat = Math.floor(t / 50);
      const rolled = digits(text, (i) => lot(beat, i + 9));
      setOwn({
        text: [...text].map((c, i) => (locked[i] ? c : rolled[i])).join(''),
        locked, volt: locked.map((_, i) => .45 + .4 * lot(beat, i + 40)), run: run + 1, tuning: true,
      });
    };
    const timer = window.setInterval(step, power === 'seek' ? 100 : 50);
    step();
    return () => window.clearInterval(timer);
  }, [power, worldline, reducedMotion, settled]);
  // The meter's own retuning (a worldline change) has the tubes first.
  return meter.tuning ? meter : own ?? meter;
}

export function LinkTubes({ meter, power, worldline, entering }: {
  meter: TubeState;
  power: Power;
  worldline: Worldline;
  /** The entrance lights the tubes itself. */
  entering: boolean;
}) {
  const tubes = useTubes(meter, power, worldline, entering);
  return (
    <>
      <span className="ws2-wl-tag" aria-hidden="true">{worldline === 'beta' ? 'β WORLDLINE' : 'STEINS;GATE'}</span>
      <span className="ws2-tubes">
        <Nixie value={tubes.text} state={tubes} label={DIVERGENCE[worldline]} size="sm" cold />
        <span className="ws2-tubes-fall" aria-hidden="true">
          {[...DIVERGENCE[worldline]].map((c, i) => (
            <i key={i} className={c === '.' ? 'is-point' : undefined} style={{ '--n': i, '--lock': `${lockAt(i)}ms` } as CSSProperties} />
          ))}
        </span>
      </span>
    </>
  );
}

/** How long the last word takes to go: ONLINE with the light it stood in, the others at once. */
const GONE_MS = { steins_gate: 500, beta: 850 };
const CLEARED_MS = 120;
/** A letter's width against a tube's, to find the tube each letter stands under. */
const LETTER_IN_TUBES = 7.6 / 14.7;

export function LinkWord({ shown, worldline }: { shown: Shown; worldline: Worldline }) {
  const reducedMotion = useReducedMotion();
  const [face, setFace] = useState(shown);
  const going = face.word !== shown.word;
  useEffect(() => {
    if (!going) return;
    const timer = window.setTimeout(() => setFace(shown), reducedMotion ? 0 : face.tone === 'up' ? GONE_MS[worldline] : CLEARED_MS);
    return () => window.clearTimeout(timer);
  }, [going, shown, face, worldline, reducedMotion]);
  const letters = [...face.word];
  return (
    <span key={face.word} className={`ws2-link-word is-${face.tone}${going ? ' is-going' : ''}`} aria-hidden="true">
      {letters.map((c, i) => {
        const over = Math.min(7, Math.max(0, Math.round(3.5 + (i - (letters.length - 1) / 2) * LETTER_IN_TUBES)));
        return <i key={i} style={{ '--i': i, '--n': over, '--lock': `${lockAt(over) - CLEARED_MS}ms` } as CSSProperties}>{c === ' ' ? '\u00a0' : c}</i>;
      })}
    </span>
  );
}

/** Where each speck off the contact goes, in the switch's own units, and how long it lasts. */
const SPARKS = [[-5.2, -1.6, 300], [-2.2, -7.4, 460], [.6, -3.4, 260], [3.2, -8.6, 520], [6, -2.4, 360]];

/** Disconnect, as a circuit draws it: a blade on a hinge, lying on its contact while the link is up. */
export function LinkSwitch({ power, worldline }: { power: Power; worldline: Worldline }) {
  const [thrown, setThrown] = useState(0);
  const last = useRef(power);
  useEffect(() => {
    if (last.current !== power && (last.current === 'up' || power === 'up')) setThrown((n) => n + 1);
    last.current = power;
  }, [power]);
  return (
    <svg className="ws2-switch" viewBox="0 0 24 24" aria-hidden="true" focusable="false">
      <path className="lead" d="M1 16.5H4.8M19.2 16.5H23" />
      <circle cx="6.5" cy="16.5" r="1.7" />
      <circle cx="17.5" cy="16.5" r="1.7" />
      <path className="blade" d="M7.9 15.4L18.6 7.4" />
      {worldline === 'beta' && thrown > 0 && (
        <g key={thrown} className="ws2-sparks">
          {SPARKS.map(([x, y, ms], i) => <circle key={i} cx="17.5" cy="14.6" r=".75" style={{ '--x': `${x}px`, '--y': `${y}px`, animationDuration: `${ms}ms` } as CSSProperties} />)}
        </g>
      )}
    </svg>
  );
}

export const meterName = (worldline: Worldline) => `世界线 ${WORLDLINE_NAME[worldline]} · ${DIVERGENCE[worldline]}%`;
