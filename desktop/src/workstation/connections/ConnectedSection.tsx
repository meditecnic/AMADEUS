import { useEffect, useId, useState } from 'react';
import type { ProviderMetadata } from '../../components/ProviderControls';
import { refreshCapabilities } from '../capabilities';
import {
  clearKey, connect, ConnectFailure, connectError, listModels, refreshModelCatalog, removeProfile, saveKey, signOutOfChatGPT, updateProfile,
} from '../connectApi';
import { chatCheckMessage } from '../ConnectionCheck';
import { connectionLamp, type ConnectionLamp } from '../ConnectionList';
import { ApiError } from '../dataApi';
import { setShelf, useModelShelf } from '../modelShelf';
import { accessWords, chatModels, entryFor } from '../providerCatalog';
import { ProviderMark } from '../ProviderMark';
import { openExternal } from '../shell';
import { problemText, useChatGPTAccount } from './chatgpt';
import {
  hostOf,
  isCustomProvider,
  normalizeCustomBaseUrl,
  type ConnectionActions,
  type ConnectionConfirmRequest,
  type ModelChoice,
} from './ConnectionSheet';

const LAMP_TEXT: Record<ConnectionLamp, string> = {
  ok: '可用',
  manual: '手动启用',
  idle: '已接入',
  checking: '测试中',
  bad: '测试没通过',
  key: '缺密钥',
  pending: '待测试',
  off: '已停用',
};

export function ConnectedSection({
  rows,
  actions,
  onRequestConfirm,
  onSignIn,
}: {
  rows: ProviderMetadata[];
  actions: ConnectionActions;
  onRequestConfirm: (request: ConnectionConfirmRequest) => void;
  onSignIn: () => void;
}) {
  const [open, setOpen] = useState<string | null>(() => {
    const active = actions.providers.find((row) => row.id === actions.activeProviderId);
    return active?.credential_required && !active.configured ? active.id : null;
  });
  const [refreshing, setRefreshing] = useState(false);
  const [catalogStatus, setCatalogStatus] = useState('');
  const [catalogDate, setCatalogDate] = useState('');

  const refreshCatalog = async () => {
    if (refreshing || actions.relocating || actions.locked) return;
    setRefreshing(true);
    setCatalogStatus('正在刷新型号信息…');
    try {
      const { catalog_verified_at } = await refreshModelCatalog();
      setCatalogDate(new Date(catalog_verified_at).toLocaleString());
      refreshCapabilities();
      const updated = await actions.onReload(true).then(() => true, () => false);
      setCatalogStatus(updated ? '型号信息已刷新' : '型号信息已刷新，菜单暂未更新。');
    } catch {
      setCatalogStatus('刷新失败，继续使用上次型号信息。');
    } finally {
      setRefreshing(false);
    }
  };

  return (
    <section className="ws2-m-sec" aria-labelledby="ws2-cx-on">
      <div className="ws2-m-group" id="ws2-cx-on">已接入 <small>{rows.length}</small></div>
      <div className="ws2-m-foot">
        <button
          type="button"
          className="ws2-m-link"
          disabled={refreshing || actions.relocating || actions.locked}
          onClick={() => void refreshCatalog()}
        >
          刷新型号信息
        </button>
        <span className="ws2-m-note" role="status">
          {catalogStatus}{catalogDate && !refreshing ? ` · ${catalogDate}` : ''}
        </span>
      </div>
      {rows.length ? (
        <ul className="ws2-cx-list">
          {rows.map((row) => (
            <ConnectedRow
              key={row.id}
              row={row}
              {...actions}
              open={open === row.id}
              onToggle={() => setOpen((current) => (current === row.id ? null : row.id))}
              onRequestConfirm={onRequestConfirm}
              onSignIn={onSignIn}
            />
          ))}
        </ul>
      ) : (
        <p className="ws2-m-flag">还没有能用的服务。从下面选一家接入。</p>
      )}
    </section>
  );
}

