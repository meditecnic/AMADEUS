import React, { useState, useEffect, useRef } from 'react';

import { type ModelCatalogEntry } from './ProviderControls';

export type CredentialStatus = 'checking' | 'configured' | 'not_configured' | 'saving' | 'error';

/** Paid web-search backends only (Tavily | Firecrawl). No free HTML fallback. */
export type WebSearchProviderId = 'tavily' | 'firecrawl';

export interface WebSearchProviderInfo {
  id: WebSearchProviderId;
  label: string;
  configured: boolean;
  docs_url?: string;
  hint?: string;
}

/** GET /api/search/settings: the lookup pool in the order it is tried; this panel sets the keyed services it knows. */
export interface WebSearchSettingsSnapshot {
  enabled?: boolean;
  order: string[];
  providers: Partial<Record<string, WebSearchProviderInfo>>;
  configured?: boolean;
}

export const firstWebSearchProvider = (order: readonly string[]): WebSearchProviderId =>
  (order.find((id) => id === 'tavily' || id === 'firecrawl') as WebSearchProviderId | undefined) ?? 'tavily';

/** Q20-A / Q21: conversation identity mode. Never infer from nicknames. */
export type IdentityMode = 'okabe' | 'self';
/** Product default for new conversations (Q20-A). In a trial copy one starts as oneself: that is whom its character
 *  was written for. */
export const DEFAULT_IDENTITY_MODE: IdentityMode = import.meta.env.VITE_AMADEUS_SESSION_ID ? 'self' : 'okabe';
export const IDENTITY_MODE_STORAGE_KEY = 'amadeus_pc_identity_mode';

export function normalizeIdentityMode(value: unknown): IdentityMode {
  return value === 'self' || value === 'okabe' ? value : DEFAULT_IDENTITY_MODE;
}

export function loadStoredIdentityMode(): IdentityMode {
  try {
    return normalizeIdentityMode(localStorage.getItem(IDENTITY_MODE_STORAGE_KEY));
  } catch {
    return DEFAULT_IDENTITY_MODE;
  }
}

export function persistIdentityMode(mode: IdentityMode): void {
  try {
    localStorage.setItem(IDENTITY_MODE_STORAGE_KEY, normalizeIdentityMode(mode));
  } catch {
    /* ignore quota / private mode */
  }
}

/* --- Slice B: self-mode call name (application-level config, not memory) --- */

export const SELF_NAME_MAX_CODEPOINTS = 40;
export const SELF_NAME_STORAGE_KEY = 'amadeus_pc_self_name';
export const RESERVED_OKABE_NAME_HINT = '如需使用冈部身份，请切换到「冈部」模式。';
export const SELF_NAME_TOO_LONG_HINT = `称呼最多 ${SELF_NAME_MAX_CODEPOINTS} 个字符。`;
export const SELF_NAME_INVALID_CHARS_HINT =
  "称呼只能包含字母、数字、空格及 - ' · ・ . 分隔符。";

