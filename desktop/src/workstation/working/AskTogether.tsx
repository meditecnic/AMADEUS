import { useEffect, useRef, useState } from 'react';
import { useSheetWindow } from '../sheets/useSheetWindow';

/** An empty sheet: you write the question, and she takes it from there. */
export function AskTogether({ ready, onAsk, onClose }: { ready: boolean; onAsk: (question: string) => Promise<void>; onClose: () => void }) {
  const ref = useRef<HTMLElement>(null);
  const field = useRef<HTMLInputElement>(null);
  const win = useSheetWindow(ref);
  const [question, setQuestion] = useState('');
  const [asking, setAsking] = useState(false);
  const placed = win.rect !== null;
  useEffect(() => { if (placed) field.current?.focus({ preventScroll: true }); }, [placed]);
  return (
    <aside
      ref={ref} className="ws2-desk" aria-label="出一道题" data-desk=""
      style={win.rect ? { left: win.rect.x, top: win.rect.y, width: win.rect.w } : { visibility: 'hidden' }}
      onKeyDown={(event) => { if (event.key === 'Escape' && !event.nativeEvent.isComposing) { event.stopPropagation(); onClose(); } }}
    >
      <div className="ws2-working is-asking">
        <form onSubmit={(event) => {
          event.preventDefault();
          if (!question.trim() || asking) return;
          setAsking(true);
          void onAsk(question.trim()).finally(() => setAsking(false));
        }}>
          <input ref={field} aria-label="想估什么" placeholder="多少、多久、多远，随便什么" maxLength={60} value={question} onChange={(event) => setQuestion(event.target.value)} />
          <button type="submit" className="ws2-working-key" disabled={!ready || asking || !question.trim()}>让她拆</button>
        </form>
      </div>
    </aside>
  );
}