function ConnectedRow({
  row,
  open,
  onToggle,
  onRequestConfirm,
  onSignIn,
  activeProviderId,
  activeModelId,
  locked,
  relocating,
  onRelocating,
  checkFor,
  onCheck,
  onUse,
  onAdmit,
  onReload,
  onConfigChanged,
  moveConversations,
}: ConnectionActions & {
  row: ProviderMetadata;
  open: boolean;
  onToggle: () => void;
  onRequestConfirm: (request: ConnectionConfirmRequest) => void;
  onSignIn: () => void;
}) {
  const active = row.id === activeProviderId;
  const model = active ? activeModelId : row.default_model;
  const check = checkFor(row.id, model);
  const plan = row.id === 'chatgpt';
  const [account] = useChatGPTAccount(plan, check ?? row);
  const signInAgain = account?.state === 'sign_in_again';
  const lamp = signInAgain ? 'key' : connectionLamp(row, check);
  const custom = isCustomProvider(row);
  const entry = entryFor(row);
  const detailId = useId();
  const [models, setModels] = useState<string[] | null | 'loading' | 'failed' | 'unlisted'>(null);
  const [filter, setFilter] = useState('');
  const [keyEdit, setKeyEdit] = useState<string | null>(active && !plan && row.credential_required && !row.configured ? '' : null);
  const [urlEdit, setUrlEdit] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState<{ bad?: boolean; text: string } | null>(null);
  const shelf = useModelShelf();

  useEffect(() => {
    if (relocating || !open || models !== null || !row.model_discovery || (row.credential_required && !row.configured)) return;
    setModels('loading');
    listModels(row.id).then((ids) => setModels(ids ? chatModels(ids) : 'unlisted')).catch(() => setModels('failed'));
  }, [relocating, open, models, row]);

  const test = async () => {
    setNote(null);
    const result = await onCheck(row.id, model);
    if (result?.status === 'ok' && row.selector_admission === 'pending') {
      await onAdmit(row.id, model, row.configuration_version);
    }
  };

  const act = async (work: () => Promise<unknown>, done?: string | ((result: unknown) => string)) => {
    setBusy(true);
    setNote(null);
    try {
      const result = await work();
      refreshCapabilities(row.id);
      onConfigChanged(row.id);
      await onReload();
      const text = typeof done === 'function' ? done(result) : done;
      if (text) setNote({ text });
      return true;
    } catch (failure) {
      if (failure instanceof ApiError && failure.code === 'data_relocating') {
        onRelocating?.();
        setNote({ bad: true, text: '数据已迁移至新位置，需立即重启 AMADEUS 完成切换。' });
        return false;
      }
      const mapped = failure instanceof ApiError && failure.code === 'invalid_credentials'
        ? new ConnectFailure(failure.status, 'credential_rejected', failure instanceof ConnectFailure ? failure.step : undefined)
        : failure;
      const words = connectError(mapped, mapped instanceof ConnectFailure ? mapped.step : undefined);
      setNote({ bad: true, text: `${words.title}。${words.fix}` });
      return false;
    } finally {
      setBusy(false);
    }
  };

  const leave = (to: ModelChoice | undefined, work: () => Promise<unknown>) => act(async () => {
    if (to) {
      await moveConversations?.(row.id, to);
      if (active) onUse(to.providerId, to.modelId);
    }
    await work();
  });

  const list = Array.isArray(models) ? models : [];
  const kept = shelf[row.id];
  const shown = (id: string) => !kept?.length || kept.includes(id);
  const visible = list.filter((id) => id.toLowerCase().includes(filter.trim().toLowerCase()));
  const toggle = (id: string) => {
    if (busy || relocating) return;
    const base = kept?.length ? kept : list;
    const next = base.includes(id) ? base.filter((x) => x !== id) : [...base, id];
    setShelf(row.id, next.length === list.length ? null : next);
  };

  return (
    <li className={`ws2-cx-row${active ? ' is-active' : ''}${open ? ' is-open' : ''}`} data-provider-id={row.id}>
      <div className="head">
        <button type="button" className="main" aria-expanded={open} aria-controls={detailId} onClick={onToggle}>
          <ProviderMark provider={row} />
          <span className="txt">
            <b>{row.display_name}</b>
            <small>{model || '未选模型'}{custom && row.base_url ? ` · ${hostOf(row.base_url)}` : ''}</small>
          </span>
          <span className={`ws2-cx-lamp is-${lamp}`}><i aria-hidden="true" />{signInAgain ? '要重新登录' : lamp === 'key' ? accessWords(row.id).short : LAMP_TEXT[lamp]}</span>
          <span className="chev" aria-hidden="true" />
        </button>
        {active ? <span className="ws2-cx-tag">当前</span> : (
          <button
            type="button"
            className="ws2-m-link ws2-cx-use"
            disabled={locked || lamp === 'pending' || lamp === 'off' || lamp === 'key'}
            title={locked ? '这一轮回复结束后才能换' : undefined}
            onClick={() => onUse(row.id)}
          >
            使用
          </button>
        )}
      </div>
      <div className={`ws2-fold${open ? ' is-open' : ''}`} id={detailId} data-reduced-fade="transition" aria-hidden={!open} inert={!open}>
        <div className="ws2-fold-inner">
        <div className="detail">
          {lamp === 'pending' ? (
            <p className="ws2-m-flag">这个接入还没通过测试，暂时不出现在对话的模型菜单里。测一下，通过后自动启用。</p>
          ) : null}
          <div className="ws2-m-row">
            <div className="ws2-m-label">
              <b>连接测试</b>
              <small className={check?.status === 'ok' ? 'is-done' : undefined}>
                {check?.status === 'checking' ? '正在用 ' + model + ' 试说一句…'
                  : check?.status === 'ok' ? `通过 · ${model} 能正常回复`
                    : check?.status === 'failed' ? chatCheckMessage(check.code)
                      : `会用所选模型发一句很短的话，${plan ? '算一次套餐用量' : '可能产生极少的费用'}；不含聊天内容。`}
              </small>
            </div>
            <span className="ws2-m-acts">
              {lamp === 'pending' ? (
                <button
                  type="button"
                  className="ws2-m-link"
                  disabled={relocating}
                  onClick={() => { void onAdmit(row.id, model, row.configuration_version, 'manual'); }}
                >
                  不测，直接启用
                </button>
              ) : null}
              <button
                type="button"
                className="ws2-m-btn"
                onClick={() => { void test(); }}
                disabled={relocating || check?.status === 'checking' || !model}
              >
                测一下
              </button>
            </span>
          </div>

          {plan ? (
            <div className="ws2-m-row">
              <div className="ws2-m-label">
                <b>账号</b>
                <small>{account?.state === 'connected' ? account.email ?? '已登录' : problemText(account) ?? '没有登录'}</small>
              </div>
              <span className="ws2-m-acts">
                {row.configured ? (
                  <button
                    type="button"
                    className="ws2-m-link is-danger"
                    disabled={relocating}
                    onClick={() => onRequestConfirm({
                      kind: 'sign_out', row, active, run: (to) => leave(to, async () => {
                        const { problem } = await signOutOfChatGPT();
                        if (problem) onSignIn(); // The row may be gone; what is left to do is said there.
                      }).then((left) => { if (left) setModels(null); return left; }),
                    })}
                  >
                    退出登录
                  </button>
                ) : null}
                {account?.state !== 'connected' ? (
                  <button type="button" className="ws2-m-btn" disabled={relocating} onClick={onSignIn} data-testid={active ? 'credential-input' : undefined}>
                    {signInAgain ? '重新登录' : '登录'}
                  </button>
                ) : null}
              </span>
            </div>
          ) : null}
          {!plan && (row.credential_required || custom) ? (
            <div className="ws2-m-row">
              <div className="ws2-m-label">
                <b>密钥</b>
                <small>{row.configured ? '已保存 · 不回显' : custom ? '没有密钥（本机服务通常不需要）' : '还没有密钥'}</small>
              </div>
              {keyEdit === null ? (
                <span className="ws2-m-acts">
                  {entry?.keyUrl ? (
                    <button type="button" className="ws2-m-link" onClick={() => { void openExternal(entry.keyUrl!).catch(() => undefined); }}>
                      去获取 ↗
                    </button>
                  ) : null}
                  {row.configured && !custom ? (
                    <button
                      type="button"
                      className="ws2-m-link is-danger"
                      disabled={relocating}
                      onClick={() => onRequestConfirm({
                        kind: 'clear',
                        row,
                        active,
                        run: (to) => leave(to, () => clearKey(row.id)),
                      })}
                    >
                      清除
                    </button>
                  ) : null}
                  <button type="button" className="ws2-m-btn" disabled={relocating} onClick={() => setKeyEdit('')}>
                    {row.configured ? '更换' : '填写'}
                  </button>
                </span>
              ) : (
                <form
                  className="ws2-cx-inline"
                  onSubmit={(e) => {
                    e.preventDefault();
                    const key = keyEdit.trim();
                    if (!key || busy || relocating) return;
                    const work = row.id === 'custom'
                      ? () => saveKey(row.id, key)
                      : () => connect({ providerId: row.id }, key);
                    void act(
                      work,
                      (result) => (result && typeof result === 'object' && 'check' in result && (result as { check?: { ok?: boolean } }).check?.ok
                        ? '密钥已验证并保存。'
                        : '密钥已保存。测一下看看能不能用。'),
                    ).then((ok) => {
                      if (ok) {
                        setKeyEdit(null);
                        setModels(null);
                      }
                    });
                  }}
                >
                  <input
                    type="password"
                    className="ws2-cx-field"
                    value={keyEdit}
                    autoFocus
                    autoComplete="new-password"
                    spellCheck={false}
                    placeholder="粘贴新的 API 密钥"
                    aria-label={`${row.display_name} 的新密钥`}
                    data-testid={active ? 'credential-input' : undefined}
                    onChange={(e) => setKeyEdit(e.target.value)}
                    onKeyDown={(e) => { if (e.key === 'Escape') { e.stopPropagation(); e.preventDefault(); setKeyEdit(null); } }}
                  />
                  <button type="button" className="ws2-m-link" onClick={() => setKeyEdit(null)}>取消</button>
                  <button type="submit" className="ws2-m-btn" disabled={busy || relocating || !keyEdit.trim()}>{busy ? '保存中…' : '保存'}</button>
                </form>
              )}
            </div>
          ) : null}

          {custom && row.id !== 'custom' ? (
            <div className="ws2-m-row">
              <div className="ws2-m-label"><b>服务地址</b><small className="ws2-path">{row.base_url || '—'}</small></div>
              {urlEdit === null ? (
                <span className="ws2-m-acts">
                  <button type="button" className="ws2-m-btn" disabled={relocating} onClick={() => setUrlEdit(row.base_url ?? '')}>修改</button>
                </span>
              ) : (
                <form
                  className="ws2-cx-inline"
                  onSubmit={(e) => {
                    e.preventDefault();
                    const nextUrl = normalizeCustomBaseUrl(urlEdit);
                    if (!nextUrl || busy || relocating) return;
                    setUrlEdit(nextUrl);
                    void act(() => updateProfile(row.id, { base_url: nextUrl }), '地址已改。测一下看看能不能用。')
                      .then((ok) => { if (ok) { setUrlEdit(null); setModels(null); } });
                  }}
                >
                  <input
                    type="url"
                    className="ws2-cx-field"
                    value={urlEdit}
                    autoFocus
                    spellCheck={false}
                    aria-label="服务地址"
                    onChange={(e) => setUrlEdit(e.target.value)}
                    onBlur={() => setUrlEdit((current) => (current === null ? null : normalizeCustomBaseUrl(current)))}
                    onKeyDown={(e) => { if (e.key === 'Escape') { e.stopPropagation(); e.preventDefault(); setUrlEdit(null); } }}
                  />
                  <button type="button" className="ws2-m-link" onClick={() => setUrlEdit(null)}>取消</button>
                  <button type="submit" className="ws2-m-btn" disabled={busy || relocating || !normalizeCustomBaseUrl(urlEdit)}>{busy ? '保存中…' : '保存'}</button>
                </form>
              )}
            </div>
          ) : null}

          {row.model_discovery ? (
            <div className="ws2-cx-models">
              <div className="ws2-m-label">
                <b>对话里显示的模型</b>
                <small>
                  {models === 'loading' ? '正在读取模型列表…'
                    : models === 'failed' ? '没能读到模型列表。'
                      : models === null || models === 'unlisted' ? (row.credential_required && !row.configured ? `${accessWords(row.id).missing}，读不到模型列表。` : '这个服务不提供模型列表。')
                        : `勾选的会出现在对话的模型菜单里 · 已选 ${kept?.length ? list.filter(shown).length : list.length} / 共 ${list.length}`}
                </small>
              </div>
              {list.length ? (
                <>
                  {list.length > 10 ? (
                    <input
                      type="search"
                      className="ws2-cx-field ws2-cx-filter"
                      placeholder="筛选模型"
                      aria-label="筛选模型"
                      value={filter}
                      onChange={(e) => setFilter(e.target.value)}
                    />
                  ) : null}
                  <ul className="ws2-cx-modelgrid">
                    {visible.map((id) => (
                      <li key={id}>
                        <label className={shown(id) ? 'on' : undefined}>
                          <input type="checkbox" checked={shown(id)} disabled={busy || relocating} onChange={() => toggle(id)} />
                          <span className="ws2-path">{id}</span>
                          {id === row.default_model ? <em>默认</em> : null}
                          {custom && id !== row.default_model ? (
                            <button
                              type="button"
                              className="ws2-m-link mk"
                              disabled={busy || relocating}
                              onClick={(e) => {
                                e.preventDefault();
                                void act(() => updateProfile(row.id, { default_model: id }), `默认模型改为 ${id}。`);
                              }}
                            >
                              设为默认
                            </button>
                          ) : null}
                        </label>
                      </li>
                    ))}
                  </ul>
                  {kept?.length ? (
                    <button type="button" className="ws2-m-link" disabled={busy || relocating} onClick={() => setShelf(row.id, null)}>
                      全部显示
                    </button>
                  ) : null}
                </>
              ) : null}
            </div>
          ) : null}

          <div className="ws2-m-foot">
            {note ? <p className={`ws2-m-note${note.bad ? ' is-bad' : ''}`} role={note.bad ? 'alert' : 'status'}>{note.text}</p> : <span />}
            {custom && row.id !== 'custom' ? (
              <span className="ws2-m-acts">
                <button
                  type="button"
                  className="ws2-m-link is-danger"
                  onClick={() => onRequestConfirm({
                    kind: 'remove',
                    row,
                    active,
                    run: (to) => leave(to, () => removeProfile(row.id)),
                  })}
                  disabled={relocating || (active && locked)}
                >
                  移除这个接入
                </button>
              </span>
            ) : null}
          </div>
        </div>
        </div>
      </div>
    </li>
  );
}
