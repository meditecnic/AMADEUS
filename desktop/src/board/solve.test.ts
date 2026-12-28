import { expect, it } from 'vitest'
import { solve, type Plan } from './solve'

const trip: Plan = {
  kind: 'time', start: 1293, deadline: 1310, event: '末班',
  steps: [
    { id: 'w', name: '步行', minutes: 14, after: ['q'] },
    { id: 'q', name: '排队', minutes: 10 },
  ],
}

it('keeps dependencies across reorder and distinguishes arrival from departure', () => {
  expect(solve(trip)).toMatchObject({ start: 1293, end: 1317, slack: -7 })
  expect(solve({ ...trip, start: undefined, deadline: 600, lead: 120,
    steps: [{ id: 'a', name: '送猫', minutes: 30 },
      { id: 'b', name: '去机场', after: ['a'], minutes: 60 }] }))
    .toMatchObject({ start: 390, end: 480, due: 480, deadline: 600 })
})

it('returns an invalid result for malformed runtime plans without throwing', () => {
  expect(solve({ kind: 'load', unit: 'g', limit: 8000 } as Plan)).toEqual({ kind: 'invalid' })
  expect(solve({ kind: 'time', deadline: 1310, steps: undefined } as unknown as Plan)).toEqual({ kind: 'invalid' })
  expect(solve({ ...trip, steps: [{ id: 'a', name: '甲', minutes: 1, after: ['missing'] }] })).toEqual({ kind: 'invalid' })
})
