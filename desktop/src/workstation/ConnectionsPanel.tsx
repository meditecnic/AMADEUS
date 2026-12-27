import { useEffect, useRef, useState } from 'react';
import { SalieriSelect } from '../components/SalieriSelect';
import { PresenceModal } from '../design-system/PresenceModal';
import { CapabilityGroup } from './CapabilityHints';
import { ConfirmDialog } from './ConfirmDialog';
import { CATALOG, catalogEntry, entryFor, type CatalogEntry, type CatalogGroup } from './providerCatalog';
import { SearchPoolGroup, type SearchPoolPreview } from './SearchPool';
import { useSystemMenuSectionActive } from './SystemMenu';
import { useSearchSettingsContext, type SearchGroupBinding } from './useSearchSettings';
import { AddProviderSection, CatalogList } from './connections/AddProviderSection';
import { ChatGPTSheet } from './connections/ChatGPTSheet';
import { ConnectedSection } from './connections/ConnectedSection';
import {
  ConnectionSheet,
  isProviderConnected,
  normalizeCustomBaseUrl,
  OnSheet,
  type ConnectionActions,
  type ConnectionConfirmRequest,
  type ModelChoice,
} from './connections/ConnectionSheet';
import { ConnectWizardSheet } from './connections/ConnectWizardSheet';
import { SearchFallbackSection } from './connections/SearchFallbackSection';
import { VoiceSection } from './connections/VoiceSection';

export { normalizeCustomBaseUrl };

const LEAVING: Record<ConnectionConfirmRequest['kind'], { title: (name: string) => string; act: string; what: string }> = {
  remove: { title: (name) => `移除「${name}」？`, act: '移除', what: '它会从列表和模型菜单里消失；用过它的对话还在，换个服务就能接着聊。' },
  clear: { title: (name) => `清除 ${name} 的密钥？`, act: '清除密钥', what: '密钥从这台电脑上删掉。之后要用它，需要重新粘贴密钥。' },
  sign_out: { title: (name) => `退出 ${name}？`, act: '退出登录', what: '登录信息从这台电脑上删掉，正在用它说的、翻的会停下。之后要用它，需要重新登录。' },
};

export type ConnectionsPanelProps = ConnectionActions & {
  search?: SearchGroupBinding;
  pool?: SearchPoolPreview;
};

