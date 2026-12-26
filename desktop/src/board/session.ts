import { solve, type Plan } from './solve'

export type Edit =
  | { field: 'minutes'; id: string; value: number }
  | { field: 'deadline' | 'limit'; value: number }
  | { field: 'outside'; id: string; value: boolean }

export type Scope = {
  line: 'steins_gate' | 'beta'
  identity: 'self' | 'okabe'
  conversation: string
  generation: number
  turn: string
}
export type Frame = { seq: number; plan: Plan; complete: boolean }
export type Snapshot = { scope: Scope; version: number; plan: Plan }
export type Ticket = Pick<Snapshot, 'scope' | 'version'>

function matches(a: Scope, b: Scope) {
  return a.line === b.line && a.identity === b.identity && a.conversation === b.conversation &&
    a.generation === b.generation && a.turn === b.turn
}

function overlay(plan: Plan, edits: Edit[]): Plan | undefined {
  for (const e of edits) {
    if (plan.kind === 'time' && e.field === 'minutes' && plan.steps.some(s => s.id === e.id)) {
      plan = { ...plan, steps: plan.steps.map(s => s.id === e.id ? { ...s, minutes: e.value } : s) }
    } else if (plan.kind === 'time' && e.field === 'deadline') {
      plan = { ...plan, deadline: e.value }
    } else if (plan.kind === 'load' && e.field === 'limit') {
      plan = { ...plan, limit: e.value }
    } else if (plan.kind === 'load' && e.field === 'outside' &&
      plan.items.some(i => i.id === e.id && !i.fixed)) {
      plan = { ...plan, items: plan.items.map(i => i.id === e.id ? { ...i, outside: e.value } : i) }
    } else return
  }
  return plan
}

export interface View {
  plan?: Plan
  complete?: boolean
  scale?: number
  version: number
  ready: boolean
  held: boolean
  changed: boolean
  blocked: boolean
  stopped: boolean
}

export class BoardSession {
  private base?: Plan
  private seq = -1
  private queued?: Frame
  private edits: Edit[] = []
  private preview?: Edit
  private listeners = new Set<() => void>()
  private view: View = { version: 0, ready: false, held: false, changed: false, blocked: false, stopped: false }
  private destroyed = false
  private readonly scope: Scope

  constructor(scope: Scope, private readonly invalidate: (old: Ticket) => void) {
    this.scope = { ...scope }
  }

  subscribe = (fn: () => void) => {
    this.listeners.add(fn)
    return () => { this.listeners.delete(fn) }
  }

  read = () => this.view

  private update(patch: Partial<View>, advance = true) {
    const old = this.view
    this.view = { ...old, ...patch, changed: this.edits.length > 0, version: old.version + Number(advance) }
    if (advance && old.ready && !old.held) this.invalidate({ scope: { ...this.scope }, version: old.version })
    this.listeners.forEach(fn => fn())
  }

  receive(frame: Frame) {
    if (this.destroyed || this.view.stopped || !Number.isSafeInteger(frame.seq) ||
      frame.seq <= (this.queued?.seq ?? this.seq)) return
    if (this.view.held) {
      this.queued = structuredClone(frame)
      return
    }
    this.seq = frame.seq
    if (!frame.complete && this.base) return
    const next = structuredClone(frame.plan)
    const composed = overlay(next, this.edits)
    const result = composed && solve(composed)
    if (this.base && (this.base.kind !== next.kind ||
      (this.base.kind === 'load' && next.kind === 'load' && this.base.unit !== next.unit) ||
      !result || (result.kind !== 'load' && result.kind !== 'time'))) {
      this.update({ blocked: true, ready: false })
      return
    }
    if (frame.complete && (result?.kind === 'time' || result?.kind === 'load')) this.base = next
    const scale = result?.kind === 'time' && frame.complete
      ? Math.ceil(Math.max(result.end - result.start, result.due - result.start, 12) * 1.2)
      : undefined
    this.update({ plan: composed, complete: frame.complete, ready: !!this.base, blocked: false,
      scale: this.view.scale ?? scale })
  }

  begin() {
    if (this.view.ready && !this.view.held) this.update({ held: true })
  }

  move(edit: Edit) {
    if (!this.view.held || !this.base) return
    const plan = overlay(this.base, [...this.edits, edit])
    if (!plan || solve(plan).kind === 'invalid') return
    this.preview = edit
    this.update({ plan }, false)
  }

  end(cancel = false) {
    if (!this.view.held || !this.base) return
    if (!cancel && this.preview) this.edits.push(this.preview)
    this.preview = undefined
    const frame = this.queued
    this.queued = undefined
    this.update({ held: false, plan: overlay(this.base, this.edits) }, false)
    if (frame) this.receive(frame)
  }

  edit(edit: Edit) {
    if (this.view.held) return
    this.begin()
    this.move(edit)
    this.end()
  }

  undo() {
    if (!this.base || !this.view.ready || this.view.held || !this.edits.length) return
    this.edits.pop()
    this.update({ plan: overlay(this.base, this.edits) })
  }

  stop() {
    this.queued = undefined
    this.end(true)
    this.update({ stopped: true })
  }

  erase() {
    this.destroyed = true
    this.base = this.queued = this.preview = undefined
    this.edits = []
    this.update({ plan: undefined, held: false, ready: false, stopped: true })
  }

  capture(scope: Scope): Snapshot | undefined {
    const { plan, ready, held, version } = this.view
    if (!matches(this.scope, scope) || !plan || !ready || held) return
    return structuredClone({ scope: this.scope, version, plan })
  }

  canPublish(ticket: Ticket) {
    const { ready, held, version, stopped } = this.view
    return ready && !held && !stopped && ticket.version === version && matches(ticket.scope, this.scope)
  }
}
