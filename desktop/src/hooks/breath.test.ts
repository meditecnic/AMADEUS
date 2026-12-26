import { expect, it } from 'vitest';
import { fallsSilentAt } from './breath';

const RATE = 8000;
/** Seconds of voice and, as negative numbers, of silence. */
const voice = (...parts: number[]) => Float32Array.from(parts.flatMap((part) => (
  Array.from({ length: Math.round(Math.abs(part) * RATE) }, (_, i) => (part > 0 ? 0.5 * Math.sin(i / 3) : 0.004 * Math.sin(i / 2)))
)));

it('stops where the voice draws breath, not in the middle of a word', () => {
  const at = fallsSilentAt(voice(1, -0.25, 1, -0.25, 2), RATE, 1.4)!;
  expect(at).toBeGreaterThan(2.25);
  expect(at).toBeLessThan(2.5);
});

it('takes the breath it is just drawing', () => {
  expect(fallsSilentAt(voice(1, -0.5, 3), RATE, 1)).toBeLessThan(1.5);
});

it('trails off between two syllables when no breath is near', () => {
  const at = fallsSilentAt(voice(1.8, -0.04, 6), RATE, 1)!;
  expect(at).toBeGreaterThanOrEqual(1.78);
  expect(at).toBeLessThan(1.86);
});

it('says the sentence to its end when little of it is left', () => {
  expect(fallsSilentAt(voice(2, -0.2, 0.5), RATE, 1.8)).toBeNull();
  expect(fallsSilentAt(new Float32Array(0), RATE, 0)).toBeNull();
});
