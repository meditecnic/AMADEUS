import { createContext, useContext, useId, useState } from 'react';
import type { SheetEstimate } from '../../protocol.generated';
import { pad2 } from '../sheets/SheetBody';
import type { Estimate, Move, TrailStep } from './estimate';
import { Ruler } from './Ruler';
import { step, WorkingSheet } from './WorkingSheet';

export interface AtTheTable {
  estimates: Estimate[];
  pinnedId: string | undefined;
  /** The window is wide enough to spread a sheet out beside the log. */
  canPin: boolean;
  busy: boolean;
  canShow: boolean;
  pin: (estimate: Estimate, from?: HTMLElement | null) => void;
  move: (id: string, move: Move) => void;
  show: (estimate: Estimate) => void;
}

export const Table = createContext<AtTheTable | null>(null);

const steps = (estimate: Estimate, moves: number[]): TrailStep[] => estimate.trail.filter((row) => moves.includes(row.at));

/** What came of a sheet with one line of the talk: it was laid out here, or somebody wrote on it. */
export function WorkingSlip({ sheet }: { sheet: SheetEstimate }) {
  const table = useContext(Table);
  const estimate = table?.estimates.find((row) => row.id === sheet.estimate_id);
  if (!table || !estimate) return null;
  const done = steps(estimate, sheet.moves);
  return done.some((row) => row.act === 'frame') ? <LaidOut estimate={estimate} table={table} /> : <WroteOn estimate={estimate} done={done} table={table} />;
}

function LaidOut({ estimate, table }: { estimate: Estimate; table: AtTheTable }) {
  const headId = useId();
  // Too narrow for a window: it is worked at here.
  const [open, setOpen] = useState(!table.canPin);
  const no = pad2(estimate.no);
  const pinned = table.pinnedId === estimate.id;
  const whole = !pinned && (open || estimate.guess.you === null);
  return (
    <section className={`ws2-slip ws2-working-slip is-open${pinned ? ' is-pinned' : ''}`} aria-labelledby={headId} data-sheet-id={estimate.id}>
      <header className="ws2-slip-head">
        <span className="ws2-slip-no" aria-hidden="true"><b>SHEET</b> {no}</span>
        <h3 id={headId} className="ws2-slip-title" tabIndex={-1}><span className="ws2-vh">图纸 {no}：</span>{estimate.question}</h3>
      </header>
      {!pinned && (
        <div className="ws2-slip-body">
          {whole
            ? <WorkingSheet estimate={estimate} busy={table.busy} canShow={table.canShow} onMove={(move) => table.move(estimate.id, move)} onShow={() => table.show(estimate)} />
            : <div className="ws2-working"><Ruler estimate={estimate} result={estimate.result} moving={false} /></div>}
        </div>
      )}
      {estimate.guess.you !== null && (
        <footer className="ws2-slip-keys">
          {table.canPin ? (
            <button type="button" className="is-pin" aria-label={`铺开图纸 ${no}`} aria-pressed={pinned} data-sheet-pin={estimate.id}
              onClick={(event) => table.pin(estimate, event.currentTarget)}>铺开</button>
          ) : (
            <button type="button" aria-label={`${open ? '收起' : '展开'}图纸 ${no}`} aria-expanded={open} onClick={() => setOpen((on) => !on)}>{open ? '收起' : '展开'}</button>
          )}
        </footer>
      )}
    </section>
  );
}

function WroteOn({ estimate, done, table }: { estimate: Estimate; done: TrailStep[]; table: AtTheTable }) {
  if (!done.length) return null;
  const no = pad2(estimate.no);
  return (
    <button type="button" className={`ws2-wrote-on is-${done[0].by}`} aria-label={`图纸 ${no}：${done.map(step).join('；')}`} onClick={() => table.pin(estimate)} disabled={!table.canPin}>
      <span className="no" aria-hidden="true">{no}</span>
      <span className="did">{done.map((row) => <span key={row.at}>{step(row)}</span>)}</span>
    </button>
  );
}

/** Under a line of yours: what she saw of the sheets with it. */
export function ShowedWith({ showed }: { showed: Array<{ estimate_id: string; moves: number[] }> | undefined }) {
  const table = useContext(Table);
  if (!table || !showed?.length) return null;
  return (
    <>
      {showed.map((row) => {
        const estimate = table.estimates.find((one) => one.id === row.estimate_id);
        return estimate ? <WroteOn key={row.estimate_id} estimate={estimate} done={steps(estimate, row.moves)} table={table} /> : null;
      })}
    </>
  );
}

/** Over the line you are writing: your moves that will go along with it, until you say otherwise. */
export function GoingAlong({ estimates, onLeave }: { estimates: Estimate[]; onLeave: (estimate: Estimate) => void }) {
  const going = estimates.filter((row) => row.untold.length > 0 && !row.held);
  if (!going.length) return null;
  return (
    <ul className="ws2-going-along" aria-label="随这句带给她看">
      {going.map((row) => (
        <li key={row.id}>
          <span className="no">图纸 {pad2(row.no)}</span>
          <span className="what">{row.untold.length === 1 && steps(row, row.untold)[0] ? step(steps(row, row.untold)[0]) : `动了 ${row.untold.length} 处`}</span>
          <button type="button" aria-label={`这句不带图纸 ${pad2(row.no)}`} onClick={() => onLeave(row)}>
            <svg viewBox="0 0 14 14" aria-hidden="true"><path d="M3.5 3.5l7 7M10.5 3.5l-7 7" /></svg>
          </button>
        </li>
      ))}
    </ul>
  );
}
