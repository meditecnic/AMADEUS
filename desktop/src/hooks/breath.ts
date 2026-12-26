const WINDOW_S = 0.02;
const BREATH_S = 0.1;
const QUIET = 0.06;
/** Someone who is broken into does not fall silent on the instant. */
const REACTION_S = 0.15;
/** Nobody keeps talking for longer than this into what the other one says. */
const PATIENCE_S = 1.5;
/** A sentence with less than this left of it is said to its end. */
const NEARLY_DONE_S = 1;
/** Without a breath she trails off, between two syllables, somewhere in here. */
const TRAIL_OFF_S = [0.5, 1.1] as const;

/** When a voice that has got to `from` seconds falls silent after being broken into; null: at the end of its sentence. */
export function fallsSilentAt(samples: Float32Array, rate: number, from: number): number | null {
  if (samples.length / rate - from < NEARLY_DONE_S) return null;
  const size = Math.round(rate * WINDOW_S);
  const loud: number[] = [];
  for (let start = 0; start + size <= samples.length; start += size) {
    let sum = 0;
    for (let i = start; i < start + size; i += 1) sum += samples[i] ** 2;
    loud.push(Math.sqrt(sum / size));
  }
  const quiet = QUIET * loud.reduce((peak, level) => Math.max(peak, level), 0);
  let run = 0;
  for (let at = Math.ceil((from + REACTION_S) / WINDOW_S); at < Math.min(loud.length, (from + PATIENCE_S) / WINDOW_S); at += 1) {
    run = loud[at] <= quiet ? run + 1 : 0;
    if (run * WINDOW_S >= BREATH_S) return at * WINDOW_S;
  }
  let softest = Math.ceil((from + TRAIL_OFF_S[0]) / WINDOW_S);
  for (let at = softest; at < Math.min(loud.length, (from + TRAIL_OFF_S[1]) / WINDOW_S); at += 1) {
    if (loud[at] < loud[softest]) softest = at;
  }
  return softest * WINDOW_S;
}
