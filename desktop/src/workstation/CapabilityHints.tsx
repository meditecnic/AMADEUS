import { useEffect } from 'react';
import { AbilityGlyph, type AbilityGlyphKind } from './composer/glyphs';
import { useSystemMenuRefreshKey } from './SystemMenu';
import { Tip } from './Tip';
import { CAPABILITY_NAMES, revalidateCapabilities, useCapabilities, type CapabilityHint, type CapabilityName } from './capabilities';
import './capabilities.css';

const GLYPH: Record<CapabilityName, AbilityGlyphKind> = {
  vision: 'vision', ocr: 'file', web_search: 'web', web_fetch: 'link', voice_input: 'mic', sheets: 'sheet',
};

function destinationLabel(hint: CapabilityHint): string {
  if (!hint.sendsTo.length || hint.tone === 'off') return '';
  const [first, ...rest] = hint.sendsTo;
  return rest.length ? `${first} +${rest.length}` : first;
}

export function CapabilityGroup({ providerId, modelId, providerName, modelName }: {
  providerId: string;
  modelId: string;
  providerName: string;
  modelName: string;
}) {
  const capabilities = useCapabilities(providerId, modelId, providerName);
  const refreshKey = useSystemMenuRefreshKey('connections');
  useEffect(() => { if (refreshKey) revalidateCapabilities(); }, [refreshKey]);
  const hints = CAPABILITY_NAMES.map(capabilities.hint);
  return (
    <section className="ws2-m-sec ws2-caps-group" aria-label={`当前模型能做什么：${providerName} · ${modelName}`}>
      <div className="ws2-m-group" aria-hidden="true">
        能力
        <span className="aside">{providerName} · {modelName}</span>
      </div>
      {capabilities.manifest ? (
        <ul className="ws2-caps-list" aria-label="能力">
          {hints.map((hint) => (
            <Tip key={hint.name} label={hint.text} side="top">
              <li className={`is-${hint.tone}`}>
                <AbilityGlyph kind={GLYPH[hint.name]} on={hint.usable} className={`is-${hint.tone}`} />
                <b>{hint.label}</b>
                <span className="ws2-vh">{hint.text}</span>
                <small aria-hidden="true">{destinationLabel(hint)}</small>
              </li>
            </Tip>
          ))}
        </ul>
      ) : capabilities.failed ? (
        <p className="ws2-m-note" role="status">
          读不到这个模型的能力。{' '}
          <button type="button" className="ws2-m-link" onClick={capabilities.refresh}>重试</button>
        </p>
      ) : (
        <p className="ws2-m-note">正在读取…</p>
      )}
    </section>
  );
}
