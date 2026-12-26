import { useEffect, useRef, useState } from 'react';

import { useExitPresence } from '../../design-system/useExitPresence';
import type { MemoryOpenRequest } from '../../memory-space/ChatMarks';
import type { MemoryLink, MemorySpaceControl } from '../../memory-space/MemorySpace';

// Memory sessions opened in this run of the app. Kept outside the workstation, which is mounted afresh after a re-login.
const memorySeenThisRun = new Set<string>();

/** The way into the memory page and back out to where the person was. */
export function useMemoryDoor({ sessionId, relocating, reducedMotion, onOpen, writingLine }: {
  sessionId: string;
  relocating: boolean;
  reducedMotion: boolean;
  onOpen: () => void;
  /** The line being written, if anything is in it. */
  writingLine: () => HTMLElement | null;
}) {
  const [isOpen, setIsOpen] = useState(false);
  const controlRef = useRef<MemorySpaceControl | null>(null);
  const [link, setLink] = useState<MemoryLink | null>(null);
  // Where focus goes back once the transcript and header are live again: the chat mark that opened the memory
  // space, or '' for the header key. null while nothing is waiting.
  const originRef = useRef<string | null>(null);
  // Whether the person came straight from the line they were writing: closing puts the cursor back in it, where it was.
  const leftRef = useRef<EventTarget | null>(null);
  const fromLineRef = useRef(false);
  useEffect(() => {
    const onLeave = (event: FocusEvent) => { leftRef.current = event.target; };
    document.addEventListener('focusout', onLeave);
    return () => document.removeEventListener('focusout', onLeave);
  }, []);
  // Each opening is its own visit; a session seen before in this run gets the short return entrance (v0.1.1 §3.2).
  const [visit, setVisit] = useState({ n: 0, revisit: false });
  const open = (origin: string, to: MemoryLink | null) => {
    originRef.current = origin;
    const line = writingLine();
    fromLineRef.current = line !== null && (leftRef.current === line || document.activeElement === line);
    setLink(to);
    const revisit = memorySeenThisRun.has(sessionId);
    memorySeenThisRun.add(sessionId);
    setVisit((last) => ({ n: last.n + 1, revisit }));
    // One page at a time: the system page gives way to the memory page.
    onOpen();
    setIsOpen(true);
  };
  const openFromMark = (request: MemoryOpenRequest) => {
    if (relocating) return;
    open(request.origin, { select: request.select, mark: request.mark, hintAt: request.hintAt });
  };
  useEffect(() => {
    if (isOpen || originRef.current === null) return;
    const origin = originRef.current;
    originRef.current = null;
    const mark = origin ? document.querySelector<HTMLElement>(`[data-memory-mark="${CSS.escape(origin)}"]`) : null;
    const line = fromLineRef.current ? writingLine() : null;
    (mark ?? line ?? document.querySelector<HTMLElement>('.ws2 button[aria-label="MEMORY"]'))?.focus({ preventScroll: true });
  }, [isOpen, writingLine]);
  // Closing hands the page back at once; the sheet plays its exit on top, inert, and unmounts when it ends.
  const close = () => setIsOpen(false);
  const presence = useExitPresence(isOpen ? visit : null, reducedMotion, { keepOnReduced: true });
  return { isOpen, link, open, openFromMark, close, controlRef, presence };
}

export type MemoryDoor = ReturnType<typeof useMemoryDoor>;
