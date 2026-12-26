import type { CSSProperties } from 'react';
import { f1, gearOutline, polar } from './drafting';

export const PRESENCE_LABELS = {
  thinking: '思考中', speaking: '说话中', voicing: '准备语音', idle: '',
  listening: '聆听中', connecting: '连接中', offline: '未连接',
};
export type PresenceState = keyof typeof PRESENCE_LABELS;

/** She is speaking in a conversation that is not the open one. */
export interface Elsewhere { title?: string; onGo: () => void }

/** How she is, in a word. The label is business truth: it switches in the same render, never stale, and only its short
 *  entrance is presentation. She listens only while the microphone is open; otherwise nothing is said of a quiet one.
 *  What moves with it is the line under her name (VoiceScope). */
export function PresenceIndicator({ state, elsewhere }: { state: PresenceState; elsewhere?: Elsewhere | null }) {
  if (elsewhere) {
    return (
      <div className="ws2-presence is-elsewhere" role="status" data-presence={state}>
        {elsewhere.title
          ? <button type="button" aria-label={`在「${elsewhere.title}」里说话`} onClick={elsewhere.onGo}>在「<span>{elsewhere.title}</span>」里说话</button>
          : '在别的会话里说话'}
      </div>
    );
  }
  return (
    <div className="ws2-presence" role="status" data-presence={state}>
      {PRESENCE_LABELS[state] && <span key={state} className="ws2-presence-label">{PRESENCE_LABELS[state]}</span>}
    </div>
  );
}

/*
 * Stand-in for the asset pack's thinking ring, drawn from each sheet's own figure:
 *  - SG: two wheels of the clock movement in mesh. 12 and 7 teeth: one turn of the large wheel is twelve teeth of
 *    the small one, 12/7 of a turn, so the loop is seamless.
 *  - β: the Lorenz attractor in small, a bright stretch running along it.
 * Both are drawn in on arrival; under reduced motion they stand still (log.css).
 */
const GEAR_A = { at: [11, 12.5], n: 12, r: 8 };
const GEAR_B = (() => {
  const r = (GEAR_A.r * 7) / 12, d = GEAR_A.r + r, a = (-25 * Math.PI) / 180;
  return { at: [f1(GEAR_A.at[0] + d * Math.cos(a)), f1(GEAR_A.at[1] + d * Math.sin(a))], n: 7, r };
})();
const WHEEL_A = gearOutline(GEAR_A.n, GEAR_A.r);
const WHEEL_B = gearOutline(GEAR_B.n, GEAR_B.r);
/* a tooth of the large wheel points at the small one (-25°); the small wheel turns a gap towards it */
const MESH_B = f1(155 - 360 / 7 / 2 - 2 * (360 / 7));
/* nine time units of the attractor, taken after the orbit has settled and while it crosses between the lobes */
const SMALL_ORBIT = (() => {
  const f = ([x, y, z]: number[]) => [10 * (y - x), x * (28 - z) - y, x * y - (8 / 3) * z];
  let p = [1, 1, 1];
  let d = '';
  for (let i = 0; i < 2500; i++) {
    const k1 = f(p), k2 = f(p.map((v, j) => v + 0.005 * k1[j])), k3 = f(p.map((v, j) => v + 0.005 * k2[j])), k4 = f(p.map((v, j) => v + 0.01 * k3[j]));
    p = p.map((v, j) => v + (0.01 / 6) * (k1[j] + 2 * k2[j] + 2 * k3[j] + k4[j]));
    if (i >= 1600) d += `${i === 1600 ? 'M' : 'L'}${f1(p[0] * 0.62)} ${f1(-(p[2] - 25.5) * 0.62)}`;
  }
  return d;
})();

