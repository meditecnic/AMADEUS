import { useRef, type KeyboardEvent, type PointerEvent, type ReactNode } from 'react'
import { type BoardSession, type Edit } from './session'
import { words } from './copy'

type Drag = {
  session: BoardSession
  label: string
  children: ReactNode
  className?: string
  adjust: (delta: number) => Edit
  slider?: { value: number; max: number; text: string; step: number; pixels: number; span?: number }
  included?: boolean
}

export function Gesture({ session, label, adjust, children, slider, included, className }: Drag) {
  const origin = useRef<{ id: number; x: number; pixels: number; edit: Drag['adjust']; moved: boolean } | null>(null)
  function down(e: PointerEvent<HTMLButtonElement>) {
    if (e.button !== 0 || !e.isPrimary || session.read().held) return
    e.currentTarget.setPointerCapture(e.pointerId)
    const width = e.currentTarget.querySelector('[data-scale]')?.getBoundingClientRect().width
    const pixels = width && slider?.span ? width / slider.span : slider?.pixels ?? 1
    origin.current = { id: e.pointerId, x: e.clientX, edit: adjust, pixels, moved: false }
    session.begin()
  }
  function move(e: PointerEvent<HTMLButtonElement>) {
    const drag = origin.current
    if (!drag || drag.id !== e.pointerId) return
    const dx = e.clientX - drag.x
    if (!drag.moved && Math.abs(dx) < 3) return
    drag.moved = true
    session.move(drag.edit(slider ? Math.round(dx / drag.pixels) * slider.step : dx))
  }
  function finish(cancel: boolean, id?: number) {
    const drag = origin.current
    if (!drag || (id !== undefined && drag.id !== id)) return
    origin.current = null
    if (!cancel && !slider && !drag.moved) session.move(drag.edit(Infinity))
    session.end(cancel)
  }
  function key(e: KeyboardEvent) {
    if (e.key === 'Escape') {
      finish(true)
      return
    }
    if (!slider) return
    const { step, value, max } = slider
    const d = step * (e.shiftKey ? 10 : 1)
    const delta: Record<string, number> = { ArrowLeft: -d, ArrowDown: -d, ArrowUp: d, ArrowRight: d,
      Home: -value, End: max - value, PageUp: step * 10, PageDown: -step * 10 }
    if (Object.hasOwnProperty.call(delta, e.key)) {
      e.preventDefault()
      e.stopPropagation()
      session.edit(adjust(delta[e.key]))
    }
  }
  return <button type="button" className={className} aria-label={label} title={slider ? words.drag : label}
    role={slider ? 'slider' : undefined} aria-pressed={included}
    aria-valuemin={slider && 0} aria-valuemax={slider?.max} aria-valuenow={slider?.value}
    aria-valuetext={slider?.text} onPointerDown={down} onPointerMove={move}
    onPointerUp={e => finish(false, e.pointerId)} onLostPointerCapture={e => finish(true, e.pointerId)}
    onPointerCancel={e => finish(true, e.pointerId)} onBlur={() => finish(true)} onKeyDown={key}
    onClick={e => { if (!slider && e.detail === 0) session.edit(adjust(Infinity)) }}>
    {children}
  </button>
}
