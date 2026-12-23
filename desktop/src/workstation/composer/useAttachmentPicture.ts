import { useEffect, useState } from 'react';
import type { SentAttachment } from '../stage2/types';
import { fetchAttachmentThumbnail } from './attachmentApi';
import { previewOf } from './sentPreviews';

export interface ThumbnailScope {
  conversationId: string;
  sessionId: string;
  worldline: string;
}

/** A sent picture to show: this window's own copy, or else the server's thumbnail. */
export function useAttachmentPicture(item: SentAttachment, scope: ThumbnailScope | undefined): string | null {
  const { conversationId, sessionId, worldline } = scope ?? {};
  const localSrc = previewOf(item);
  const [remoteSrc, setRemoteSrc] = useState<string | null>(null);

  const remoteId = !localSrc && item.thumbnail && item.available !== false ? item.id : undefined;

  useEffect(() => {
    if (!remoteId || !conversationId || !sessionId || !worldline) return undefined;
    const controller = new AbortController();
    let objectUrl: string | null = null;
    void fetchAttachmentThumbnail({
      conversationId,
      attachmentId: remoteId,
      sessionId,
      worldline,
      signal: controller.signal,
    }).then((url) => {
      if (controller.signal.aborted) {
        if (url && typeof URL.revokeObjectURL === 'function') URL.revokeObjectURL(url);
        return;
      }
      objectUrl = url;
      setRemoteSrc(url);
    });
    return () => {
      controller.abort();
      if (objectUrl && typeof URL.revokeObjectURL === 'function') URL.revokeObjectURL(objectUrl);
    };
  }, [remoteId, conversationId, sessionId, worldline]);

  return localSrc ?? remoteSrc;
}