export function ThinkingMark({ worldline = 'steins_gate' }: { worldline?: 'steins_gate' | 'beta' }) {
  if (worldline === 'beta') {
    return (
      <svg className="ws2-thinking-mark is-orbit" viewBox="0 0 32 24" aria-hidden="true">
        <g transform="translate(16 12.5)">
          <path className="orbit" pathLength={100} d={SMALL_ORBIT} />
          <path className="tracer" pathLength={100} d={SMALL_ORBIT} />
        </g>
      </svg>
    );
  }
  return (
    <svg className="ws2-thinking-mark is-gears" viewBox="0 0 32 24" aria-hidden="true">
      <g transform={`translate(${GEAR_A.at[0]} ${GEAR_A.at[1]}) rotate(-25)`}>
        <g className="turn-a"><path className="gear" pathLength={1} d={WHEEL_A} /><circle r={2.4} /><circle className="pin" r={0.8} /></g>
      </g>
      <g transform={`translate(${GEAR_B.at[0]} ${GEAR_B.at[1]}) rotate(${MESH_B})`}>
        <g className="turn-b"><path className="gear" pathLength={1} d={WHEEL_B} /><circle r={1.5} /></g>
      </g>
    </svg>
  );
}

/*
 * The startup wait's SG mark (LocalBackendGate): the same two wheels in mesh, drawn large the way the login's plate
 * draws its train (Blueprint.tsx): finer teeth, a rim, crossings and a hub, so at this size they read as a clock's
 * going train rather than a settings cog. 30 and 10 teeth of one module: a turn of the wheel is three of the
 * pinion, so the loop is seamless. Drawn in a 640 × 480 space so the 0.1 rounding of the outlines stays invisible.
 */
const WHEEL = { at: [268, 240], n: 30, r: 190 };
const PINION = (() => {
  const r = (WHEEL.r * 10) / 30;
  const [dx, dy] = polar(WHEEL.r + r, -25);
  return { at: [f1(WHEEL.at[0] + dx), f1(WHEEL.at[1] + dy)], n: 10, r };
})();
const WHEEL_TEETH = gearOutline(WHEEL.n, WHEEL.r);
const PINION_TEETH = gearOutline(PINION.n, PINION.r);
/* five crossings, tapering from the hub to the rim */
const CROSSINGS = Array.from({ length: 5 }, (_, i) => {
  const a = (i * 72 * Math.PI) / 180;
  const at = (r: number, w: number) => `${f1(r * Math.cos(a) - w * Math.sin(a))} ${f1(r * Math.sin(a) + w * Math.cos(a))}`;
  return `M${at(40, 11)}L${at(150, 6)}M${at(40, -11)}L${at(150, -6)}`;
}).join('');
/* a tooth of the wheel points at the pinion (-25°); the pinion turns a gap towards it */
const PINION_MESH = 155 - 360 / PINION.n / 2;
const dly = (s: string) => ({ '--d': s }) as CSSProperties;

export function StartupWheels() {
  return (
    <svg className="ws2-gate-wheels" viewBox="0 0 640 480" aria-hidden="true">
      <g transform={`translate(${WHEEL.at[0]} ${WHEEL.at[1]}) rotate(-25)`}>
        <g className="turn-a">
          <path className="teeth" pathLength={1} d={WHEEL_TEETH} />
          <circle className="fine" pathLength={1} style={dly('.08s')} r={150} />
          <path className="fine" pathLength={1} style={dly('.16s')} d={CROSSINGS} />
          <circle className="fine" pathLength={1} style={dly('.2s')} r={40} />
          <circle className="pin" r={12} />
        </g>
      </g>
      <g transform={`translate(${PINION.at[0]} ${PINION.at[1]}) rotate(${PINION_MESH})`}>
        <g className="turn-b">
          <path className="teeth" pathLength={1} style={dly('.1s')} d={PINION_TEETH} />
          <circle className="fine" pathLength={1} style={dly('.22s')} r={20} />
          <circle className="pin" r={8} />
        </g>
      </g>
    </svg>
  );
}
