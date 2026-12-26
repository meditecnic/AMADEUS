import { describe, expect, test } from 'vitest';
import cases from '../../../../contracts/working.cases.json';
import { nearer, Stopped, workOut, type Figures } from './working';

describe('a working sheet comes to what the backend says', () => {
  test.each(cases.cases)('$name', (one) => {
    const work = () => workOut(one.formula, one.lines as unknown as Figures, one.unit);
    if (one.answer !== undefined) {
      expect(work()).toBeCloseTo(one.answer, 9);
      return;
    }
    let stopped: unknown;
    try { work(); } catch (error) { stopped = error; }
    expect(stopped).toBeInstanceOf(Stopped);
    expect([(stopped as Stopped).message, (stopped as Stopped).waiting]).toEqual([one.stopped, one.waiting ?? false]);
  });

  test.each(cases.nearer)('$you against $her at $answer', (one) => {
    expect(nearer(one.you, one.her, one.answer)).toBe(one.is);
  });
});
