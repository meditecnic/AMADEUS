import { apiFetch } from '../../apiBase';

export interface AttachmentRecord {
  id: string;
  kind: 'image' | 'file' | 'paste';
  name: string;
  mime: string;
  size: number;
  pages?: number | null;
  chars?: number;
  thumbnail: boolean;
  available: boolean;
}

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
  model_supports: {
    image_input: boolean | null;
    pdf_input: boolean | null;
    source: 'models_dev' | 'unknown';
  };
  capabilities: {
    vision: CapabilityEntry;
    ocr: CapabilityEntry;
    web_search: CapabilityEntry;
    web_fetch: CapabilityEntry;
    voice_input: CapabilityEntry;
    sheets: CapabilityEntry;
  };
}

const IMAGE_EXT_MIME: Record<string, string> = {
  png: 'image/png',
  jpg: 'image/jpeg',
  jpeg: 'image/jpeg',
  webp: 'image/webp',
};

const DOC_EXT_MIME: Record<string, string> = {
  pdf: 'application/pdf',
  doc: 'application/msword',
  docx: 'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
  ppt: 'application/vnd.ms-powerpoint',
  pptx: 'application/vnd.openxmlformats-officedocument.presentationml.presentation',
};

const TEXT_EXT_MIME: Record<string, string> = {
  txt: 'text/plain',
  md: 'text/markdown',
  markdown: 'text/markdown',
  csv: 'text/csv',
  json: 'application/json',
  py: 'text/plain',
  ts: 'text/plain',
  tsx: 'text/plain',
  js: 'text/plain',
  jsx: 'text/plain',
  mjs: 'text/plain',
  cjs: 'text/plain',
  css: 'text/plain',
  scss: 'text/plain',
  html: 'text/plain',
  htm: 'text/plain',
  xml: 'text/plain',
  yaml: 'text/plain',
  yml: 'text/plain',
  toml: 'text/plain',
  sql: 'text/plain',
  sh: 'text/plain',
  bash: 'text/plain',
  zsh: 'text/plain',
  ps1: 'text/plain',
  bat: 'text/plain',
  rs: 'text/plain',
  go: 'text/plain',
  c: 'text/plain',
  cc: 'text/plain',
  cpp: 'text/plain',
  h: 'text/plain',
  hpp: 'text/plain',
  java: 'text/plain',
  kt: 'text/plain',
  swift: 'text/plain',
  rb: 'text/plain',
  php: 'text/plain',
  lua: 'text/plain',
  ini: 'text/plain',
  conf: 'text/plain',
  cfg: 'text/plain',
  log: 'text/plain',
};

const SUPPORTED_MIMES = new Set([
  ...Object.values(IMAGE_EXT_MIME),
  ...Object.values(DOC_EXT_MIME),
  ...Object.values(TEXT_EXT_MIME),
]);

export function resolveUploadMime(file: Pick<File, 'name' | 'type'>): string {
  const rawType = (file.type || '').split(';', 1)[0].trim().toLowerCase();
  if (SUPPORTED_MIMES.has(rawType)) return rawType;
  const dot = file.name.lastIndexOf('.');
  const ext = dot > 0 && dot < file.name.length - 1 ? file.name.slice(dot + 1).toLowerCase() : '';
  if (ext && IMAGE_EXT_MIME[ext]) return IMAGE_EXT_MIME[ext];
  if (ext && DOC_EXT_MIME[ext]) return DOC_EXT_MIME[ext];
  if (ext && TEXT_EXT_MIME[ext]) return TEXT_EXT_MIME[ext];
  if (rawType.startsWith('text/')) return 'text/plain';
  return rawType || 'application/octet-stream';
}

const ERROR_COPY: Record<string, string> = {
  attachment_too_large: '文件太大，超过了上传上限。',
  attachment_too_many_pages: '文档页数超过了上限。',
  unsupported_attachment: '暂不支持这种文件类型。',
  attachment_empty: '不能附加空文件。',
  invalid_attachment_content: '文件内容损坏或格式不匹配。',
  invalid_attachment_name: '文件名无效。',
  conversation_busy: '当前对话正忙，请稍后再试。',
  conversation_erasure_pending: '当前对话正在清除，无法添加附件。',
};

export class AttachmentUploadError extends Error {
  code: string;

  constructor(code: string, message?: string) {
    super(message || ERROR_COPY[code] || '附件上传失败，请重试。');
    this.code = code;
  }
}

export async function uploadAttachment(params: {
  conversationId: string;
  sessionId: string;
  worldline: string;
  name: string;
  kind?: 'file' | 'paste';
  mime: string;
  body: Blob | string;
}): Promise<AttachmentRecord> {
  const query = new URLSearchParams({
    session_id: params.sessionId,
    worldline: params.worldline,
    name: params.name,
  });
  if (params.kind) query.set('kind', params.kind);
  const response = await apiFetch(
    `/api/conversations/${encodeURIComponent(params.conversationId)}/attachments?${query.toString()}`,
    {
      method: 'POST',
      headers: { 'Content-Type': params.mime },
      body: params.body,
    },
  );
  if (!response.ok) {
    let code = `http_${response.status}`;
    try {
      const payload = await response.json() as { detail?: { code?: string } };
      if (payload?.detail?.code) code = payload.detail.code;
    } catch {}
    throw new AttachmentUploadError(code);
  }
  return await response.json() as AttachmentRecord;
}

export async function deleteAttachment(params: {
  conversationId: string;
  attachmentId: string;
  sessionId: string;
  worldline: string;
}): Promise<void> {
  const query = new URLSearchParams({
    session_id: params.sessionId,
    worldline: params.worldline,
  });
  await apiFetch(
    `/api/conversations/${encodeURIComponent(params.conversationId)}/attachments/${encodeURIComponent(params.attachmentId)}?${query.toString()}`,
    { method: 'DELETE' },
  ).catch(() => undefined);
}

export async function fetchAttachmentThumbnail(params: {
  conversationId: string;
  attachmentId: string;
  sessionId: string;
  worldline: string;
  signal?: AbortSignal;
}): Promise<string | null> {
  if (typeof URL.createObjectURL !== 'function') return null;
  const query = new URLSearchParams({
    session_id: params.sessionId,
    worldline: params.worldline,
  });
  try {
    const response = await apiFetch(
      `/api/conversations/${encodeURIComponent(params.conversationId)}/attachments/${encodeURIComponent(params.attachmentId)}/thumbnail?${query.toString()}`,
      { signal: params.signal },
    );
    if (!response.ok) return null;
    const blob = await response.blob();
    if (!blob || !blob.size) return null;
    return URL.createObjectURL(blob);
  } catch {
    return null;
  }
}

export async function fetchCapabilities(
  providerId: string,
  model: string,
  signal?: AbortSignal,
): Promise<CapabilityManifest | null> {
  if (!providerId || !model) return null;
  const query = new URLSearchParams({ provider_id: providerId, model });
  try {
    const response = await apiFetch(`/api/capabilities?${query.toString()}`, { signal });
    if (!response.ok) return null;
    const data = await response.json() as Partial<CapabilityManifest> | null;
    if (!data?.capabilities?.vision || !data?.model_supports) return null;
    return data as CapabilityManifest;
  } catch {
    return null;
  }
}
