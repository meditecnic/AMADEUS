import { useEffect, useRef, useState, type RefObject } from 'react';
import type { ProviderMetadata } from '../../components/ProviderControls';
import { SalieriSelect } from '../../components/SalieriSelect';
import { refreshCapabilities } from '../capabilities';
import { connect, ConnectFailure, connectError, removeProfile, updateProfile } from '../connectApi';
import { ApiError } from '../dataApi';
import { WordRing } from '../PenRing';
import { baseUrlOf, canConnect, catalogEntry, chatModels, suggestModel, type CatalogEntry } from '../providerCatalog';
import { ProviderMark } from '../ProviderMark';
import { openExternal } from '../shell';
import { ConnectionSheet, hostOf, normalizeCustomBaseUrl, type ConnectionActions } from './ConnectionSheet';

type StepState = { state: 'idle' | 'doing' | 'done' | 'failed'; note?: string };
const STEPS = [
  { key: 'save', label: '保存密钥' },
  { key: 'list', label: '读取模型列表' },
  { key: 'check', label: '用所选模型试说一句' },
] as const;
type StepKey = typeof STEPS[number]['key'];

function ClosedSheet({
  anchor,
  entry,
  onClose,
  onSwitch,
  leaving = false,
  onExited,
}: {
  anchor: RefObject<HTMLDivElement | null>;
  entry: CatalogEntry;
  onClose: () => void;
  onSwitch: (entry: CatalogEntry) => void;
  leaving?: boolean;
  onExited?: () => void;
}) {
  const instead = catalogEntry(entry.instead);
  return (
    <ConnectionSheet
      anchor={anchor}
      title={entry.name}
      sub={entry.blurb}
      onClose={onClose}
      leaving={leaving}
      onExited={onExited}
      mark={<ProviderMark provider={{ id: entry.id, display_name: entry.name, base_url: baseUrlOf(entry) }} />}
    >
      <div className="ws2-cx-connect">
        <div className="ws2-m-flag is-bad" role="note">
          <b>现在还接不了</b>
          <span>{entry.waiting}</span>
          {entry.plan ? <span>{entry.plan.note}</span> : null}
        </div>
        {entry.plan ? (
          <p className="ws2-cx-terms">
            <button type="button" className="ws2-m-link" onClick={() => { void openExternal(entry.plan!.url).catch(() => undefined); }}>
              看 {hostOf(entry.plan.url)} 上的原文 ↗
            </button>
          </p>
        ) : null}
        {instead ? <p className="ws2-m-note">想现在就用，可以先接：{instead.name}。</p> : null}
        <div className="ws2-cx-actions">
          <button type="button" className="ws2-m-link" onClick={onClose}>关闭</button>
          {instead ? (
            <button type="button" className="ws2-m-btn" onClick={() => onSwitch(instead)} data-autofocus>
              改接 {instead.name}
            </button>
          ) : null}
        </div>
      </div>
    </ConnectionSheet>
  );
}

export function ConnectWizardSheet(props: ConnectionActions & {
  anchor: RefObject<HTMLDivElement | null>;
  entry: CatalogEntry;
  existing?: ProviderMetadata;
  leaving?: boolean;
  onExited?: () => void;
  onClose: () => void;
  onSwitch: (entry: CatalogEntry) => void;
}) {
  if (!canConnect(props.entry)) {
    return (
      <ClosedSheet
        anchor={props.anchor}
        entry={props.entry}
        onClose={props.onClose}
        onSwitch={props.onSwitch}
        leaving={props.leaving}
        onExited={props.onExited}
      />
    );
  }
  return <KeySheet {...props} />;
}

