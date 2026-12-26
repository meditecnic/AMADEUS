import { useEffect, useState, useSyncExternalStore } from 'react'
import { createRoot } from 'react-dom/client'
import { CornerDownLeft, X } from 'lucide-react'
import { Board } from './Board'
import { BoardSession, type Scope, type Snapshot } from './session'
import { type Plan } from './solve'
import { summary, words } from './copy'
import { examples } from './samples'

const params = new URLSearchParams(location.search)
const example = examples[params.get('case') ?? ''] ?? examples.train
const scope: Scope = {
  line: params.get('line') === 'beta' ? 'beta' : 'steins_gate', identity: 'self',
  conversation: 'replay', generation: 1, turn: 'first',
}

function Replay({ plan }: { plan: Plan }) {
  const [session] = useState(() => new BoardSession(scope, () => {}))
  const view = useSyncExternalStore(session.subscribe, session.read)
  const [reply, setReply] = useState<Snapshot>()
  const [dismissed, dismiss] = useState(false)
  useEffect(() => {
    const partial = plan.kind === 'time' ? { ...plan, steps: plan.steps.slice(0, 1) } :
      { ...plan, items: plan.items.slice(0, 1) }
    session.receive({ seq: 0, complete: false, plan: partial })
    const complete = setTimeout(() => session.receive({ seq: 1, plan, complete: true }), 850)
    const late = setTimeout(() => session.receive({ seq: 2, plan: plan.kind === 'time'
      ? { ...plan, steps: [...plan.steps].reverse() } : plan, complete: true }), 4200)
    return () => { clearTimeout(complete); clearTimeout(late) }
  }, [plan, session])
  return <div className="ws2-lines">
    <div className="ws2-line ws2-line-user"><p className="ws2-user-text">{example.request}</p></div>
    <div className="ws2-line ws2-line-kurisu">
      <header><div className="ws2-who"><span className="ws2-who-name">AMADEUS</span></div></header>
      <div className="bilingual-message"><p className="chinese-main">{example.line}</p></div>
      <Board session={session} />
    </div>
    {reply && <>
      <div className="ws2-line ws2-line-user"><p className="ws2-user-text">{words.question}</p></div>
      <div className="ws2-line ws2-line-kurisu"><p>{summary(reply.plan)}</p></div>
    </>}
    {view.ready && !dismissed && <div className="hb hb-ref">
      <button type="button" aria-label={words.ref} disabled={view.held}
        onClick={() => setReply(session.capture(scope))}>{words.question} <CornerDownLeft size={14} /></button>
      <button type="button" aria-label={words.cancel} onClick={() => dismiss(true)}><X size={14} /></button>
    </div>}
  </div>
}

// Mount only in the empty dev-mock transcript. Production entry points do not import this replay.
if (import.meta.env.DEV && params.get('scenario') === 'empty') {
  localStorage.setItem('amadeus_pc_worldline', scope.line)
  void import('../main')
  const observer = new MutationObserver(() => {
    const note = document.querySelector<HTMLElement>('.ws2-transcript .ws2-empty')
    if (!note) return
    observer.disconnect()
    note.style.display = 'none'
    const mount = document.createElement('div')
    note.after(mount)
    createRoot(mount).render(<Replay plan={example.plan} />)
  })
  observer.observe(document.body, { childList: true, subtree: true })
}
