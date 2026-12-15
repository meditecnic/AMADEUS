/** Capability marks, drawn as the sheet draws: an eye for images, a meridian globe for look-ups, two meshed teeth for
 *  thinking. Engraved when the model has it, a ghost of the outline when it does not. Decorative: the controls they sit
 *  beside say the same in words. */
export type AbilityGlyphKind = 'vision' | 'web' | 'thinking' | 'file' | 'link' | 'mic' | 'sheet';

export function AbilityGlyph({ kind, on, className }: { kind: AbilityGlyphKind; on: boolean; className?: string }) {
  return (
    <svg className={`ws2-ability is-${kind}${on ? ' is-on' : ''}${className ? ` ${className}` : ''}`} viewBox="0 0 14 14" aria-hidden="true" focusable="false">
      {kind === 'file' && <path d="M3.5 1.5h4.6L10.5 4v8.5h-7ZM8 1.5V4h2.5M5.2 7h3.6M5.2 9.2h3.6" />}
      {kind === 'link' && <path d="M6 8.2 8.2 6M5.2 6.4 3.9 7.7a1.9 1.9 0 0 0 2.7 2.7l1.3-1.3M8.8 7.6l1.3-1.3a1.9 1.9 0 0 0-2.7-2.7L6.1 4.9" />}
      {kind === 'mic' && <path d="M5.4 2.6a1.6 1.6 0 0 1 3.2 0v4a1.6 1.6 0 0 1-3.2 0ZM3.4 6.4a3.6 3.6 0 0 0 7.2 0M7 10v2.2" />}
      {kind === 'sheet' && <path d="M2.2 2.5h9.6v9H2.2ZM2.2 5.5h9.6M5.6 5.5v6" />}
      {kind === 'vision' && (
        <>
          <path d="M1.2 7C2.8 4.3 4.8 3 7 3s4.2 1.3 5.8 4C11.2 9.7 9.2 11 7 11S2.8 9.7 1.2 7Z" />
          <circle cx="7" cy="7" r="1.7" />
        </>
      )}
      {kind === 'web' && (
        <>
          <circle cx="7" cy="7" r="5.4" />
          <ellipse cx="7" cy="7" rx="2.3" ry="5.4" />
          <path d="M1.8 5.2h10.4M1.8 8.8h10.4" />
        </>
      )}
      {kind === 'thinking' && (
        <>
          <circle cx="5" cy="7" r="3" />
          <circle cx="10.2" cy="7" r="2" />
          <path d="M5 4V3M5 11v-1M2 7H1M10.2 5V4.2M10.2 9.8V9" />
        </>
      )}
    </svg>
  );
}
