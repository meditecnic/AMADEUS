import { apiFetch } from '../../apiBase';
import type { CapabilityManifest } from '../capabilities';

/** A sheet too long to be read to its end, and the last row that was read; 0 when none was. */
export interface SheetCut {
  sheet: string;
  row: number;
}

export interface AttachmentRecord {
  id: string;
  kind: 'image' | 'file' | 'paste';
  name: string;
  mime: string;
  size: number;
  pages?: number | null;
  chars?: number;
  cut?: SheetCut[];
  thumbnail: boolean;
  available: boolean;
}

const IMAGE_EXT_MIME: Record<string, string> = {
  png: 'image/png',
  jpg: 'image/jpeg',
  jpeg: 'image/jpeg',
  webp: 'image/webp',
  gif: 'image/gif',
  bmp: 'image/bmp',
};

export const DOCX_MIME = 'application/vnd.openxmlformats-officedocument.wordprocessingml.document';

const XLSX_MIME = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet';

const DOC_EXT_MIME: Record<string, string> = {
  pdf: 'application/pdf',
  pptx: 'application/vnd.openxmlformats-officedocument.presentationml.presentation',
  docx: DOCX_MIME,
  xlsx: XLSX_MIME,
  xlsm: XLSX_MIME,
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
  vue: 'text/plain',
  svelte: 'text/plain',
  astro: 'text/plain',
  dart: 'text/plain',
  tex: 'text/plain',
  bib: 'text/plain',
  rst: 'text/plain',
  org: 'text/plain',
  tsv: 'text/plain',
  srt: 'text/plain',
  vtt: 'text/plain',
  diff: 'text/plain',
  patch: 'text/plain',
  proto: 'text/plain',
  graphql: 'text/plain',
  gradle: 'text/plain',
  cs: 'text/plain',
  fs: 'text/plain',
  scala: 'text/plain',
  groovy: 'text/plain',
  clj: 'text/plain',
  ex: 'text/plain',
  exs: 'text/plain',
  erl: 'text/plain',
  hs: 'text/plain',
  ml: 'text/plain',
  jl: 'text/plain',
  r: 'text/plain',
  pl: 'text/plain',
  m: 'text/plain',
  zig: 'text/plain',
  nim: 'text/plain',
  v: 'text/plain',
  sv: 'text/plain',
  vhd: 'text/plain',
  asm: 'text/plain',
  cmake: 'text/plain',
  mk: 'text/plain',
  tf: 'text/plain',
  properties: 'text/plain',
};

const SUPPORTED_MIMES = new Set([
  ...Object.values(IMAGE_EXT_MIME),
  ...Object.values(DOC_EXT_MIME),
  ...Object.values(TEXT_EXT_MIME),
]);

export const SUPPORTED_FILE_ACCEPT = [
  ...Object.keys(DOC_EXT_MIME).map((ext) => `.${ext}`),
  DOCX_MIME,
  ...Object.keys(TEXT_EXT_MIME).map((ext) => `.${ext}`),
  'text/*',
  ...Object.keys(IMAGE_EXT_MIME).map((ext) => `.${ext}`),
].join(',');

export function isSupportedUploadMime(mime: string | null | undefined): boolean {
  if (!mime) return false;
  return SUPPORTED_MIMES.has(mime.split(';', 1)[0].trim().toLowerCase());
}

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

const REJECTED_UPLOAD_CODES = new Set([
  'unsupported_attachment',
  'invalid_attachment_content',
  'attachment_empty',
  'attachment_encrypted',
  'attachment_no_text',
  'attachment_unknown_encoding',
  'attachment_too_large',
  'attachment_too_many_pages',
  'invalid_attachment_name',
]);

export function isRejectedAttachmentErrorCode(code: string): boolean {
  return REJECTED_UPLOAD_CODES.has(code);
}

const SAVE_AS: ReadonlyArray<readonly [advice: string, extensions: string]> = [
  ['另存为 .xlsx 再传', 'xls xlsb xlt et ett ods numbers'],
  ['另存为 .docx 再传', 'doc dot wps wpt odt rtf pages'],
  ['另存为 .pptx 再传', 'ppt pps pot dps dpt odp key'],
  ['转成 PDF 再传', 'epub mobi azw3 caj ofd xps djvu chm'],
  ['转成 JPG 或 PNG 再传', 'heic heif avif tif tiff svg ico psd ai raw cr2 cr3 nef arw dng'],
  ['先解压，把里面的文件拿出来传', 'zip rar 7z tar gz tgz bz2 xz'],
];

/** What to do about a file that cannot be read. */
export function unsupportedAttachmentCopy(name: string): string {
  const ext = name.slice(name.lastIndexOf('.') + 1).toLowerCase();
  const advice = SAVE_AS.find(([, extensions]) => extensions.split(' ').includes(ext))?.[0];
  return `暂不支持这种文件类型，${advice ?? '能转成 PDF、文本或图片的，转了再传'}。`;
}

const ERROR_COPY: Record<string, string> = {
  attachment_too_large: '文件太大，超过了上传上限。',
  attachment_too_many_pages: '文档页数超过了上限。',
  attachment_empty: '不能附加空文件。',
  attachment_encrypted: '这份文件要密码才能打开，去掉密码再传。',
  attachment_no_text: '里面没有能读出来的文字。要是字都在图片上，另存为 PDF 再传，能看图的模型就能读。',
  attachment_unknown_encoding: '看不出这份文字用的什么编码。用记事本打开，另存为 UTF-8 再传。',
  invalid_attachment_content: '文件损坏，或者后缀名和内容对不上。用原来的软件打开，另存一份再传。',
  invalid_attachment_name: '文件名无效。',
  conversation_busy: '当前对话正忙，请稍后再试。',
  conversation_erasure_pending: '当前对话正在清除，无法添加附件。',
};

export class AttachmentUploadError extends Error {
  code: string;

  constructor(code: string, name: string) {
    super(code === 'unsupported_attachment' ? unsupportedAttachmentCopy(name) : ERROR_COPY[code] || '附件上传失败，请重试。');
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
    throw new AttachmentUploadError(code, params.name);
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
