import { useState } from 'react';
import { changeTrialOptions, RECOMMENDED, useTrialOptions, type TrialChange } from './trialOptions';

/** Trial branch only, never for main: three switches, each on its own, that hold from the next line on. */
export function TrialGroup() {
  const options = useTrialOptions();
  const [failed, setFailed] = useState(false);
  if (!options.available) return null;
  const change = (next: TrialChange) => { void changeTrialOptions(next).then((ok) => setFailed(!ok)); };
  const grounded = options.persona === 'grounded';
  const rows: Array<[string, string, boolean, TrialChange]> = [
    ['新人格', '在 SG 用「自己」说话时。关掉就是原来的她', grounded, { persona: grounded ? 'usual' : 'grounded' }],
    ['接上旧事', '两个月内说过的事，不点名她也想得起。每句多等约 1 秒', options.old_talk, { old_talk: !options.old_talk }],
    ['说话节奏', '一句一句出来；被打断时在换气处停', options.pacing, { pacing: !options.pacing }],
  ];
  const asRecommended = Object.entries(RECOMMENDED).every(([key, value]) => options[key as keyof TrialChange] === value);
  return (
    <section className="ws2-sound-panel ws2-trial" aria-label="试用开关">
      {rows.map(([name, hint, on, next]) => (
        <div key={name} className="ws2-m-row">
          <div className="ws2-m-label"><b>{name}</b><small>{hint}</small></div>
          <button type="button" className={`ws2-led${on ? ' on' : ''}`} aria-pressed={on} aria-label={`启用${name}`} onClick={() => change(next)}><i />开启</button>
        </div>
      ))}
      <p className="ws2-m-note">
        下一句起生效。比人格时另开一段对话，免得她照着前面的口气说。
        {!asRecommended && <> <button type="button" className="ws2-m-link" onClick={() => change(RECOMMENDED)}>恢复推荐</button></>}
      </p>
      {failed && <p className="settings-save-error" role="alert">没有存下来，再试一次。</p>}
    </section>
  );
}
