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

export type StoredMockAttachment = MockAttachment & {
  messageId?: number;
};

const IMAGE_TYPES = new Set(['image/png', 'image/jpeg', 'image/webp']);
const OCR_TYPES = new Set([
  'application/pdf',
  'application/vnd.openxmlformats-officedocument.presentationml.presentation',
]);
const LOCAL_DOC_TYPES = new Set([
  'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
]);
const TEXT_TYPES = new Set(['text/plain', 'text/markdown', 'text/csv', 'application/json']);
export const ATTACHMENT_TYPES = new Set([...IMAGE_TYPES, ...TEXT_TYPES, ...LOCAL_DOC_TYPES, ...OCR_TYPES]);

const MAX_BYTES = 20 * 1024 * 1024;
const MAX_TEXT_BYTES = 2 * 1024 * 1024;
const TINY_WEBP = Uint8Array.from(atob('UklGRhoAAABXRUJQVlA4TA0AAAAvAAAAEAcQERGIiP4HAA=='), (c) => c.charCodeAt(0));
const PATH = /^\/api\/conversations\/([^/]+)\/attachments(?:\/([^/]+)(\/thumbnail)?)?$/;

const fail = (status: number, code: string): Reply => ({ status, body: { detail: { code } } });

let sequence = 0;

export function toPublicAttachment(row: StoredMockAttachment): MockAttachment {
  const { messageId: _messageId, ...pub } = row;
  return pub;
}

export function bindMockAttachments(
  store: { attachments: Map<string, StoredMockAttachment[]> },
  conversationId: string,
  attachmentIds: readonly string[],
  messageId: number,
): MockAttachment[] {
  const list = store.attachments.get(conversationId) ?? [];
  const bound: MockAttachment[] = [];
  for (const id of attachmentIds) {
    const row = list.find((item) => item.id === id && item.messageId === undefined);
    if (!row) continue;
    row.messageId = messageId;
    bound.push(toPublicAttachment(row));
  }
  return bound;
}

export function eraseMockAttachments(
  store: { attachments: Map<string, StoredMockAttachment[]> },
  conversationId: string,
  removedMessageIds?: ReadonlySet<number>,
): void {
  if (!removedMessageIds) {
    store.attachments.delete(conversationId);
    return;
  }
  const list = store.attachments.get(conversationId);
  if (!list) return;
  store.attachments.set(
    conversationId,
    list.filter((item) => item.messageId === undefined || !removedMessageIds.has(item.messageId)),
  );
}

export function handleAttachments(
  path: string,
  method: string,
  url: URL,
  rows: { id: string }[],
  store: { attachments: Map<string, StoredMockAttachment[]>; busyConversations: Set<string> },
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
    const mime = (meta?.contentType ?? '').split(';', 1)[0].trim().toLowerCase();
    if (!ATTACHMENT_TYPES.has(mime)) return fail(415, 'unsupported_attachment');
    const name = url.searchParams.get('name') ?? '';
    if (!name.trim()) return fail(422, 'invalid_attachment_name');
    const bytes = meta?.rawBody ?? new Uint8Array();
    if (!bytes.byteLength) return fail(422, 'attachment_empty');
    const limit = TEXT_TYPES.has(mime) ? MAX_TEXT_BYTES : MAX_BYTES;
    if (bytes.byteLength > limit) return fail(413, 'attachment_too_large');
    const queryKind = url.searchParams.get('kind');
    const text = TEXT_TYPES.has(mime) ? new TextDecoder().decode(bytes) : null;
    const docxChars = LOCAL_DOC_TYPES.has(mime) ? Math.max(1, bytes.byteLength) : null;
    const attachment: StoredMockAttachment = {
      id: `att-${++sequence}`,
      kind: IMAGE_TYPES.has(mime) ? 'image' : (TEXT_TYPES.has(mime) && queryKind === 'paste' ? 'paste' : 'file'),
      name,
      mime,
      size: bytes.byteLength,
      ...(mime === 'application/pdf' ? { pages: null } : {}),
      ...(text !== null ? { chars: [...text].length } : (docxChars !== null ? { chars: docxChars } : {})),
      thumbnail: IMAGE_TYPES.has(mime),
      available: true,
    };
    list.push(attachment);
    return { status: 201, body: toPublicAttachment(attachment) };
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
  if (list[index].messageId !== undefined) return fail(409, 'attachment_already_sent');
  list.splice(index, 1);
  return { status: 204, body: null };
}
