import type { ConversationSummary } from '../components/HistorySidebar';
import { PresenceModal } from '../design-system/PresenceModal';
import { ConfirmDialog } from './ConfirmDialog';
import { BACKUP_RESIDUE_NOTE, KEPT_VOICES_NOTE } from './erasureCopy';
import { Stamp } from './Stamp';

export function UnplugDialog({ open, replying, onConfirm, onCancel }: {
  open: boolean;
  replying: boolean;
  onConfirm: () => void;
  onCancel: () => void;
}) {
  return (
    <PresenceModal open={open}>
      {({ leaving, done }) => (
        <ConfirmDialog
          title="断开连接？"
          confirmLabel="断开"
          leaving={leaving}
          onExited={done}
          onConfirm={onConfirm}
          onCancel={onCancel}
        >
          <p>回到登录页。对话都已存好，再次进入就能接着聊。</p>
          {replying
            ? <p className="ws2-dialog-hint">她还在回复，断开会停下这一轮。</p>
            : null}
        </ConfirmDialog>
      )}
    </PresenceModal>
  );
}

export function ShiftDialog({ to, onConfirm, onCancel }: {
  to: 'steins_gate' | 'beta' | null;
  onConfirm: (to: 'steins_gate' | 'beta') => void;
  onCancel: () => void;
}) {
  return (
    <PresenceModal value={to} resetKey={to ?? undefined}>
      {(target, { leaving, done }) => (
        <ConfirmDialog
          title="跃迁到另一条世界线？"
          confirmLabel="跃迁"
          leaving={leaving}
          onExited={done}
          onConfirm={() => onConfirm(target)}
          onCancel={onCancel}
        >
          <p>她会在原世界线继续回复。</p>
        </ConfirmDialog>
      )}
    </PresenceModal>
  );
}

export function DeleteConversationDialog({
  target,
  numberOf,
  hasKeptVoices,
  returnFocus,
  busy,
  error,
  forgetLongTerm,
  onForgetLongTerm,
  onConfirm,
  onCancel,
}: {
  target: ConversationSummary | null;
  numberOf: (id: string) => string | undefined;
  hasKeptVoices: (id: string) => boolean;
  returnFocus: (id: string) => ReadonlyArray<HTMLElement | null | undefined>;
  busy: boolean;
  error: string | null;
  forgetLongTerm: boolean;
  onForgetLongTerm: (on: boolean) => void;
  onConfirm: () => void;
  onCancel: () => void;
}) {
  return (
    <PresenceModal value={target} resetKey={target?.id}>
      {(shown, { leaving, done }) => (
        <ConfirmDialog
          title="删除这段对话？"
          confirmLabel="删除会话"
          danger
          stamp={<Stamp sub={numberOf(shown.id)}>不可撤回</Stamp>}
          leaving={leaving}
          onExited={done}
          returnFocus={() => returnFocus(shown.id)}
          busy={busy}
          error={error}
          onConfirm={onConfirm}
          onCancel={onCancel}
        >
          <p>「{shown.title}」的聊天记录以及这段对话对应的手记都将被永久删除。</p>
          <label className="ws2-dialog-check">
            <input
              type="checkbox"
              checked={forgetLongTerm}
              disabled={busy}
              onChange={(event) => onForgetLongTerm(event.target.checked)}
            />
            <span>
              同时忘掉只在这段对话里提过的事
              <small>你手动确认、修改或置顶的记忆，以及其他对话也提过的事会保留。</small>
            </span>
          </label>
          <p className="ws2-dialog-hint" data-testid={leaving ? undefined : 'delete-diary-note'}>
            无论是否勾选，这段对话对应的手记都会随会话一并删除，无法恢复。
          </p>
          {hasKeptVoices(shown.id) && <p className="ws2-dialog-hint">{KEPT_VOICES_NOTE}</p>}
          <p className="ws2-dialog-hint">{BACKUP_RESIDUE_NOTE}</p>
        </ConfirmDialog>
      )}
    </PresenceModal>
  );
}
