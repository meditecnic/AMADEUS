interface Part { id: string; name: string }
export interface Step extends Part { minutes: number | null; after?: string[] }
export interface Trip {
  kind: 'time'
  start?: number
  deadline: number
  event: string
  lead?: number
  steps: Step[]
}
export interface Item extends Part {
  amount: number | null
  count?: number
  fixed?: boolean
  outside?: boolean
}
export interface Load {
  kind: 'load'
  unit: 'g' | 'fen' | 'ml'
  limit: number
  items: Item[]
  people?: number
}
export type Plan = Trip | Load

function whole(n: number | null, max = 1e9): n is number {
  return n !== null && Number.isInteger(n) && n >= 0 && n <= max
}

function valid(parts: unknown): parts is Part[] {
  if (!Array.isArray(parts) || parts.length === 0 || parts.length > 24) return false
  const rows = parts as unknown[]
  return rows.every((part): part is Part => {
    if (!part || typeof part !== 'object') return false
    const row = part as Record<string, unknown>
    return typeof row.id === 'string' && /^[a-z][a-z0-9_]{0,23}$/.test(row.id) &&
      typeof row.name === 'string' && Boolean(row.name.trim()) && row.name.length <= 48
  }) && new Set(rows.map(part => (part as Part).id)).size === rows.length
}

const invalid = { kind: 'invalid' } as const

function schedule(trip: Trip) {
  const { steps, deadline, lead = 0 } = trip
  if (!valid(steps) || !whole(deadline, 2879) || !whole(lead, 1440) ||
    (trip.start !== undefined && !whole(trip.start, 2879))) return invalid
  const ids = new Set(steps.map(step => step.id))
  if (steps.some(step => {
    const after = step.after ?? []
    return (step.after !== undefined && !Array.isArray(step.after)) ||
      after.some(id => typeof id !== 'string' || !ids.has(id)) ||
      new Set(after).size !== after.length
  })) return invalid

  // Edges define the order. A join waits for the last incoming activity.
  const remaining = new Set(steps)
  const ends = new Map<string, number>()
  const spans = []
  while (remaining.size) {
    const step = [...remaining].find(s => s.after?.every(id => ends.has(id)) ?? true)
    if (!step) return { kind: 'conflict' } as const
    if (step.minutes === null) return { kind: 'missing', name: step.name } as const
    if (!whole(step.minutes, 1440)) return invalid
    const from = Math.max(0, ...(step.after ?? []).map(id => ends.get(id)!))
    const to = from + step.minutes
    ends.set(step.id, to)
    spans.push({ ...step, minutes: step.minutes, from, to })
    remaining.delete(step)
  }
  const length = Math.max(...ends.values())
  const due = deadline - lead
  const start = trip.start ?? due - length
  const end = start + length
  return { kind: 'time' as const, start, end, due, deadline, slack: due - end, spans }
}

export function solve(plan: Plan) {
  if (!plan || typeof plan !== 'object' || !('kind' in plan)) return invalid
  if (plan.kind === 'time') {
    if (!Array.isArray(plan.steps)) return invalid
    return schedule(plan)
  }
  if (plan.kind !== 'load' || !Array.isArray(plan.items)) return invalid
  const { limit, items, people = 1 } = plan
  if (!valid(items) || !whole(limit) || !whole(people, 100) || !people ||
    !['g', 'fen', 'ml'].includes(plan.unit)) return invalid
  let total = 0
  for (const item of items) {
    if (item.amount === null) return { kind: 'missing', name: item.name } as const
    if (!whole(item.amount) || !whole(item.count ?? 1, 10000) ||
      item.count === 0 || (item.fixed && item.outside)) return invalid
    if (!item.outside) total += item.amount * (item.count ?? 1)
  }
  const shares = Array.from({ length: people }, (_, i) =>
    Math.floor(total / people) + Number(i < total % people))
  return { kind: 'load' as const, total, limit, slack: limit - total, shares }
}
