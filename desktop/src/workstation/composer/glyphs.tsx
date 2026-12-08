/** Capability marks, drawn as the sheet draws: an eye for images, a meridian globe for look-ups, two meshed teeth for
 *  thinking. Engraved when the model has it, a ghost of the outline when it does not. Decorative: the controls they sit
 *  beside say the same in words. */
export function AbilityGlyph({ kind, on }: { kind: 'vision' | 'web' | 'thinking'; on: boolean }) {
  return (
    <svg className={`ws2-ability is-${kind}${on ? ' is-on' : ''}`} viewBox="0 0 14 14" aria-hidden="true" focusable="false">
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
