import type { LookupMiss } from '../../hooks/amadeusWS/types';

const SAID: Record<string, string> = {
  add_search_key: '这次没能联网：还没有能用的搜索服务。可以在「02 连接 · 联网搜索」里填一个搜索密钥。',
  enable_deepseek_search: '这次没能联网：免费的搜索服务用不了。可以在「02 连接 · 联网搜索」里打开 DeepSeek 搜索（按次计费）。',
};
const FALLBACK = '这次没查成，回复里没有用到网上的内容。';

export function LookupMissNote({ missed }: { missed: LookupMiss[] }) {
  const lines = [...new Set(missed.map((miss) => SAID[miss.reason] ?? FALLBACK))];
  return (
    <div className="ws2-lookup-miss" role="note">
      {lines.map((line) => <p key={line}>{line}</p>)}
    </div>
  );
}
