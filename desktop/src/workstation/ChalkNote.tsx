import type { ReactNode } from 'react';

/** What an empty SG conversation says, chalked on the sheet: the words, a stroke or two under them, and, once she can be
 *  spoken to, an arrow to where to say it. */
export function ChalkNote({ head, kind, pointing, children }: {
  head: string;
  kind: string;
  pointing: boolean;
  children?: ReactNode;
}) {
  return (
    <div className={`ws2-chalk ${kind}`} data-pointing={pointing || undefined}>
      <svg className="ws2-chalk-grain" width="0" height="0" aria-hidden="true">
        <filter id="ws2-chalk" x="-8%" y="-25%" width="116%" height="150%">
          <feTurbulence type="fractalNoise" baseFrequency=".055" numOctaves="2" seed="3" result="hand" />
          <feDisplacementMap in="SourceGraphic" in2="hand" scale="2.6" result="drawn" />
          <feTurbulence type="fractalNoise" baseFrequency=".75" numOctaves="2" seed="4" result="tooth" />
          <feDisplacementMap in="drawn" in2="tooth" scale="1.7" result="rough" />
          <feTurbulence type="fractalNoise" baseFrequency=".62 .5" numOctaves="3" seed="11" />
          <feColorMatrix values="0 0 0 0 0  0 0 0 0 0  0 0 0 0 0  0 0 0 -3.9 2.95" result="holes" />
          <feComposite in="rough" in2="holes" operator="in" result="chalk" />
          <feGaussianBlur in="rough" stdDeviation="2.2" />
          <feComposite in2="holes" operator="in" />
          <feComponentTransfer result="dust"><feFuncA type="linear" slope=".22" /></feComponentTransfer>
          <feMerge><feMergeNode in="dust" /><feMergeNode in="chalk" /></feMerge>
        </filter>
      </svg>
      <h2 className="ws2-chalk-head">{head}</h2>
      <svg className="ws2-chalk-rule" viewBox="0 0 330 24" aria-hidden="true">
        <path pathLength={1} d="M3 11C72 3 216 0 327 8" />
        {pointing && <path pathLength={1} d="M54 20C116 15 206 13 278 17" />}
      </svg>
      {children}
      {pointing && (
        <svg className="ws2-chalk-arrow" viewBox="-90 -8 180 226" aria-hidden="true">
          <path pathLength={1} d="M-4 0C50 4 84 34 72 70C60 108 -8 126 -34 100C-54 78 -30 48 -4 58C32 75 0 146 0 208" />
          <path pathLength={1} d="M-20 184C-13 191 -5 200 0 209C5 200 12 191 19 185" />
        </svg>
      )}
    </div>
  );
}
