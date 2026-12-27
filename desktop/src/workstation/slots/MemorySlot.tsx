import { lazy, Suspense, type ComponentProps } from 'react';

import type { MemorySpace } from '../../memory-space/MemorySpace';
import type { MemoryDoor } from './useMemoryDoor';

const LazyMemorySpace = lazy(() => import('../../memory-space/MemorySpace').then((m) => ({ default: m.MemorySpace })));

type SpaceProps = Omit<ComponentProps<typeof MemorySpace>, 'onClose' | 'controlRef' | 'link' | 'revisit'>;

/** The memory page's place over the workstation. `onGoTo` leaves it for a line of a conversation of this worldline. */
export function MemorySlot({ door, ...space }: SpaceProps & {
  door: MemoryDoor;
  onGoTo: (conversationId: string, messageId: number | null) => void;
}) {
  const { shown, leaving, done } = door.presence;
  if (!shown) return null;
  return (
    // The sheet rises over the page as it steps back, and sinks away as the page comes forward (sheet.css).
    <div
      key={shown.n}
      className={`ws2-memory-layer${leaving ? ' leaving' : ''}`}
      data-surface="memory"
      data-reduced-fade={leaving ? 'out' : 'in'}
      inert={leaving || undefined}
      onAnimationEnd={(event) => { if (leaving && event.target === event.currentTarget) done(); }}
    >
      <Suspense fallback={null}>
        <LazyMemorySpace {...space} onClose={door.close} controlRef={door.controlRef} link={door.link} revisit={shown.revisit} />
      </Suspense>
    </div>
  );
}
