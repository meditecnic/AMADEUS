import React, { useState } from 'react';

import { ConfirmDialog } from '../workstation/ConfirmDialog';
import { Stamp } from '../workstation/Stamp';
import { BACKUP_RESIDUE_NOTE } from '../workstation/erasureCopy';

interface ForgetConversationModalProps {
  title: string;
  /** The conversation's number in the list (No.07), for the stamp. */
  no?: string;
  hasKeptVoices?: boolean;
  busy: boolean;
  error?: string | null;
  leaving?: boolean;
  onExited?: () => void;
  onClose: () => void;
  onConfirm: (forgetLongTerm: boolean) => void;
}

export const ForgetConversationModal: React.FC<ForgetConversationModalProps> = ({
  title,
  no,
  hasKeptVoices,
  busy,
  error,
  leaving = false,
  onExited,
  onClose,
  onConfirm,
}) => {
  const [forgetLongTerm, setForgetLongTerm] = useState(false);

  return (
    <ConfirmDialog
      title="清空聊天记录？"
      confirmLabel="清空会话内容"
      danger
      stamp={<Stamp sub={no}>不可撤回</Stamp>}
      leaving={leaving}
      onExited={onExited}
      busy={busy}
      error={error}
      onCancel={onClose}
      onConfirm={() => onConfirm(forgetLongTerm)}
    >
      <p>「{title}」的聊天记录会清空{hasKeptVoices && '，存下的语音会保留'}。</p>
      <label className="ws2-dialog-check">
        <input
          type="checkbox"
          checked={forgetLongTerm}
          disabled={busy}
          onChange={(event) => setForgetLongTerm(event.target.checked)}
        />
        <span>
          {/* Same wording as the delete dialog's option in Workstation. */}
          同时忘掉只在这段对话里提过的事
          <small>手记也一起删。你确认、改过或置顶的记忆会保留。</small>
        </span>
      </label>
      <p className="ws2-dialog-hint">{BACKUP_RESIDUE_NOTE}</p>
    </ConfirmDialog>
  );
};

export default ForgetConversationModal;
