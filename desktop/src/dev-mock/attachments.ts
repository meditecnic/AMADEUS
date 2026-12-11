import type { AssetPackRequestMeta } from './assetPackMock';
import type { Reply } from './data';

export type MockAttachment = {
  id: string;
  kind: 'image' | 'file' | 'paste';
  name: string;
  mime: string;
  size: number;
  pages?: number | null;
  chars?: number;
  thumbnail: boolean;
  available: boolean;
};

const IMAGE_TYPES = new Set(['image/png', 'image/jpeg', 'image/webp']);
const TEXT_TYPES = new Set(['text/plain', 'text/markdown']);
export const ATTACHMENT_TYPES = new Set([...IMAGE_TYPES, ...TEXT_TYPES, 'application/pdf']);
const TINY_WEBP = Uint8Array.from(atob('UklGRhoAAABXRUJQVlA4TA0AAAAvAAAAEAcQERGIiP4HAA=='), (c) => c.charCodeAt(0));
const PATH = /^\/api\/conversations\/([^/]+)\/attachments(?:\/([^/]+)(\/thumbnail)?)?$/;

const fail = (status: number, code: string): Reply => ({ status, body: { detail: { code } } });

let sequence = 0;

export function handleAttachments(
  path: string,
  method: string,
  url: URL,
  rows: { id: string }[],
  store: { attachments: Map<string, MockAttachment[]>; busyConversations: Set<string> },
  meta?: AssetPackRequestMeta,
): Reply | null {
  const match = PATH.exec(path);
  if (!match) return null;
  const [, conversationId, attachmentId, thumbnail] = match;
  if (!rows.some((row) => row.id === conversationId)) return fail(404, 'conversation_not_found');
  const list = store.attachments.get(conversationId) ?? [];
  store.attachments.set(conversationId, list);
  if (!attachmentId) {
    if (method !== 'POST') return fail(405, 'method_not_allowed');
    if (store.busyConversations.has(conversationId)) return fail(409, 'conversation_busy');
    const mime = meta?.contentType ?? '';
    if (!ATTACHMENT_TYPES.has(mime)) return fail(415, 'unsupported_attachment');
    const name = url.searchParams.get('name') ?? '';
    if (!name.trim()) return fail(422, 'invalid_attachment_name');
    const bytes = meta?.rawBody ?? new Uint8Array();
    const text = TEXT_TYPES.has(mime) ? new TextDecoder().decode(bytes) : null;
    const attachment: MockAttachment = {
      id: `att-${++sequence}`,
      kind: IMAGE_TYPES.has(mime) ? 'image' : 'file',
      name,
      mime,
      size: bytes.byteLength,
      ...(mime === 'application/pdf' ? { pages: null } : {}),
      ...(text !== null ? { chars: [...text].length } : {}),
      thumbnail: IMAGE_TYPES.has(mime),
      available: true,
    };
    list.push(attachment);
    return { status: 201, body: attachment };
  }
  const index = list.findIndex((row) => row.id === attachmentId);
  if (thumbnail) {
    if (method !== 'GET') return fail(405, 'method_not_allowed');
    const row = list[index];
    if (!row || !row.thumbnail || !row.available) return fail(404, 'attachment_missing');
    return { status: 200, body: null, raw: TINY_WEBP, headers: { 'Content-Type': 'image/webp' } };
  }
  if (method !== 'DELETE') return fail(405, 'method_not_allowed');
  if (index < 0) return fail(404, 'attachment_not_found');
  if (store.busyConversations.has(conversationId)) return fail(409, 'conversation_busy');
  list.splice(index, 1);
  return { status: 204, body: null };
}
