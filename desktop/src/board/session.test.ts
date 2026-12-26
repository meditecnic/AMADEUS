import { expect, it, vi } from 'vitest'
import { BoardSession, type Scope } from './session'
import { solve, type Trip } from './solve'

const scope: Scope = { line: 'steins_gate', identity: 'self', conversation: 'a', turn: 'b', generation: 2 }
const plan: Trip = {
  kind: 'time', start: 1293, deadline: 1310, event: '末班',
  steps: [{ id: 'q', name: '排队', minutes: 10 }, { id: 'w', name: '步行', after: ['q'], minutes: 14 }],
}
const frame = { seq: 2, plan, complete: true }

it('defers reordering under a finger, releases only verified results and freezes a reply', () => {
  const retire = vi.fn()
  const board = new BoardSession(scope, retire)
  board.receive({ seq: 1, complete: false, plan: { ...plan, steps: [plan.steps[1]] } })
  expect(board.capture(scope)).toBeUndefined()
  board.receive(frame)
  const before = board.capture(scope)!
  expect(board.canPublish(before)).toBe(true)
  board.begin()
  board.move({ field: 'minutes', id: 'q', value: 2 })
  expect(board.capture(scope)).toBeUndefined()
  expect(retire).toHaveBeenCalledWith({ scope, version: before.version })
  board.receive({ ...frame, seq: 4, plan: { ...plan, steps: [...plan.steps].reverse() } })
  board.receive({ ...frame, seq: 3 })
  board.end()
  const reply = board.capture(scope)!
  expect(board.canPublish(before)).toBe(false)
  expect(solve(reply.plan)).toMatchObject({ slack: 1, end: 1309 })
  board.edit({ field: 'deadline', value: 1350 })
  expect(solve(board.capture(scope)!.plan)).toMatchObject({ slack: 41 })
  expect(solve(reply.plan)).toMatchObject({ slack: 1 })
  board.undo()
  expect(solve(board.capture(scope)!.plan)).toMatchObject({ slack: 1 })
  board.stop()
  board.receive({ ...frame, seq: 5 })
  expect(board.canPublish(reply)).toBe(false)
  expect(board.capture(scope)).toBeDefined()
})

it('will not drop an edited object or return a scene after erasure or a scope switch', () => {
  const board = new BoardSession(scope, () => {})
  board.receive(frame)
  board.edit({ field: 'minutes', id: 'q', value: 2 })
  for (const change of [{ line: 'beta' as const }, { identity: 'okabe' as const }, { generation: 3 },
    { conversation: 'z' }, { turn: 'c' }]) expect(board.capture({ ...scope, ...change })).toBeUndefined()
  board.receive({ ...frame, seq: 3, plan: { ...plan, steps: [{ id: 'a', name: '车', minutes: 4 }] } })
  expect(board.read().blocked).toBe(true)
  expect(solve(board.read().plan!)).toMatchObject({ slack: 1 })
  expect(board.capture(scope)).toBeUndefined()
  board.erase()
  board.receive({ ...frame, seq: 4 })
  expect(board.read().plan).toBeUndefined()
})
