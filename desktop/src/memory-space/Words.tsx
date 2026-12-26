import { roomOf, slot, written, type Slot } from './slots';

/** Visible words of this module. Until they are written, a blank keeps their room, so the page is laid out for them. */
export function Words({ of }: { of: Slot }) {
  if (written(of)) return <span>{slot(of)}</span>;
  return <span className="m-blank" title={slot(of)} style={{ width: `${roomOf(of)}em` }}><span className="m-sr">{slot(of)}</span></span>;
}
