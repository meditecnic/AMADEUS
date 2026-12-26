import type { IdentityMode } from '../../components/SettingsModal';
import './speaker.css';

export interface SpeakerProps {
  mode: IdentityMode;
  /** The name chosen for speaking as oneself, or ''. */
  selfName: string;
  onChange: (mode: IdentityMode) => void;
}

/** Whose line this will be, over the empty page's composer in the type the line will be signed with. She knows two
 *  people, and remembers them apart; the first line settles which of them she is talking to. */
export function Speaker({ mode, selfName, onChange }: SpeakerProps) {
  const names: Array<[IdentityMode, string]> = [['okabe', 'OKABE'], ['self', selfName.trim() || '自己']];
  return (
    <div className="ws2-speaker" role="radiogroup" aria-label="以谁的身份说话">
      {names.map(([value, name]) => (
        <label key={value}>
          <input type="radio" name="ws2-speaker" checked={mode === value} onChange={() => onChange(value)} />
          <span>{name}</span>
        </label>
      ))}
    </div>
  );
}
