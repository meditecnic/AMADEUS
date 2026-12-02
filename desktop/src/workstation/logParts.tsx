/*
 * Small pieces of the observation log (styles in log.css).
 */

const ERROR_PREFIX = 'SYSTEM ERROR: ';

/**
 * A failed turn's line. The "SYSTEM ERROR" prefix the socket hook writes is set as a red plate; the colon is kept for
 * screen readers and copy, so the line's text is unchanged.
 */
export function ErrorText({ content }: { content: string }) {
  if (!content.startsWith(ERROR_PREFIX)) return <>{content}</>;
  return (
    <>
      <span className="ws2-err-tag">SYSTEM ERROR</span>
      <span className="ws2-vh">: </span>
      {content.slice(ERROR_PREFIX.length)}
    </>
  );
}