export function ConnectionsPanel(props: ConnectionsPanelProps) {
  const { providers, activeProviderId } = props;
  const searchCtx = useSearchSettingsContext();
  const effectivePool = props.pool ?? searchCtx?.poolBinding;
  const effectiveSearch = props.search ?? searchCtx?.searchBinding;
  const anchor = useRef<HTMLDivElement>(null);
  const [catalogOpen, setCatalogOpen] = useState<CatalogGroup | 'all' | null>(null);
  const [connecting, setConnecting] = useState<CatalogEntry | null>(null);
  const [confirmTarget, setConfirmTarget] = useState<ConnectionConfirmRequest | null>(null);
  const [confirmBusy, setConfirmBusy] = useState(false);
  const [usedBy, setUsedBy] = useState(0);
  const [moveTo, setMoveTo] = useState<ModelChoice>();
  const sectionActive = useSystemMenuSectionActive('connections');

  const { countConversations } = props;
  const leavingId = confirmTarget?.row.id;
  useEffect(() => {
    if (!leavingId) return undefined;
    let current = true;
    setUsedBy(0);
    setMoveTo(undefined);
    countConversations?.(leavingId).then((count) => { if (current) setUsedBy(count); }).catch(() => undefined);
    return () => { current = false; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [leavingId]);

  if (!sectionActive && (catalogOpen !== null || connecting !== null || (confirmTarget !== null && !confirmBusy))) {
    if (catalogOpen !== null) setCatalogOpen(null);
    if (connecting !== null) setConnecting(null);
    if (confirmTarget !== null && !confirmBusy) setConfirmTarget(null);
  }

  const rows = providers
    .filter((row) => isProviderConnected(row, activeProviderId))
    .sort((a, b) => Number(b.id === activeProviderId) - Number(a.id === activeProviderId));
  const choices = rows
    .filter((row) => row.default_model && row.selector_admission !== 'pending'
      && (!row.credential_required || row.configured))
    .map((row): ModelChoice => ({
      providerId: row.id,
      modelId: row.default_model,
      label: `${row.display_name} · ${row.catalog?.find((entry) => entry.id === row.default_model)?.display_name ?? row.default_model}`,
    }));
  const activeRow = providers.find((row) => row.id === activeProviderId);
  const taken = new Set(rows.map((row) => entryFor(row)?.id).filter(Boolean));
  const addable = CATALOG.filter((entry) => entry.popular && !taken.has(entry.id));

  return (
    <div className="ws2-cx" ref={anchor}>
      <ConnectedSection rows={rows} actions={props} onRequestConfirm={setConfirmTarget} onSignIn={() => setConnecting(catalogEntry('chatgpt')!)} />
      {activeRow && props.activeModelId ? (
        <CapabilityGroup
          providerId={activeRow.id}
          modelId={props.activeModelId}
          providerName={activeRow.display_name}
          modelName={activeRow.catalog?.find((entry) => entry.id === props.activeModelId)?.display_name ?? props.activeModelId}
        />
      ) : null}
      <AddProviderSection
        addable={addable}
        relocating={props.relocating}
        onConnect={setConnecting}
        onOpenCatalog={setCatalogOpen}
      />
      {effectivePool ? (
        <SearchPoolGroup {...effectivePool} relocating={props.relocating} />
      ) : effectiveSearch ? (
        <SearchFallbackSection {...effectiveSearch} relocating={props.relocating} onRelocating={props.onRelocating} />
      ) : null}
      <VoiceSection relocating={props.relocating} />

      {sectionActive ? (
        <>
          <PresenceModal value={catalogOpen} resetKey={catalogOpen ?? undefined}>
            {(group, { leaving, done }) => (
              <ConnectionSheet
                anchor={anchor}
                title="全部服务商"
                sub="选一家接入。按月订阅的套餐在「套餐」里。"
                onClose={() => setCatalogOpen(null)}
                leaving={leaving}
                onExited={done}
                wide
              >
                <CatalogList
                  taken={taken}
                  initial={group}
                  onPick={(entry) => { setCatalogOpen(null); setConnecting(entry); }}
                />
              </ConnectionSheet>
            )}
          </PresenceModal>
          <PresenceModal value={connecting} resetKey={connecting?.id}>
            {(entry, { leaving, done }) => {
              const sheet = {
                ...props, anchor, entry, leaving, onExited: done, onClose: () => setConnecting(null),
                existing: entry.builtin ? providers.find((row) => row.id === entry.builtin) : undefined,
              };
              return entry.id === 'chatgpt' ? <ChatGPTSheet {...sheet} /> : <ConnectWizardSheet {...sheet} onSwitch={setConnecting} />;
            }}
          </PresenceModal>
          <PresenceModal
            value={confirmTarget}
            resetKey={confirmTarget ? `${confirmTarget.kind}:${confirmTarget.row.id}` : undefined}
          >
            {(target, { leaving, done }) => (
              <OnSheet anchor={anchor}>
                <ConfirmDialog
                  title={LEAVING[target.kind].title(target.row.display_name)}
                  confirmLabel={LEAVING[target.kind].act}
                  danger
                  leaving={leaving}
                  onExited={done}
                  busy={confirmBusy}
                  returnFocus={() => [anchor.current?.querySelector<HTMLElement>('.ws2-cx-row .main, .ws2-cx-entry')]}
                  onConfirm={() => {
                    if (confirmBusy) return;
                    setConfirmBusy(true);
                    void target.run(moveTo).finally(() => {
                      setConfirmBusy(false);
                      setConfirmTarget(null);
                    });
                  }}
                  onCancel={() => { if (!confirmBusy) setConfirmTarget(null); }}
                >
                  <p>{LEAVING[target.kind].what}</p>
                  {usedBy > 0 && choices.some((choice) => choice.providerId !== target.row.id) ? (
                    <div className="ws2-cx-move">
                      <p>有 {usedBy} 段对话在用它，以后改用：</p>
                      <SalieriSelect
                        aria-label="这些对话以后改用"
                        className="ws2-cx-select"
                        triggerClassName="ws2-cx-select-trigger"
                        listClassName="ws2-select-menu"
                        value={moveTo?.providerId ?? ''}
                        disabled={confirmBusy}
                        options={[
                          { value: '', label: '先不换，用到时再选' },
                          ...choices.filter((choice) => choice.providerId !== target.row.id)
                            .map((choice) => ({ value: choice.providerId, label: choice.label })),
                        ]}
                        onChange={(id) => setMoveTo(choices.find((choice) => choice.providerId === id))}
                      />
                    </div>
                  ) : null}
                  {moveTo ? (
                    <p className="ws2-dialog-hint">在这些对话里再说话时，之前的内容会发给「{moveTo.label}」。</p>
                  ) : target.active ? <p className="ws2-dialog-hint">它正在用；之后发消息前要先换一个服务。</p> : null}
                </ConfirmDialog>
              </OnSheet>
            )}
          </PresenceModal>
        </>
      ) : null}
    </div>
  );
}