// Rework contract: self_name is a NAME, not free text. Allowlist only — Unicode
// letters/digits, plain space, and common name separators - ' · ・ .
// Everything else (quotes, brackets, colons, slashes, underscores, control or
// format chars, U+2028/U+2029, emoji, symbols) fails with an explicit error;
// no silent repair. Mirrors backend prompt_compiler allowlist exactly.
const NAME_ALLOWED_RE = /^[\p{L}\p{Nd} \-'.\u00b7\u30fb]+$/u;

// Separators/punctuation ignored when comparing against reserved Okabe names
// (mirrors backend prompt_compiler._NAME_SEPARATORS_RE).
const NAME_SEPARATORS_RE = /[\s\u3000\u30fb.,\u00b7\-_'\u2019"\u201c\u201d\u300c\u300d\u300e\u300f()\uff08\uff09!\uff01?\uff1f~\uff5e*\u00d7+|/\\:;\uff1a\uff1b]/g;

// Q21 guard: names that would blur self mode into the Okabe identity.
// MUST stay identical to _RESERVED_OKABE_NAMES in backend prompt_compiler.py.
const RESERVED_OKABE_NAMES = new Set([
  '岡部', '岡部倫太郎', '冈部', '冈部伦太郎',
  '鳳凰院凶真', '凤凰院凶真',
  'okabe', 'rintarookabe', 'okaberintaro', 'hououinkyouma', 'kyoumahououin',
]);

function normalizeNameForGuard(value: string): string {
  return value.normalize('NFKC').toLowerCase().replace(NAME_SEPARATORS_RE, '');
}

export function isReservedOkabeName(value: string): boolean {
  return RESERVED_OKABE_NAMES.has(normalizeNameForGuard(value));
}

export type SelfNameValidation =
  | { ok: true; value: string }
  | { ok: false; error: string };

/** Validate the call name; empty means "unset" and is valid.
 *  Order mirrors backend sanitize_self_name: edge-trim (plain space U+0020 ONLY)
 *  -> length -> reserved -> allowlist. Edge newlines/tabs/NBSP/BOM are NOT
 *  trimmed — they reject the whole name via the allowlist (no silent repair). */
export function validateSelfName(raw: unknown): SelfNameValidation {
  if (typeof raw !== 'string') return { ok: true, value: '' };
  const name = raw.replace(/^\u0020+|\u0020+$/g, '');
  if (!name) return { ok: true, value: '' };
  if (Array.from(name).length > SELF_NAME_MAX_CODEPOINTS) {
    return { ok: false, error: SELF_NAME_TOO_LONG_HINT };
  }
  if (isReservedOkabeName(name)) {
    return { ok: false, error: RESERVED_OKABE_NAME_HINT };
  }
  if (!NAME_ALLOWED_RE.test(name)) {
    return { ok: false, error: SELF_NAME_INVALID_CHARS_HINT };
  }
  return { ok: true, value: name };
}

export function loadStoredSelfName(): string {
  try {
    const stored = localStorage.getItem(SELF_NAME_STORAGE_KEY) || '';
    const checked = validateSelfName(stored);
    return checked.ok ? checked.value : '';
  } catch {
    return '';
  }
}

export function persistSelfName(name: string): void {
  try {
    if (name) {
      localStorage.setItem(SELF_NAME_STORAGE_KEY, name);
    } else {
      localStorage.removeItem(SELF_NAME_STORAGE_KEY);
    }
  } catch {
    /* ignore quota / private mode */
  }
}

/** Confirm copy when creating a conversation with an explicit mode (memory isolation). */
export function identityModeNewConversationConfirm(mode: IdentityMode): string {
  const label = mode === 'self' ? 'Self' : 'Okabe';
  return (
    `将以 ${label} 模式新建会话。\n` +
    'Self 与 Okabe 的记忆与关系不会合并；开始后不可在本会话内切换模式。'
  );
}

export type SettingsTab = 'basic' | 'connections';

export interface SettingsSavePayload {
  worldline: 'steins_gate' | 'beta';
  apiKey: string;
  webSearchApiKey: string;
  webSearchProvider: WebSearchProviderId;
  systemPrompt: string;
  enableBgm: boolean;
  bgmVolume: number;
  enableSfx: boolean;
  sfxVolume: number;
  identityMode: IdentityMode;
  selfName: string;
  baseUrl: string;
  model: string;
  reasoningEffort: string | null;
}

/** The embedded variant saves only the fields it shows. Connection, search and reasoning values
 *  live elsewhere and change while it stays mounted, so a copy taken here would overwrite them. */
export type EmbeddedSettingsPatch = Partial<Pick<SettingsSavePayload,
  'systemPrompt' | 'identityMode' | 'selfName'>>;

export interface SettingsModalProps {
  isOpen: boolean;
  onClose: () => void;
  /** embedded: render one tab's fields inside the workstation system menu (no overlay, no tab row). */
  variant?: 'modal' | 'embedded';
  /** Controlled tab for the embedded variant. */
  tab?: SettingsTab;
  /** Embedded only: false while the host section is hidden; leaving saves pending text edits. */
  active?: boolean;
  worldline: 'steins_gate' | 'beta';
  /** Gate 7A: durable session id for the Memory Ledger (read-only wiring). */
  sessionId?: string;
  apiKey: string;
  credentialConfigured: boolean;
  credentialStatus?: CredentialStatus;
  webSearchApiKey?: string;
  webSearchConfigured?: boolean;
  webSearchStatus?: CredentialStatus;
  webSearchActiveProvider?: WebSearchProviderId;
  webSearchProviders?: Partial<Record<WebSearchProviderId, WebSearchProviderInfo>>;
  webSearchFallbackNote?: string;
  systemPrompt: string;
  enableBgm: boolean;
  bgmVolume: number;
  enableSfx: boolean;
  sfxVolume: number;
  /** Default for newly created conversations (not the active conversation's mode). */
  identityMode?: IdentityMode;
  /** Slice B: app-level call name for self conversations (empty = unset). */
  selfName?: string;
  providerDisplayName: string;
  providerBaseUrl?: string | null;
  /** The connection's own default model; the session model may belong to another provider. */
  providerDefaultModel?: string | null;
  /** false for local connections that take no key. */
  credentialRequired?: boolean;
  baseUrlConfigurable: boolean;
  modelOptions: ModelCatalogEntry[];
  reasoningEffort: string | null;
  /** Enabled OpenAI-compatible connections for multi-profile management. */
  customProfiles?: Array<{
    id: string;
    display_name: string;
    default_model: string;
    base_url?: string | null;
    enabled?: boolean;
    configured?: boolean;
  }>;
  onCreateCustomProfile?: (input: {
    display_name: string;
    base_url: string;
    default_model: string;
  }) => void | Promise<void>;
  onDisableCustomProfile?: (providerId: string) => void | Promise<void>;
  /** The modal variant submits a full payload; the embedded variant submits an EmbeddedSettingsPatch per change. */
  onSaveSettings: (settings: SettingsSavePayload | EmbeddedSettingsPatch) => void | Promise<void>;
  onSelectWebSearchProvider?: (provider: WebSearchProviderId) => void | Promise<void>;
  onClearWebSearchCredential?: (provider: WebSearchProviderId) => void | Promise<void>;
}

export const SettingsModal: React.FC<SettingsModalProps> = ({
  isOpen,
  active = true,
  identityMode = DEFAULT_IDENTITY_MODE,
  selfName = '',
  onSaveSettings,
}) => {
  const [savedFlash, setSavedFlash] = useState(false);
  const [localIdentityMode, setLocalIdentityMode] = useState<IdentityMode>(() =>
    normalizeIdentityMode(identityMode),
  );
  const [localSelfName, setLocalSelfName] = useState(selfName);
  const [selfNameError, setSelfNameError] = useState<string | null>(null);
  const [saveError, setSaveError] = useState<string | null>(null);
  const wasOpenRef = useRef(false);

  // Initialize local draft state only on the closed→open edge. Parent prop
  // updates while open must not reset unsaved fields.
  useEffect(() => {
    if (!isOpen) {
      wasOpenRef.current = false;
      return;
    }
    if (wasOpenRef.current) {
      return;
    }
    wasOpenRef.current = true;
    setSaveError(null);
    setLocalIdentityMode(normalizeIdentityMode(identityMode));
    setLocalSelfName(selfName);
    setSelfNameError(null);
  }, [isOpen, identityMode, selfName]);

  useEffect(() => {
    setLocalIdentityMode(normalizeIdentityMode(identityMode));
  }, [identityMode]);

  const applyPatch = async (patch: EmbeddedSettingsPatch) => {
    setSaveError(null);
    try {
      await onSaveSettings(patch);
      setSavedFlash(true);
      window.setTimeout(() => setSavedFlash(false), 1800);
    } catch (error) {
      setSaveError(error instanceof Error ? error.message : 'settings_save_failed');
    }
  };

  /** Saves edited text fields; an invalid call name keeps its hint and leaves the saved one alone. */
  const commitText = () => {
    const patch: EmbeddedSettingsPatch = {};
    if (localSelfName !== selfName) {
      const checked = validateSelfName(localSelfName);
      if (!checked.ok) setSelfNameError(checked.error);
      else if (checked.value !== selfName) patch.selfName = checked.value;
    }
    if (Object.keys(patch).length) void applyPatch(patch);
  };

  const commitOnEnter = (event: React.KeyboardEvent<HTMLInputElement>) => {
    if (event.key === 'Enter' && !event.nativeEvent.isComposing && event.keyCode !== 229) commitText();
  };

  // Switching section, closing the menu or unmounting never fires blur, so pending text is saved here.
  const flushRef = useRef(commitText);
  flushRef.current = commitText;
  useEffect(() => {
    const live = isOpen && active;
    return () => { if (live) flushRef.current(); };
  }, [active, isOpen]);

  if (!isOpen) return null;

  return (
    <div className="settings-embedded" data-testid="settings-embedded">
      <main className="tab-panels">
        <section className="tab-panel active" data-testid="settings-panel-basic">
          <div className="setting-field field-full" data-testid="identity-settings">
            <label>新会话默认身份模式</label>
            <div className="identity-mode-options" role="radiogroup" aria-label="新会话默认身份模式">
              <label className="checkbox-label identity-mode-option">
                <input
                  type="radio"
                  name="identity-mode"
                  value="okabe"
                  data-testid="identity-mode-okabe"
                  checked={localIdentityMode === 'okabe'}
                  onChange={() => {
                    setLocalIdentityMode('okabe');
                    void applyPatch({ identityMode: 'okabe' });
                  }}
                  className="salieri-checkbox"
                />
                冈部{DEFAULT_IDENTITY_MODE === 'okabe' && '（默认）'}
              </label>
              <label className="checkbox-label identity-mode-option">
                <input
                  type="radio"
                  name="identity-mode"
                  value="self"
                  data-testid="identity-mode-self"
                  checked={localIdentityMode === 'self'}
                  onChange={() => {
                    setLocalIdentityMode('self');
                    void applyPatch({ identityMode: 'self' });
                  }}
                  className="salieri-checkbox"
                />
                自己{DEFAULT_IDENTITY_MODE === 'self' && '（默认）'}
              </label>
            </div>
            <p className="setting-field-hint" data-testid="identity-memory-scope-hint">
              两种身份的记忆相互独立，更改仅对新建会话生效。
            </p>
          </div>
          <div className="setting-field field-full" data-testid="self-name-settings">
            <label htmlFor="self-name-input">「自己」模式下的称呼</label>
            <input
              id="self-name-input"
              data-testid="self-name-input"
              type="text"
              className="salieri-input"
              value={localSelfName}
              placeholder="留空表示不设置"
              onChange={(e) => {
                setLocalSelfName(e.target.value);
                setSelfNameError(null);
              }}
              onBlur={commitText}
              onKeyDown={commitOnEnter}
            />
            {selfNameError && (
              <p className="settings-save-error self-name-error" role="alert">
                {selfNameError}
              </p>
            )}
          </div>
        </section>
      </main>
      {saveError && (
        <p className="settings-save-error" role="alert">
          {saveError === 'credential_save_failed'
            ? 'API 密钥保存失败，请检查后端连接后重试。'
            : saveError === 'provider_config_save_failed'
              ? '供应商配置保存失败，请检查地址和模型名。'
              : saveError === 'profile_create_failed'
                ? '新建接入失败，请检查地址后重试。'
                : '设置保存失败，请稍后重试。'}
        </p>
      )}
      <div className="modal-footer">
        <span className="settings-saved" role="status">{savedFlash ? '已保存' : ''}</span>
      </div>
    </div>
  );
};
export default SettingsModal;
