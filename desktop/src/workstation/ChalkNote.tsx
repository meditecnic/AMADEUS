import type { ReactNode } from 'react';
import { ChalkGrain } from './ChalkGrain';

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
      <ChalkGrain />
      <h2 className="ws2-chalk-head">{head}</h2>
      <svg className="ws2-chalk-rule" viewBox="0 0 330 24" aria-hidden="true">
        <path pathLength={1} d="M3 11C72 3 216 0 327 8" />
        {asking && <path pathLength={1} d="M54 20C116 15 206 13 278 17" />}
      </svg>
      {children}
    </div>
  );
}
