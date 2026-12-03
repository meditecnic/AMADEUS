import { useEffect, useState, type ReactNode } from 'react';
import { DIVERGENCE, Nixie, type TubeState } from './workstation/Nixie';

/*
 * Direction B — the divergence meter, alone in a dark room, warming up while the local service starts. The tubes run
 * a cathode cycle (each digit lit in turn, as real nixie clocks do to keep their cathodes clean) in a slow wave from
 * left to right; when the service answers they tune and lock on this worldline's reading, the room lifts, and the
 * login comes up behind it.
 */

const N = 8;
const PERIOD = 3000;
const STAGGER = 120;
const SPAN = 900;
const DIGIT_MS = 82;
const LOCK_MS = 950;
const LOCK_SHARE = [0, 0, 0.07, 0.33, 0.5, 0.67, 0.83, 1];

/* At rest each tube holds this line's reading, faintly; the cycle runs every digit through it, then it settles back. */
const REST = 0.2;
function cycleState(t: number, base: string): TubeState {
  const text: string[] = [];
  const volt: number[] = [];
  const phase = t % PERIOD;
  for (let i = 0; i < N; i++) {
    const local = phase - i * STAGGER;
    const lit = local >= 0 && local < SPAN;
    if (base[i] === '.') {
      text.push('.');
      volt.push(lit ? 0.7 : REST);
      continue;
    }
    if (!lit) {
      text.push(base[i]);
      volt.push(REST);
      continue;
    }
    const k = local / SPAN;
    text.push(String((Number(base[i]) + 1 + Math.floor(local / DIGIT_MS)) % 10));
    volt.push(REST + Math.sin(Math.PI * k) * (0.95 - REST));
  }
  return { text: text.join(''), locked: Array(N).fill(false), volt, run: 0, tuning: true };
}

function lockState(t: number, value: string): TubeState {
  const lead = LOCK_MS * 0.3;
  const text: string[] = [];
  const locked: boolean[] = [];
  const volt: number[] = [];
  for (let i = 0; i < N; i++) {
    const at = lead + LOCK_SHARE[i] * (LOCK_MS - lead);
    if (value[i] === '.' || t >= at) {
      text.push(value[i]); locked.push(true); volt.push(1);
    } else {
      text.push(String(Math.floor(Math.random() * 10))); locked.push(false);
      volt.push(Math.random() < 0.12 ? 0.3 : 0.6 + Math.random() * 0.4);
    }
  }
  return { text: text.join(''), locked, volt, run: 1, tuning: locked.some((l) => !l) };
}

function useMeter(value: string, leaving: boolean, reduced: boolean) {
  const [state, setState] = useState<TubeState>(() => (leaving ? lockState(0, value) : cycleState(0, value)));
  useEffect(() => {
    if (reduced) return undefined;
    let raf = 0;
    let start = -1;
    let last = -1;
    const frame = (now: number) => {
      if (start < 0) start = now;
      const t = now - start;
      // about 30 updates a second is enough for a tube; it also keeps React's work down in a slow first frame
      if (last < 0 || now - last >= 33) {
        last = now;
        setState(leaving ? lockState(t, value) : cycleState(t, value));
      }
      if (!leaving || t < LOCK_MS + 40) raf = requestAnimationFrame(frame);
    };
    raf = requestAnimationFrame(frame);
    return () => cancelAnimationFrame(raf);
  }, [value, leaving, reduced]);
  return state;
}

export function GateMeter({ beta, leaving, reduced, children }: { beta: boolean; leaving: boolean; reduced: boolean; children?: ReactNode }) {
  const value = DIVERGENCE[beta ? 'beta' : 'steins_gate'];
  const state = useMeter(value, leaving, reduced);
  return (
    <div className={`gate-b${beta ? ' is-beta' : ''}${leaving ? ' is-leaving' : ''}`}>
      <div className="gate-b-room" aria-hidden="true" />
      <div className="gate-b-stack">
        <div className="gate-b-meter" aria-hidden="true">
          <Nixie value={value} size="xl" state={state} title="FIG. 0 · DIVERGENCE METER" ariaLabel="" />
        </div>
        {children}
      </div>
    </div>
  );
}
