import { turnErrorText } from './errorCopy';
import { Tip } from './Tip';

/*
 * Small pieces of the observation log (styles in log.css).
 */

const ERROR_PREFIX = 'SYSTEM ERROR: ';

/**
 * A failed turn's line. The socket hook writes it as "SYSTEM ERROR: <the backend's message>"; the line says 出错 in
 * the red plate where a name would stand, then what happened and what to do in words (B05). A technical original
 * (an upstream status, "Server error") stays out of the line, in its hover tip.
 */
export function ErrorText({ content }: { content: string }) {
  if (!content.startsWith(ERROR_PREFIX)) return <>{content}</>;
  const { text, detail } = turnErrorText(content.slice(ERROR_PREFIX.length));
  return (
    <>
      <span className="ws2-err-tag">出错</span>
      <span className="ws2-vh">：</span>
      <Tip label={detail} side="top" align="start"><span className="ws2-err-text">{text}</span></Tip>
    </>
  );
}
