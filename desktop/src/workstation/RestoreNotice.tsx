import { useCallback, useEffect, useState } from 'react';
import { ackRestoreResult, dataStatus } from './dataApi';

const SEEN = 'amadeus_restore_failure_seen';

export interface RestoreFailure {
  detail: string;
  dismiss: () => void;
}

/** A restore that failed at startup (and was rolled back) is said once, until read. It is read only while `enabled`
 *  (after the login has unlocked the data status, and not while a relocation is waiting for a restart). */
export function useRestoreFailure(enabled: boolean): RestoreFailure | null {
  const [detail, setDetail] = useState<string | null>(null);
  useEffect(() => {
    if (!enabled) {
      setDetail(null);
      return undefined;
    }
    let live = true;
    dataStatus().then((status) => {
      if (!live || status.status !== 'restore_failed') return;
      const key = status.detail ?? '';
      try { if (localStorage.getItem(SEEN) === key) return; } catch { /* show it */ }
      setDetail(key);
    }, () => undefined);
    return () => { live = false; };
  }, [enabled]);
  const dismiss = useCallback(() => {
    if (detail === null) return;
    // The backend forgets the result; the local mark covers a backend that could not write just now.
    void ackRestoreResult().catch(() => undefined);
    try { localStorage.setItem(SEEN, detail); } catch { /* it shows again next time */ }
    setDetail(null);
  }, [detail]);
  return enabled && detail !== null ? { detail, dismiss } : null;
}

/** The notice itself, shown in the composer's notice slot. */
export function RestoreNotice({ onOpen, onDismiss }: { onOpen: () => void; onDismiss: () => void }) {
  return (
    <div className="ws2-link-state is-lost" role="status">
      <span>上次的恢复没有做完，数据还是恢复前的样子。</span>
      <span className="ws2-notice-ways">
        <button type="button" onClick={onOpen}>查看备份</button>
        <button type="button" className="quiet" onClick={onDismiss}>知道了</button>
      </span>
    </div>
  );
}
