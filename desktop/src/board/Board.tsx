import { useSyncExternalStore } from 'react'
import { Check, Plus, Undo2 } from 'lucide-react'
import { Gesture } from './Gesture'
import { clock, quantity, summary, words } from './copy'
import { type BoardSession } from './session'
import { solve, type Trip, type Load } from './solve'
import './board.css'

const clamp = (n: number, max: number) => Math.min(max, Math.max(0, n))

function Timeline({ trip, session }: { trip: Trip; session: BoardSession }) {
  const r = solve(trip)
  if (r.kind !== 'time') return null
  const span = Math.max(15, r.end - r.start, r.due - r.start)
  const pct = (n: number) => (100 * n / span) + '%'
  const due = clamp(r.due - r.start, span)
  return <>
    <div className="hb-anchor">
      <span>{trip.start === undefined ? words.latest : words.start} <b>{clock(r.start)}</b></span>
      {trip.lead ? <span>{words.due} <b>{clock(r.due)}</b></span> : null}
      <Gesture session={session} label={trip.event}
        slider={{ value: r.deadline, max: 2879, text: clock(r.deadline), step: 1, pixels: 4 }}
        adjust={d => ({ field: 'deadline', value: clamp(r.deadline + d, 2879) })}>
        {trip.event} <b>{clock(r.deadline)}</b>
      </Gesture>
    </div>
    <div className="hb-time">
      {r.spans.map(s => <Gesture key={s.id} session={session} className="hb-row" label={s.name}
        slider={{ value: s.minutes, max: 1440, text: s.minutes + words.min, step: 1, pixels: 5 }}
        adjust={d => ({ field: 'minutes', id: s.id, value: clamp(s.minutes + d, 1440) })}>
        <span>{s.name}</span>
        <span className="hb-path" aria-hidden>
          <i style={{ left: pct(s.from), width: pct(s.minutes) }} />
          <em style={{ left: pct(due) }} />
        </span>
        <b>{s.minutes} <small>{words.min}</small></b>
      </Gesture>)}
      {r.slack !== 0 && <div className="hb-row hb-gap" aria-hidden><span />
        <span className="hb-path"><i style={{ left: pct(Math.min(due, r.end - r.start)),
          width: pct(Math.abs(due - (r.end - r.start))) }} /></span></div>}
    </div>
  </>
}

function Inventory({ load, session }: { load: Load; session: BoardSession }) {
  const r = solve(load)
  if (r.kind !== 'load') return null
  const { unit, limit, items } = load
  const format = (n: number) => quantity(n, unit)
  const extent = Math.max(1, limit, ...[items.reduce((sum, i) => sum + i.amount! * (i.count ?? 1), 0)])
  const width = (n: number) => (n / extent * 100) + '%'
  const step = unit === 'fen' ? 100 : unit === 'ml' ? 10 : 50
  const groups = [...new Set(r.shares)]
  return <>
    <div className="hb-anchor">
      <Gesture session={session} label={words.limit[unit]}
        slider={{ value: limit, max: 1e9, text: format(limit), step, pixels: 4 }}
        adjust={d => ({ field: 'limit', value: clamp(limit + d, 1e9) })}>
        {words.limit[unit]} <b>{format(limit)}</b>
      </Gesture>
    </div>
    <div className="hb-meter" aria-hidden>
      {items.filter(i => !i.outside).map(i =>
        <i key={i.id} style={{ width: width(i.amount! * (i.count ?? 1)) }} />)}
      <em style={{ left: width(limit) }} />
      {r.slack < 0 && <strong style={{ left: width(limit), width: width(-r.slack) }} />}
    </div>
    {items.map(i => {
      const content = <>
        <span>{i.name}{(i.count ?? 1) > 1 && <small> × {i.count}</small>}</span>
        <b>{format(i.amount! * (i.count ?? 1))}</b>
        {i.fixed ? <small>{words.fixed}</small> : i.outside ? <Plus size={15} /> : <Check size={15} />}
      </>
      return i.fixed ? <div key={i.id} className="hb-item">{content}</div> :
        <Gesture key={i.id} session={session} className="hb-item" included={!i.outside}
          label={(i.outside ? words.inside : words.outside) + i.name + ' ' + format(i.amount! * (i.count ?? 1))}
          adjust={dx => ({ field: 'outside', id: i.id, value: Math.abs(dx) >= 24 ? !i.outside : !!i.outside })}>
          {content}
        </Gesture>
    })}
    {r.shares.length > 1 && <div className="hb-shares">{groups.map(n =>
      <span key={n}>{words.people(r.shares.filter(x => x === n).length)} × {format(n)}</span>)}</div>}
  </>
}

export function Board({ session }: { session: BoardSession }) {
  const view = useSyncExternalStore(session.subscribe, session.read)
  const { plan, ready, held, changed, blocked } = view
  if (!plan) return null
  if (!ready) {
    const r = solve(plan)
    const error = r.kind === 'missing' || r.kind === 'invalid' || r.kind === 'conflict'
    return <div className="hb" role="status">
      {blocked ? words.blocked : error && !view.stopped && r.kind !== 'conflict' ? summary(plan) :
        plan.kind === 'time' ? [plan.start !== undefined && clock(plan.start), plan.event,
          clock(plan.deadline)].filter(Boolean).join('　') : words.limit[plan.unit] + ' ' + quantity(plan.limit, plan.unit)}
    </div>
  }
  return <div className="hb" data-held={held || undefined}>
    {plan.kind === 'time' ? <Timeline trip={plan} session={session} /> : <Inventory load={plan} session={session} />}
    <div className="hb-outcome">
      <span role="status" aria-live={held ? 'off' : 'polite'}>{summary(plan)}</span>
      {changed && <button type="button" aria-label={words.undo} title={words.undo}
        onClick={() => session.undo()}><Undo2 size={16} /></button>}
    </div>
  </div>
}
