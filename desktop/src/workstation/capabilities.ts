import { useCallback, useEffect, useSyncExternalStore } from 'react';
import { apiFetch } from '../apiBase';
import { ApiError } from './dataApi';

/*
 * What the model in use can do (GET /api/capabilities), for the hints by the composer and on 02 连接, and for any
 * control that should grey itself out: `useCapabilities(provider, model).usable('vision')`. Every reader of one
 * provider and model shares a single copy, so turning an ability on in the settings is seen by the composer at once.
 */

export type CapabilityName = 'vision' | 'ocr' | 'web_search' | 'web_fetch' | 'voice_input' | 'sheets';
export const CAPABILITY_NAMES: CapabilityName[] = ['vision', 'ocr', 'web_search', 'web_fetch', 'voice_input', 'sheets'];
export const CAPABILITY_LABEL: Record<CapabilityName, string> = {
  vision: '看图', ocr: '读文件', web_search: '联网搜索', web_fetch: '读网页', voice_input: '语音输入', sheets: '图纸',
};

export interface CapabilityEntry {
  state: 'ready' | 'via' | 'off' | 'unavailable';
  gate: 'verified' | 'unverified' | 'not_applicable';
  sends_to: string[];
  reason: string | null;
  opt_in: { required: boolean; enabled: boolean };
}

export interface CapabilityManifest {
  provider_id: string;
  model: string;
  model_supports: { image_input: boolean | null; pdf_input: boolean | null; source: 'models_dev' | 'unknown' };
  capabilities: Record<CapabilityName, CapabilityEntry>;
}

export type HintTone = 'ready' | 'via' | 'unverified' | 'off';

export interface CapabilityHint {
  name: CapabilityName;
  label: string;
  /** A control for this ability may be offered. */
  usable: boolean;
  tone: HintTone;
  /** What the hint says after the ability's name: 能用, 经 DeepSeek, 未验证, or why it is off. */
  text: string;
  /** A compatible endpoint's ungated ability: the user may turn it on (or has). */
  optIn: { required: boolean; enabled: boolean };
  /** Known external recipient display names, if any. */
  sendsTo: string[];
}

const SERVICE: Record<string, string> = {
  deepseek: 'DeepSeek', tavily: 'Tavily', firecrawl: 'Firecrawl', tinyfish: 'TinyFish', exa: 'Exa', gemini_native: 'Gemini',
};
export const serviceName = (id: string) => SERVICE[id] ?? id;

const OFF_REASON: Record<string, string> = {
  opt_in_required: '兼容端点默认关着，可在「02 连接」里自行打开',
  not_open: '还没开放',
  search_disabled: '联网已在设置里关掉',
  no_search_key: '还没填搜索服务的密钥',
  no_deepseek_key: '还没填 DeepSeek 的密钥',
  model_text_only: '这个模型只读文字',
  model_capability_unknown: '目录里没有这个模型的看图信息',
  model_reads_images: '模型自己能看图，不用另外识别',
  model_absent: '本机语音模型还没下载',
  model_downloading: '本机语音模型正在下载',
  speech_runtime_missing: '本机缺语音识别运行库',
};
const offText = (reason: string | null) => (reason ? OFF_REASON[reason] ?? `用不了（${reason}）` : '用不了');

export function capabilityHint(name: CapabilityName, entry: CapabilityEntry | undefined, failed = false): CapabilityHint {
  const label = CAPABILITY_LABEL[name];
  if (!entry) {
    return {
      name, label, usable: false, tone: 'off',
      text: failed ? '读取失败' : '读取中',
      optIn: { required: false, enabled: false },
      sendsTo: [],
    };
  }
  const optIn = entry.opt_in;
  const sendsTo = entry.sends_to.map(serviceName);
  const names = sendsTo.join('、');
  if (entry.state === 'off' && entry.reason === 'opt_in_required') {
    const route = names ? `发往 ${names}` : '';
    return {
      name, label, usable: false, tone: 'unverified',
      text: ['未验证', route, OFF_REASON.opt_in_required].filter(Boolean).join(' · '),
      optIn, sendsTo,
    };
  }
  if (entry.state === 'off' || entry.state === 'unavailable') {
    return { name, label, usable: false, tone: 'off', text: offText(entry.reason), optIn, sendsTo: [] };
  }
  const route = entry.state === 'via' ? `经 ${names || '另一家服务'} 处理` : names ? `发往 ${names}` : '';
  if (entry.gate === 'unverified' && !optIn.enabled) {
    return { name, label, usable: false, tone: 'unverified', text: ['未验证', route].filter(Boolean).join(' · '), optIn, sendsTo };
  }
  const head = entry.gate === 'unverified' ? '未验证 · 已自行打开' : entry.state === 'via' ? '' : '能用';
  return {
    name, label, usable: true, tone: entry.state === 'via' ? 'via' : 'ready',
    text: [head, route].filter(Boolean).join(' · '), optIn, sendsTo,
  };
}

type Slot = {
  providerId: string;
  manifest: CapabilityManifest | null;
  failed: boolean;
  loading: boolean;
  asked: number;
  seq: number;
  appliedPatchSeq: number;
};
const slots = new Map<string, Slot>();
const providerRev = new Map<string, number>();
const listeners = new Set<() => void>();
let revCounter = 0;
let globalRev = 0;
let seqCounter = 0;
let version = 0;
const EMPTY: Slot = { providerId: '', manifest: null, failed: false, loading: false, asked: -1, seq: 0, appliedPatchSeq: 0 };

