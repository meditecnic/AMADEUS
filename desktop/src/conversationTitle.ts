export function conversationTitle(title: string, source: unknown): string {
  if (source === 'auto') {
    if (title === 'Default Conversation') return '默认会话';
    if (title === 'New Conversation') return '新会话';
  }
  return title;
}
