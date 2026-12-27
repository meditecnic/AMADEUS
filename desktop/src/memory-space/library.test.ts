import { describe, expect, it } from 'vitest';
import { diariesIn, parseLines, parseTalks, sittingAt, sittingsOf, type Line, type Talk } from './library';
import { railScale, nearestTo, yOf } from './railScale';
import { excerpt, hitsInTalk } from './seek';

const at = (text: string) => Date.parse(`${text}+08:00`);
const talk = (from: string, until = from): Talk => ({ id: 't', title: '实验记录', no: 1, firstAt: at(from), lastAt: at(until), selected: false });
const line = (id: number, when: string, text = '记录', zh = ''): Line => ({ id, who: zh ? 'her' : 'you', text, zh, at: at(when), timed: true, attachments: [], sheets: [] });
const scope = { sessionId: 's', worldline: 'steins_gate' as const, identityMode: 'self' as const };

describe('talks and their lines', () => {
  it('leaves out a talk of another identity, and one that does not say whose it is', () => {
    const row = { created_at: '2026-10-05T12:00:00Z', last_active_at: '2026-10-05T12:10:00Z', title: '实验记录' };
    const { talks, rows } = parseTalks([{ ...row, id: 'a', identity_mode: 'self' }, { ...row, id: 'b', identity_mode: 'okabe' }, { ...row, id: 'c' }], scope);
    expect(talks.map((item) => item.id)).toEqual(['a']);
    expect(rows).toBe(3);
  });

  it('reads a line without its mood tag, keeps one that is only a picture, and puts an undated one with its neighbour', () => {
    const lines = parseLines([
      { id: 1, role: 'user', content: '', attachments: [{ id: 'p', kind: 'image', name: 'photo.png' }], created_at: '2026-10-05T12:00:00Z' },
      { id: 2, role: 'assistant', content: '[EMO:neutral] 記録は順調よ。', translation: null, created_at: null },
      { id: 3, role: 'system', content: 'x', created_at: '2026-10-05T12:00:00Z' },
      { id: 4, role: 'user', content: '  ', created_at: '2026-10-05T12:00:00Z' },
    ], Date.parse('2026-10-01T00:00:00Z'));
    expect(lines.map((item) => item.id)).toEqual([1, 2]);
    expect(lines[1]).toMatchObject({ text: '記録は順調よ。', zh: '', at: Date.parse('2026-10-05T12:00:00Z'), timed: false });
    expect(lines[0].timed).toBe(true);
  });

  it('parts a talk where it fell silent, and finds the part a moment belongs to', () => {
    const lines = [line(1, '2026-10-05T21:00'), line(2, '2026-10-05T23:50'), line(3, '2026-10-06T00:20'), line(4, '2026-10-08T09:00')];
    const parts = sittingsOf(talk('2026-10-05T21:00', '2026-10-08T09:00'), lines);
    expect(parts.map((part) => part.lines)).toEqual([3, 1]);
    expect(sittingAt(parts, { talkId: 't', at: at('2026-10-06T00:00') })?.key).toBe(parts[0].key);
    expect(sittingAt(parts, { talkId: 't', at: at('2026-10-08T01:00') })?.key).toBe(parts[1].key);
    expect(sittingAt(parts, { talkId: 'elsewhere', at: at('2026-10-06T00:00') })).toBeNull();
  });

  it('a diary goes with the part its range ends in, or closes the talk when it has none', () => {
    const lines = [line(1, '2026-10-05T21:00'), line(2, '2026-10-05T21:10'), line(3, '2026-10-08T09:00')];
    const diary = { diaryId: 'd', conversationId: 't', bodyJa: '', bodyZh: '', writtenAt: '2026-10-05T14:00:00Z', sourceCount: 2, firstMessageId: 1, lastMessageId: 2 };
    expect(diariesIn([diary], 't', lines.slice(0, 2), lines)).toHaveLength(1);
    expect(diariesIn([diary], 't', lines.slice(2), lines)).toHaveLength(0);
    const loose = { ...diary, firstMessageId: null, lastMessageId: null };
    expect(diariesIn([loose], 't', lines.slice(0, 2), lines)).toHaveLength(0);
    expect(diariesIn([loose], 't', lines.slice(2), lines)).toHaveLength(1);
    expect(diariesIn([loose], 'other', lines, lines)).toHaveLength(0);
  });
});

describe('looking through what was said', () => {
  it('cuts around the match and keeps its own case', () => {
    const cut = excerpt(`${'前'.repeat(40)}Notes${'后'.repeat(90)}`, 'notes')!;
    expect(cut.match).toBe('Notes');
    expect(cut.before).toBe(`…${'前'.repeat(16)}`);
    expect(cut.after.endsWith('…')).toBe(true);
    expect(excerpt('记录', '没有')).toBeNull();
  });

  it('counts a line and its translation once, and the title only when no line matched', () => {
    const lines = [line(1, '2026-10-05T21:00', '記録は順調よ。', '记录很顺利。')];
    expect(hitsInTalk(talk('2026-10-05T21:00'), lines, '記録')).toHaveLength(1);
    expect(hitsInTalk(talk('2026-10-05T21:00'), lines, '。')).toHaveLength(1);
    expect(hitsInTalk(talk('2026-10-05T21:00'), lines, '实验')[0]).toMatchObject({ kind: 'talk', place: { lineId: 1 } });
  });
});

describe('the ruler of days', () => {
  const today = at('2026-12-26T12:00');
  it.each([['a week', '2026-12-20T09:00'], ['two months', '2026-10-27T09:00'], ['three years', '2023-12-20T09:00']])('puts %s on it in order, today on top', (_, first) => {
    const days = Array.from({ length: 40 }, (__, i) => at(first) + ((today - at(first)) * i) / 40);
    const scale = railScale(at(first), today, 700, days[20]);
    const heights = days.map((day) => yOf(scale, day));
    expect([...heights].sort((a, b) => b - a)).toEqual(heights);
    expect(Math.max(...heights)).toBeLessThanOrEqual(700);
    expect(Math.min(...heights)).toBeGreaterThanOrEqual(0);
    expect(nearestTo(scale, days, heights[20])).toBe(20);
  });

  it('opens the month being read when there are many', () => {
    const month = (focus: string) => { const scale = railScale(at('2023-12-20T09:00'), today, 700, at(focus)); return yOf(scale, at('2025-03-01T00:00')) - yOf(scale, at('2025-03-31T00:00')); };
    expect(month('2025-03-15T00:00')).toBeGreaterThan(4 * month('2026-06-15T00:00'));
  });
});