const keyOf = (providerId: string, model: string) => JSON.stringify([providerId, model]);
const targetRev = (providerId: string) => Math.max(globalRev, providerRev.get(providerId) ?? 0);
const notify = () => { version += 1; listeners.forEach((fn) => fn()); };
const put = (key: string, slot: Slot) => { slots.set(key, slot); notify(); };

async function request(path: string, init?: RequestInit): Promise<CapabilityManifest> {
  let response: Response;
  try {
    response = await apiFetch(path, init);
  } catch {
    throw new ApiError(0, 'unreachable');
  }
  if (!response.ok) {
    const detail = await response.json().then((body) => body?.detail, () => undefined);
    throw new ApiError(response.status, typeof detail?.code === 'string' ? detail.code : `http_${response.status}`);
  }
  return response.json() as Promise<CapabilityManifest>;
}

function load(providerId: string, model: string) {
  const key = keyOf(providerId, model);
  const target = targetRev(providerId);
  const was = slots.get(key);
  if (was && ((was.loading && was.asked === target) || (!was.loading && was.asked >= target))) return;
  const seq = ++seqCounter;
  put(key, {
    providerId,
    manifest: was?.manifest ?? null,
    failed: false,
    loading: true,
    asked: target,
    seq,
    appliedPatchSeq: was?.appliedPatchSeq ?? 0,
  });
  const query = new URLSearchParams({ provider_id: providerId, model });
  request(`/api/capabilities?${query}`).then(
    (manifest) => {
      const current = slots.get(key);
      if (!current || current.seq !== seq || targetRev(providerId) !== target) return;
      put(key, { ...current, manifest, failed: false, loading: false, asked: target });
    },
    () => {
      const current = slots.get(key);
      if (!current || current.seq !== seq || targetRev(providerId) !== target) return;
      put(key, { ...current, manifest: null, failed: true, loading: false, asked: target });
    },
  );
}

/** Read manifests again (globally, or for one provider whose address, key, or profile changed). Until they come back
 *  nobody reads one, so nothing is used on the strength of what the old address or key allowed. */
export function refreshCapabilities(providerId?: string) {
  revCounter += 1;
  if (providerId) providerRev.set(providerId, revCounter);
  else globalRev = revCounter;
  for (const [key, slot] of slots) {
    if (providerId && slot.providerId !== providerId) continue;
    slots.set(key, { ...slot, manifest: null, failed: false, loading: false, seq: ++seqCounter });
  }
  notify();
}

/** Read every manifest again after a change that leaves each model's own address and key alone (the search services,
 *  the settings page opened again): the last answer stays in view until the new one comes, so nothing blinks. */
export function revalidateCapabilities() {
  revCounter += 1;
  globalRev = revCounter;
  for (const [key, slot] of slots) slots.set(key, { ...slot, loading: false, seq: ++seqCounter });
  notify();
}

/** Tests: forget every manifest read so far. */
export function resetCapabilities() {
  slots.clear();
  providerRev.clear();
  revCounter = 0;
  globalRev = 0;
  seqCounter = 0;
  notify();
}

export async function setCapabilityOptIn(providerId: string, model: string, capability: CapabilityName, enabled: boolean) {
  const startRev = targetRev(providerId);
  const patchSeq = ++seqCounter;
  const manifest = await request('/api/capabilities/opt-in', {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ provider_id: providerId, model, capability, enabled }),
  });
  if (targetRev(providerId) !== startRev) {
    refreshCapabilities(providerId);
    return manifest;
  }
  const key = keyOf(providerId, model);
  const current = slots.get(key);
  if (current && current.appliedPatchSeq > patchSeq) return manifest;
  put(key, {
    providerId,
    manifest,
    failed: false,
    loading: false,
    asked: startRev,
    seq: ++seqCounter,
    appliedPatchSeq: patchSeq,
  });
  return manifest;
}

export interface Capabilities {
  manifest: CapabilityManifest | null;
  loading: boolean;
  failed: boolean;
  hint: (name: CapabilityName) => CapabilityHint;
  usable: (name: CapabilityName) => boolean;
  setOptIn: (name: CapabilityName, enabled: boolean) => Promise<CapabilityManifest>;
  refresh: () => void;
}

const subscribe = (fn: () => void) => { listeners.add(fn); return () => { listeners.delete(fn); }; };
const snapshot = () => version;

export function useCapabilities(providerId: string | null | undefined, model: string | null | undefined): Capabilities {
  const key = providerId && model ? keyOf(providerId, model) : null;
  useSyncExternalStore(subscribe, snapshot, snapshot);
  const slot = key ? slots.get(key) ?? EMPTY : EMPTY;
  const target = providerId ? targetRev(providerId) : 0;
  const stale = Boolean(key && slot.asked < target);
  useEffect(() => {
    if (providerId && model && stale) load(providerId, model);
  }, [providerId, model, stale, target]);
  const manifest = !slot.failed && slot.manifest
    && slot.manifest.provider_id === providerId && slot.manifest.model === model
    ? slot.manifest
    : null;
  const failed = Boolean(key && !stale && slot.failed);
  const hint = useCallback((name: CapabilityName) => capabilityHint(name, manifest?.capabilities[name], failed), [manifest, failed]);
  const setOptIn = useCallback((name: CapabilityName, enabled: boolean) => {
    if (!providerId || !model) return Promise.reject(new ApiError(0, 'no_model'));
    return setCapabilityOptIn(providerId, model, name, enabled);
  }, [providerId, model]);
  const refresh = useCallback(() => {
    refreshCapabilities(providerId ?? undefined);
  }, [providerId]);
  return {
    manifest,
    loading: Boolean(key && (slot.loading || stale)),
    failed,
    hint,
    usable: (name) => hint(name).usable,
    setOptIn,
    refresh,
  };
}
