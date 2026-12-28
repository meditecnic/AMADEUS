import type { ReactNode } from 'react';

/** What an empty SG conversation says, chalked on the sheet: the words and a stroke or two under them. `asking`: she can
 *  be spoken to, and the words are an invitation. */
export function ChalkNote({ head, kind, asking, children }: {
  head: string;
  kind: string;
  asking: boolean;
  children?: ReactNode;
}) {
  return (
    <div className={`ws2-chalk ${kind}`} data-asking={asking || undefined}>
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
        {asking && <path pathLength={1} d="M54 20C116 15 206 13 278 17" />}
      </svg>
      {children}
    </div>
  );
}
