import { useLayoutEffect, useState, type CSSProperties, type RefObject } from 'react';

let pen: CanvasRenderingContext2D | null = null;

/** Where each character of the field's writing stands, from the field's left edge, leaving out what is scrolled away. */
function centres(input: HTMLInputElement, masked: boolean): { i: number; x: number }[] {
  pen ??= document.createElement('canvas').getContext('2d');
  if (!pen) return [];
  const css = getComputedStyle(input);
  pen.font = `${css.fontStyle} ${css.fontWeight} ${css.fontSize} ${css.fontFamily}`;
  const spacing = parseFloat(css.letterSpacing) || 0;
  const left = parseFloat(css.paddingLeft);
  const right = input.offsetWidth - parseFloat(css.paddingRight);
  const chars = [...input.value].map((c) => (masked ? '•' : c));
  const out: { i: number; x: number }[] = [];
  let start = 0;
  chars.forEach((_, i) => {
    const end = pen!.measureText(chars.slice(0, i + 1).join('')).width;
    const x = left - input.scrollLeft + (start + end) / 2 + i * spacing;
    if (x >= left && x <= right) out.push({ i, x });
    start = end;
  });
  return out;
}

/**
 * The ruler under a field: one mark hanging under each character, the nib after the last. Refused, on Steins;Gate the
 * marks of what was written run down red from the first to the last, and go back the way they came (.sl-marks).
 */
export function Marks({ input, value, masked = false, refused }: {
  input: RefObject<HTMLInputElement | null>; value: string; masked?: boolean; refused: boolean;
}) {
  const [marks, setMarks] = useState<{ i: number; x: number }[]>([]);
  useLayoutEffect(() => {
    const el = input.current;
    if (!el) return undefined;
    let live = true;
    const read = () => { if (live && el.offsetWidth) setMarks(centres(el, masked)); };
    read();
    void document.fonts?.ready.then(read);
    el.addEventListener('scroll', read);
    const ro = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(read);
    ro?.observe(el);
    return () => { live = false; el.removeEventListener('scroll', read); ro?.disconnect(); };
  }, [input, value, masked]);
  const last = marks[marks.length - 1];
  return (
    <span className={`sl-marks${refused ? ' is-refused' : ''}`} aria-hidden="true" style={{ '--beat': `${Math.min(22, 240 / marks.length)}ms` } as CSSProperties}>
      {marks.map(({ i, x }, k) => <i key={i} style={{ left: x, '--k': k, '--back': marks.length - 1 - k } as CSSProperties} />)}
      <b className={`nib${last ? '' : ' is-first'}`} style={last && { left: last.x + 9 }} />
    </span>
  );
}