function KeySheet({
  anchor,
  entry,
  existing,
  providers,
  leaving = false,
  onExited,
  onClose,
  onCheck,
  onAdmit,
  onReload,
  onConfigChanged,
  onUse,
  locked,
}: ConnectionActions & {
  anchor: RefObject<HTMLDivElement | null>;
  entry: CatalogEntry;
  existing?: ProviderMetadata;
  leaving?: boolean;
  onExited?: () => void;
  onClose: () => void;
}) {
  const custom = !entry.builtin;
  const [key, setKey] = useState('');
  const [region, setRegion] = useState(0);
  const [baseUrl, setBaseUrl] = useState(baseUrlOf(entry, 0));
  const [name, setName] = useState(entry.id === 'custom' ? '' : entry.name);
  const [advanced, setAdvanced] = useState(entry.id === 'custom');
  const [steps, setSteps] = useState<Record<StepKey, StepState>>({
    save: { state: 'idle' },
    list: { state: 'idle' },
    check: { state: 'idle' },
  });
  const [failure, setFailure] = useState<{ title: string; fix: string } | null>(null);
  const [models, setModels] = useState<string[] | null>(null);
  const [model, setModel] = useState('');
  const [phase, setPhase] = useState<'form' | 'working' | 'pick' | 'pending' | 'done'>('form');
  const profile = useRef<{ id: string; version: string | null; made: boolean } | null>(null);
  const keepProfile = useRef(false);
  const displayName = name.trim() || hostOf(baseUrl) || entry.name;
  const savePending = async () => {
    keepProfile.current = true;
    mark('check', { state: 'failed' });
    setPhase('pending');
    await onReload();
  };

  useEffect(() => { if (entry.regions) setBaseUrl(baseUrlOf(entry, region)); }, [entry, region]);

  const mark = (step: StepKey, state: StepState) => setSteps((current) => ({ ...current, [step]: state }));
  const providerId = () => entry.builtin ?? profile.current?.id ?? '';
  const optionalKey = entry.id === 'custom';
  const needKey = !entry.noKey && !optionalKey && !(entry.builtin && existing?.configured && !key);

  const start = async () => {
    setFailure(null);
    setPhase('working');
    setSteps({ save: { state: 'doing' }, list: { state: 'idle' }, check: { state: 'idle' } });
    try {
      const url = custom ? normalizeCustomBaseUrl(baseUrl) : baseUrl.trim();
      if (custom && url !== baseUrl) setBaseUrl(url);
      const got = await connect(
        entry.builtin
          ? { providerId: entry.builtin }
          : { baseUrl: url, name: name.trim() || hostOf(url), catalogId: entry.id === 'custom' ? undefined : entry.id },
        key.trim(),
      );
      if (custom) {
        profile.current = {
          id: got.provider_id,
          version: got.configuration_version ?? null,
          made: !providers.some((row) => row.id === got.provider_id),
        };
      }
      refreshCapabilities(got.provider_id);
      onConfigChanged(got.provider_id);
      const rekeyed = got.check.code === 'not_checked';
      mark('save', {
        state: 'done',
        note: rekeyed
          ? '密钥已换，原来的模型不变'
          : key.trim()
            ? '只存在这台电脑上'
            : entry.noKey
              ? '本机服务，不需要密钥'
              : optionalKey
                ? '未填密钥（无密钥服务）'
                : '沿用已保存的密钥',
      });
      const chat = got.models_listed === false ? null : chatModels(got.models);
      setModels(chat);
      setModel((current) => {
        const saved = current || got.model_id;
        if (chat) return saved && chat.includes(saved) ? saved : suggestModel(entry, chat);
        return saved || existing?.default_model || '';
      });
      mark('list', { state: 'done', note: chat ? `${chat.length} 个对话模型` : '这家不提供列表，请手动填写模型名' });
      if (got.check.code === 'check_pending') return savePending();
      setPhase('pick');
    } catch (problem) {
      const step: StepKey = problem instanceof ConnectFailure && problem.step ? problem.step : 'save';
      if (step !== 'save') mark('save', { state: 'done' });
      if (step === 'check') mark('list', { state: 'done', note: '这家不提供列表' });
      mark(step, { state: 'failed' });
      setFailure(connectError(problem, step));
      setPhase('form');
    }
  };

  const finish = async () => {
    const id = providerId();
    const chosen = model.trim();
    if (!chosen) return;
    setFailure(null);
    setPhase('working');
    mark('check', { state: 'doing' });
    try {
      if (custom && profile.current) {
        const set = await updateProfile(profile.current.id, { default_model: chosen });
        profile.current = { ...profile.current, version: set.configuration_version ?? profile.current.version };
        refreshCapabilities(id);
        onConfigChanged(id);
      }
      const result = await onCheck(id, chosen);
      if (result?.status === 'failed' && [
        'rate_limited', 'chat_check_timeout', 'discovery_timeout', 'http_429', 'http_504',
      ].includes(result.code)) return savePending();
      if (result?.status !== 'ok') {
        throw new ApiError(0, result?.status === 'failed' ? result.code : 'configuration_changed');
      }
      if (custom && profile.current) await onAdmit(id, chosen, profile.current.version);
      keepProfile.current = true;
      await onReload();
      mark('check', { state: 'done', note: `${chosen} 回复正常` });
      setPhase('done');
    } catch (problem) {
      mark('check', { state: 'failed' });
      setFailure(connectError(problem, 'check'));
      setPhase('pick');
    }
  };

  const close = () => {
    if (profile.current?.made && !keepProfile.current) {
      void removeProfile(profile.current.id).catch(() => undefined).then(() => onReload());
    }
    onClose();
  };

  const busy = phase === 'working';
  const finished = phase === 'done' || phase === 'pending';
  return (
    <ConnectionSheet
      anchor={anchor}
      title={entry.id === 'custom' ? '接入 OpenAI 兼容服务' : `接入 ${entry.name}`}
      sub={entry.blurb}
      onClose={busy ? undefined : close}
      leaving={leaving}
      onExited={onExited}
      mark={<ProviderMark provider={{ id: entry.builtin ?? entry.id, display_name: entry.name || '+', base_url: baseUrlOf(entry) }} />}
    >
      <form
        className="ws2-cx-connect"
        onSubmit={(e) => {
          e.preventDefault();
          if (phase === 'form') void start();
          else if (phase === 'pick') void finish();
        }}
      >
        {finished ? null : (
          <fieldset disabled={busy || phase === 'pick'}>
            {entry.id === 'custom' ? (
              <label className="ws2-cx-labelled"><span>名称</span>
                <input className="ws2-cx-field" value={name} onChange={(e) => setName(e.target.value)} placeholder="给它起个名字，比如「中转站」" data-autofocus />
              </label>
            ) : null}
            {entry.regions ? (
              <div className="ws2-cx-labelled"><span>区域</span>
                <span className="ws2-choice" role="radiogroup" aria-label="区域">
                  {entry.regions.map((r, i) => (
                    <button key={r.label} type="button" role="radio" aria-checked={region === i} className={region === i ? 'on' : undefined} onClick={() => setRegion(i)}>
                      {r.label}
                      <WordRing seed={r.label} on={region === i} />
                    </button>
                  ))}
                </span>
              </div>
            ) : null}
            {entry.plan ? (
              <p className={`ws2-m-note ws2-cx-plan is-${entry.plan.fit}`}>
                {entry.plan.note}
                <button type="button" className="ws2-m-link" onClick={() => { void openExternal(entry.plan!.url).catch(() => undefined); }}>
                  原文 ↗
                </button>
              </p>
            ) : null}
            {entry.keeps ? (
              <p className="ws2-m-note ws2-cx-plan">
                {entry.keeps.note}
                <button type="button" className="ws2-m-link" onClick={() => { void openExternal(entry.keeps!.url).catch(() => undefined); }}>
                  隐私政策 ↗
                </button>
              </p>
            ) : null}
            {entry.noKey ? (
              <p className="ws2-m-note">{entry.name} 在这台电脑上运行，不需要密钥。先确认它已经打开，并且下载了至少一个模型。</p>
            ) : (
              <label className="ws2-cx-labelled"><span>API 密钥</span>
                <input
                  type="password"
                  className="ws2-cx-field"
                  value={key}
                  onChange={(e) => setKey(e.target.value)}
                  autoComplete="new-password"
                  spellCheck={false}
                  placeholder={
                    optionalKey
                      ? '粘贴密钥；无密钥的自建或本地网关服务可留空'
                      : entry.builtin && existing?.configured
                        ? '已保存过密钥 · 留空就沿用'
                        : entry.plan
                          ? '粘贴套餐的专属密钥'
                          : '粘贴密钥，通常以 sk- 开头'
                  }
                  data-autofocus={entry.id !== 'custom' || undefined}
                />
                {optionalKey ? <small>无密钥的自建或本地网关服务可留空。</small> : null}
              </label>
            )}
            {entry.keyUrl && !entry.noKey ? (
              <p className="ws2-cx-get">
                还没有密钥？
                <button type="button" className="ws2-m-link" onClick={() => { void openExternal(entry.keyUrl!).catch(() => undefined); }}>
                  到 {hostOf(entry.keyUrl)} 创建一个 ↗
                </button>
                <small>{entry.keyHint ?? '注册、充值或领取免费额度后，在「API Keys」里新建，复制回来粘贴。'}</small>
              </p>
            ) : entry.keyUrl && entry.noKey ? (
              <p className="ws2-cx-get">
                还没装？
                <button type="button" className="ws2-m-link" onClick={() => { void openExternal(entry.keyUrl!).catch(() => undefined); }}>
                  下载 {entry.name} ↗
                </button>
              </p>
            ) : null}
            {custom ? (
              advanced ? (
                <label className="ws2-cx-labelled"><span>服务地址</span>
                  <input
                    type="url"
                    className="ws2-cx-field ws2-path"
                    value={baseUrl}
                    onChange={(e) => setBaseUrl(e.target.value)}
                    onBlur={() => setBaseUrl((current) => normalizeCustomBaseUrl(current))}
                    spellCheck={false}
                    placeholder="https://example.com/v1"
                  />
                  <small>服务商文档里的 Base URL，通常以 /v1 结尾；若误带 /chat/completions 会自动去掉。</small>
                </label>
              ) : (
                <p className="ws2-cx-addr">
                  地址 <span className="ws2-path">{baseUrl}</span>{' '}
                  <button type="button" className="ws2-m-link" onClick={() => setAdvanced(true)}>改</button>
                </p>
              )
            ) : null}
          </fieldset>
        )}

        <ol className="ws2-cx-steps" aria-label="接入进度">
          {STEPS.map(({ key: k, label }) => (
            <li key={k} className={`is-${steps[k].state}`}>
              <i aria-hidden="true" />
              <span>{k === 'save' && (entry.noKey || (optionalKey && !key.trim())) ? '保存服务地址' : label}</span>
              {steps[k].note ? <small>{steps[k].note}</small> : null}
            </li>
          ))}
        </ol>

        {phase === 'pick' || (phase === 'working' && models !== null) || steps.check.state !== 'idle' ? (
          finished ? null : (
            models?.length ? (
              <div className="ws2-cx-labelled">
                <span>模型</span>
                <SalieriSelect
                  aria-label="模型"
                  className="ws2-cx-select"
                  triggerClassName="ws2-cx-select-trigger"
                  listClassName="ws2-select-menu"
                  value={model}
                  disabled={busy}
                  options={models.map((id) => ({
                    value: id,
                    label: `${id}${id === suggestModel(entry, models) ? '（推荐）' : ''}`,
                  }))}
                  onChange={setModel}
                />
                <small>之后可以在对话的模型菜单里随时换。</small>
              </div>
            ) : (
              <label className="ws2-cx-labelled"><span>模型</span>
                <input
                  className="ws2-cx-field ws2-path"
                  value={model}
                  onChange={(e) => setModel(e.target.value)}
                  placeholder="模型名，比如 deepseek-chat"
                  disabled={busy}
                  data-autofocus
                />
                <small>之后可以在对话的模型菜单里随时换。</small>
              </label>
            )
          )
        ) : null}

        {failure ? (
          <div className="ws2-m-flag is-bad" role="alert"><b>{failure.title}</b><span>{failure.fix}</span></div>
        ) : null}
        {phase === 'done' ? (
          <p className="ws2-m-flag" role="status">已接入。{displayName} 出现在对话的模型菜单里了。</p>
        ) : null}

        {phase === 'pending' && <p className="ws2-m-flag" role="status">{displayName} 已保存，还没测通。</p>}
        <div className="ws2-cx-actions">
          {finished ? (
            <>
              <button type="button" className="ws2-m-link" onClick={onClose}>完成</button>
              {phase === 'done' && (
                <button type="button" className="ws2-m-btn" disabled={locked} onClick={() => { onUse(providerId(), model.trim()); onClose(); }}>
                  现在就用它
                </button>
              )}
            </>
          ) : (
            <>
              <button type="button" className="ws2-m-link" onClick={close} disabled={busy}>取消</button>
              {phase === 'pick' || (busy && steps.check.state === 'doing') ? (
                <button type="submit" className="ws2-m-btn" disabled={busy || !model.trim()}>{busy ? '正在试…' : '试一下并接入'}</button>
              ) : (
                <button
                  type="submit"
                  className="ws2-m-btn"
                  disabled={busy || (needKey && !key.trim()) || (custom && !normalizeCustomBaseUrl(baseUrl))}
                >
                  {busy ? '正在接…' : '下一步'}
                </button>
              )}
            </>
          )}
        </div>
      </form>
    </ConnectionSheet>
  );
}
