import type { Estimate, Result } from './estimate';
import { said } from './estimate';
import type { Who } from './working';

/*
 * Both guesses and the answer on one rule. Its scale is by times, as nearness is: twice too much stands as far off as
 * half. The guesses are flags planted above it and never move; the answer is the pointer below, and where the two of you
 * disagree it is the stretch between your figure and hers.
 */

const WIDTH = 560;
const EDGE = 16;
const AXIS = 92;
const HEIGHT: Record<Who, number> = { you: 26, her: 54 };

export function Ruler({ estimate, result, moving }: { estimate: Estimate; result: Result; moving: boolean }) {
  const { guess, unit } = estimate;
  const answers = [result.answer.you, result.answer.her].filter((value): value is number => value !== undefined);
  const marks = [guess.you, guess.her, ...answers].filter((value): value is number => value !== null);
  if (!marks.length) return null;
  let low = Math.floor(Math.log10(Math.min(...marks)) - 0.12);
  const high = Math.max(low + 1, Math.ceil(Math.log10(Math.max(...marks)) + 0.12));
  // A stretch of a few decades reads better than one that is all empty.
  low = Math.min(low, high - 1);
  const span = high - low;
  const at = (value: number) => EDGE + ((Math.log10(value) - low) / span) * (WIDTH - 2 * EDGE);
  const place = (value: number) => ({ transform: `translateX(${at(value).toFixed(1)}px)` });

  const ticks = [];
  for (let decade = low; decade <= high; decade += 1) {
    for (let step = 1; step < 10 && (decade < high || step === 1); step += 1) {
      const value = step * 10 ** decade;
      if (span > 5 && step > 1) continue;
      ticks.push(<line key={value} x1={at(value)} x2={at(value)} y1={AXIS} y2={AXIS + (step === 1 ? 9 : step === 5 ? 6 : 4)} />);
      if (step === 1) ticks.push(<text key={`${value}n`} x={at(value)} y={AXIS + 22} className="tick">{said(value)}</text>);
    }
  }

  const flags = (['you', 'her'] as const).filter((who) => guess[who] !== null);
  const leftmost = flags.length === 2 && guess.you! > guess.her! ? 'her' : 'you';
  const flag = (who: Who) => {
    const value = guess[who]!;
    const x = at(value);
    const left = flags.length === 2 ? who === leftmost && x > 96 : x > WIDTH - 96;
    const outward = left || x > WIDTH - 96;
    return (
      <g key={who} className={`flag is-${who}`} style={place(value)}>
        <path d={`M0 ${AXIS}V${HEIGHT[who]}h${outward ? -7 : 7}`} />
        <text x={outward ? -12 : 12} y={HEIGHT[who] + 5} textAnchor={outward ? 'end' : 'start'}>
          <tspan className="who">{who === 'you' ? '你' : '她'}</tspan> {said(value)}
        </text>
      </g>
    );
  };

  const [low_, high_] = [Math.min(...answers), Math.max(...answers)];
  const apart = answers.length === 2 && at(high_) - at(low_) > 1.5;
  const held = (value: number) => Math.min(WIDTH - 60, Math.max(60, at(value)));
  const yoursLow = result.answer.you === low_;
  // The two numbers keep clear of each other however short the stretch is.
  const squeeze = apart ? Math.max(0, (132 - (held(high_) - held(low_))) / 2) : 0;
  return (
    <svg className={`ws2-ruler${moving ? ' is-moving' : ''}`} viewBox={`0 10 ${WIDTH} 154`} role="img" aria-label={[
      ...flags.map((who) => `${who === 'you' ? '你猜' : '她猜'} ${said(guess[who]!)}${unit}`),
      ...(answers.length ? [apart ? `听你的是 ${said(result.answer.you!)}，听她的是 ${said(result.answer.her!)}` : `算出来 ${said(low_)}${unit}`] : []),
    ].join('；')}>
      <g className="scale"><line x1={EDGE} x2={WIDTH - EDGE} y1={AXIS} y2={AXIS} />{ticks}</g>
      {flags.map(flag)}
      {answers.length > 0 && (apart ? (
        <g className="stretch">
          <rect x={at(low_)} width={at(high_) - at(low_)} y={AXIS - 5} height={10} />
          <path d={`M${at(low_)} ${AXIS - 9}v18M${at(high_)} ${AXIS - 9}v18`} />
          {[low_, high_].map((value, place_) => (
            <text key={place_} x={held(value) + (place_ ? squeeze : -squeeze)} y={AXIS + 50} className={`answer is-end is-${(place_ === 0) === yoursLow ? 'you' : 'her'}`}>
              {said(value)}<tspan className="whose" x={held(value) + (place_ ? squeeze : -squeeze)} dy={18}>{(place_ === 0) === yoursLow ? '听你的' : '听她的'}</tspan>
            </text>
          ))}
        </g>
      ) : (
        <g className="needle">
          <path style={place(low_)} d={`M0 ${AXIS + 1}l5 10h-10zM0 ${AXIS}V${AXIS - 12}`} />
          <text style={{ transform: `translateX(${held(low_).toFixed(1)}px)` }} y={AXIS + 56} className="answer">{said(low_)}<tspan className="unit" dx={6}>{unit}</tspan></text>
        </g>
      ))}
    </svg>
  );
}
