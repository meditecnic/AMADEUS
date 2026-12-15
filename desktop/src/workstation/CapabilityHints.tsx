import { useEffect, useId, useRef, useState, type ReactNode } from 'react';
import { createPortal } from 'react-dom';
import { PresenceModal } from '../design-system/PresenceModal';
import { AbilityGlyph, type AbilityGlyphKind } from './composer/glyphs';
import { ConfirmDialog } from './ConfirmDialog';
import { ApiError } from './dataApi';
import { useSystemMenuRefreshKey } from './SystemMenu';
import { Tip } from './Tip';
import { CAPABILITY_NAMES, refreshCapabilities, useCapabilities, type Capabilities, type CapabilityHint, type CapabilityName } from './capabilities';
import './capabilities.css';

/*
 * What the model in use can do, said in two places: a row of marks on the composer's bar (each lit, ghosted or
 * dashed; the tip reads them out, a click opens 02 连接) and a group on 02 连接 with a line per ability. An ability
 * that has not passed its gate is greyed and marked 未验证; on a compatible endpoint or aggregator the group offers a
 * switch to turn it on anyway, and says what that risks before it does.
 */

const GLYPH: Record<CapabilityName, AbilityGlyphKind> = {
  vision: 'vision', ocr: 'file', web_search: 'web', web_fetch: 'link', voice_input: 'mic', sheets: 'sheet',
};

const said = (hint: CapabilityHint) => `${hint.label}：${hint.text}`;

export function CapabilityMarks({ capabilities, onOpen }: { capabilities: Capabilities; onOpen: () => void }) {
  if (!capabilities.manifest) return null;
  const hints = CAPABILITY_NAMES.map(capabilities.hint);
  return (
    <Tip
      side="top"
      label={(
        <ul className="ws2-caps-tip">
          {hints.map((hint) => <li key={hint.name} className={`is-${hint.tone}`}><b>{hint.label}</b>{hint.text}</li>)}
        </ul>
      )}
    >
      <button
        type="button"
        className="ws2-bar-key ws2-caps"
        aria-label="能力"
        aria-description={hints.map(said).join('；')}
        data-bar-item=""
        onClick={onOpen}
      >
        {hints.map((hint) => (
          <AbilityGlyph key={hint.name} kind={GLYPH[hint.name]} on={hint.usable} className={`is-${hint.tone}`} />
        ))}
      </button>
    </Tip>
  );
}

const RISK = '这项能力没有在这个服务上验证过。兼容端点和聚合平台可能把图片、文件或搜索词转给别家处理，可能悄悄丢掉内容、答非所问，也可能按次另外计费。打开后由你自己承担这些风险，随时可以再关上。';

const OPT_IN_ERRORS: Record<string, string> = {
  unreachable: '连不上本地服务。',
  provider_not_found: '这个服务已经不在了。',
  opt_in_not_required: '这项能力现在不用手动打开了。',
};

function OnSheet({ anchor, children }: { anchor: React.RefObject<HTMLElement | null>; children: ReactNode }) {
  const root = anchor.current?.closest<HTMLElement>('.ws2');
  return root ? createPortal(children, root) : <>{children}</>;
}

/** 02 连接: what the model in use can do, and the switches a compatible endpoint offers. */
export function CapabilityGroup({ providerId, modelId, providerName, modelName, locked = false }: {
  providerId: string;
  modelId: string;
  providerName: string;
  modelName: string;
  locked?: boolean;
}) {
  const anchor = useRef<HTMLElement>(null);
  const capabilities = useCapabilities(providerId, modelId);
  const refreshKey = useSystemMenuRefreshKey('connections');
  const [asking, setAsking] = useState<CapabilityHint | null>(null);
  const [busy, setBusy] = useState<CapabilityName | null>(null);
  const [error, setError] = useState<string | null>(null);
  const riskId = useId();

  useEffect(() => { if (refreshKey) refreshCapabilities(); }, [refreshKey]);
  useEffect(() => { setAsking(null); setError(null); }, [providerId, modelId]);

  const turn = async (hint: CapabilityHint, enabled: boolean) => {
    if (busy) return;
    setBusy(hint.name);
    setError(null);
    try {
      await capabilities.setOptIn(hint.name, enabled);
      setAsking(null);
    } catch (failure) {
      const code = failure instanceof ApiError ? failure.code : null;
      setError((code && OPT_IN_ERRORS[code]) ?? (enabled ? `没能打开${hint.label}。` : `没能关上${hint.label}。`));
    } finally {
      setBusy(null);
    }
  };

  const hints = CAPABILITY_NAMES.map(capabilities.hint);
  const switchable = hints.some((hint) => hint.optIn.required);
  return (
    <section className="ws2-m-sec ws2-caps-group" aria-labelledby="ws2-cx-caps" ref={anchor}>
      <div className="ws2-m-group" id="ws2-cx-caps">
        当前模型能做什么
        <span className="aside">{providerName} · {modelName}</span>
      </div>
      {capabilities.manifest ? (
        <ul className="ws2-caps-list" aria-label="能力">
          {hints.map((hint) => (
            <li key={hint.name} className={`is-${hint.tone}`}>
              <AbilityGlyph kind={GLYPH[hint.name]} on={hint.usable} className={`is-${hint.tone}`} />
              <b>{hint.label}</b>
              <small>{hint.text}</small>
              {hint.optIn.required ? (
                <button
                  type="button"
                  className={`ws2-led${hint.optIn.enabled ? ' on' : ''}`}
                  aria-pressed={hint.optIn.enabled}
                  aria-label={`自行打开${hint.label}`}
                  aria-describedby={riskId}
                  disabled={locked || busy !== null}
                  onClick={() => {
                    setError(null);
                    if (hint.optIn.enabled) void turn(hint, false);
                    else setAsking(hint);
                  }}
                ><i />开启</button>
              ) : null}
            </li>
          ))}
        </ul>
      ) : (
        <p className="ws2-m-note">{capabilities.failed ? '读不到这个模型的能力。' : '正在读取…'}</p>
      )}
      {error && !asking ? <p className="ws2-m-note is-bad" role="alert">{error}</p> : null}
      <p className="ws2-m-note" id={riskId}>
        {switchable
          ? `灰着的能力还没验证过。${providerName} 是兼容端点或聚合平台，可以自行打开，打开前会说明风险。`
          : '灰着的能力还没验证过，验证通过后才会点亮。'}
      </p>
      <PresenceModal value={asking}>
        {(current, { leaving, done }) => (
          <OnSheet anchor={anchor}>
            <ConfirmDialog
              title={`在「${providerName}」上打开${current.label}？`}
              confirmLabel="仍然打开"
              leaving={leaving}
              onExited={done}
              busy={busy !== null}
              error={error}
              onConfirm={() => { void turn(current, true); }}
              onCancel={() => { if (!busy) { setAsking(null); setError(null); } }}
            >
              <p>{modelName} · {current.label}</p>
              <p>{RISK}</p>
              <p className="ws2-dialog-hint">只对这个服务地址上的这个模型生效；换了地址会再问一次。</p>
            </ConfirmDialog>
          </OnSheet>
        )}
      </PresenceModal>
    </section>
  );
}
