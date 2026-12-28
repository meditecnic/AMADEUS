import { describe, expect, it } from 'vitest';
import { safeSheets } from './transcript';

const board = {
  id: 'board-1', no: 1, title: '条件', kind: 'board',
  plan: {
    kind: 'time', event: '末班', deadline: 1310,
    steps: [{ id: 'queue', name: '排队', minutes: 10 }],
  },
};

const sources = {
  id: 'sources-1', no: 1, title: '来源', kind: 'sources', query: '天气', untrusted: true,
  items: [{ title: '天气', site: 'example', url: 'https://example.test/weather', excerpt: '晴。' }],
};

describe('safeSheets', () => {
  it('keeps good sheets while isolating malformed boards and sources', () => {
    expect(safeSheets([
      { kind: 'board', id: 'bad-plan', no: 2, title: '坏', plan: { kind: 'load', unit: 'g', limit: 8000 } },
      { kind: 'sources', id: 'bad-source', no: 2, title: '坏', query: '坏', untrusted: true, items: [{}] },
      board, sources,
    ])).toEqual([board, sources]);
  });

  it('drops duplicate sheet ids and cyclic or dangling board dependencies', () => {
    expect(safeSheets([
      board,
      { ...board, title: '重复' },
      { ...board, id: 'cycle', plan: { ...board.plan, steps: [
        { id: 'a', name: '甲', minutes: 1, after: ['b'] },
        { id: 'b', name: '乙', minutes: 1, after: ['a'] },
      ] } },
      { ...board, id: 'dangling', plan: { ...board.plan, steps: [
        { id: 'a', name: '甲', minutes: 1, after: ['missing'] },
      ] } },
    ])).toEqual([board]);
  });
});
