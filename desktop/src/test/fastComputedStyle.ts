const ORIGINAL_GCS = Symbol.for('amadeus.test.originalGetComputedStyle');

// Exact UA display/visibility defaults from jsdom's default-stylesheet.css when no author stylesheets exist.
const UA_HIDDEN_TAGS = new Set([
  'area', 'base', 'basefont', 'datalist', 'head', 'link', 'meta',
  'noembed', 'noframes', 'param', 'rp', 'script', 'style', 'template', 'title',
]);

const UA_DISPLAY_BY_TAG: Record<string, string> = {
  html: 'block', body: 'block',
  address: 'block', blockquote: 'block', center: 'block', dialog: 'block', div: 'block',
  figure: 'block', figcaption: 'block', footer: 'block', form: 'block',
  header: 'block', hr: 'block', legend: 'block', listing: 'block', main: 'block',
  p: 'block', plaintext: 'block', pre: 'block', search: 'block', xmp: 'block',
  article: 'block', aside: 'block', h1: 'block', h2: 'block', h3: 'block', h4: 'block',
  h5: 'block', h6: 'block', hgroup: 'block', nav: 'block', section: 'block',
  dir: 'block', dd: 'block', dl: 'block', dt: 'block', menu: 'block', ol: 'block', ul: 'block',
  fieldset: 'block', details: 'block', summary: 'block',
  li: 'list-item',
  input: 'inline-block', button: 'inline-block', marquee: 'inline-block',
  table: 'table', caption: 'table-caption', colgroup: 'table-column-group',
  col: 'table-column', thead: 'table-header-group', tbody: 'table-row-group',
  tfoot: 'table-footer-group', tr: 'table-row', td: 'table-cell', th: 'table-cell',
  slot: 'contents', ruby: 'ruby', rt: 'ruby-text',
};

const COLLAPSE_TABLE_TAGS = new Set(['colgroup', 'col', 'thead', 'tbody', 'tfoot', 'tr']);
const CSS_WIDE_KEYWORDS = new Set(['inherit', 'initial', 'unset', 'revert', 'revert-layer']);

type OriginalGcsFn = typeof window.getComputedStyle;
type PatchedWindow = Window & { [ORIGINAL_GCS]?: OriginalGcsFn; Element: typeof Element };

function isDetailsFirstSummary(el: Element): boolean {
  const parent = el.parentElement;
  if (!parent || parent.localName !== 'details') return false;
  for (let child = parent.firstElementChild; child; child = child.nextElementSibling) {
    if (child.localName === 'summary') return child === el;
  }
  return false;
}

function fastDisplay(el: Element, fallback: () => CSSStyleDeclaration): string {
  const tag = el.localName;
  const inlineStyle = (el as HTMLElement).style;
  const inlineDisplay = inlineStyle?.display;

  // UA `!important` rules in jsdom's default-stylesheet.css (input[type=hidden i], noscript).
  if (tag === 'input' && (el.getAttribute('type') ?? '').toLowerCase() === 'hidden') {
    return 'none';
  }
  if (tag === 'noscript') {
    return fallback().display;
  }

  if (inlineDisplay) {
    if (CSS_WIDE_KEYWORDS.has(inlineDisplay)) {
      return fallback().display;
    }
    return inlineDisplay;
  }

  if (el.hasAttribute('popover')) {
    return fallback().display;
  }

  if (UA_HIDDEN_TAGS.has(tag)) {
    return 'none';
  }

  if (el.hasAttribute('hidden')) {
    if (tag === 'embed') return 'inline';
    const hiddenAttr = (el.getAttribute('hidden') ?? '').toLowerCase();
    if (hiddenAttr !== 'until-found') return 'none';
  }

  if (tag === 'dialog' && !el.hasAttribute('open')) {
    return 'none';
  }

  if (tag === 'summary' && isDetailsFirstSummary(el)) {
    return 'list-item';
  }

  return UA_DISPLAY_BY_TAG[tag] ?? 'inline';
}

function fastVisibility(el: Element, fallback: () => CSSStyleDeclaration): string {
  let cur: Element | null = el;
  while (cur) {
    const inlineVis = (cur as HTMLElement).style?.visibility;
    if (inlineVis) {
      if (inlineVis === 'visible' || inlineVis === 'hidden' || inlineVis === 'collapse') {
        return inlineVis;
      }
      if (inlineVis !== 'inherit') {
        return fallback().visibility;
      }
    } else if (COLLAPSE_TABLE_TAGS.has(cur.localName) && cur.hasAttribute('hidden')) {
      return 'collapse';
    }
    cur = cur.parentElement;
  }
  return 'visible';
}

export function getOriginalComputedStyle(win: Window): OriginalGcsFn {
  return (win as PatchedWindow)[ORIGINAL_GCS] ?? win.getComputedStyle.bind(win);
}

/**
 * jsdom v29 recomputes all ~150 UA stylesheet rules via `@asamuzakjp/dom-selector` on every
 * `getComputedStyle(el)` call, and walks every ancestor recursively for inherited `visibility`.
 * `@testing-library/dom` (`*ByRole`) and `dom-accessibility-api` only inspect `.display` and
 * `.visibility` during accessible-name and visibility checks.
 *
 * When the document has zero author stylesheets and no pseudo-element is requested, resolve
 * `display` and `visibility` directly from jsdom's UA defaults + inline styles, lazily
 * delegating every other property (or any `<style>`-backed document) to jsdom's real implementation.
 */
export function installFastComputedStyle(win: Window): void {
  const patched = win as PatchedWindow;
  if (patched[ORIGINAL_GCS]) return;

  const original = win.getComputedStyle.bind(win);
  patched[ORIGINAL_GCS] = original;

  const fastGetComputedStyle: OriginalGcsFn = (el: Element, pseudoElt?: string | null) => {
    const doc = el?.ownerDocument;
    if (pseudoElt || !doc || doc.styleSheets.length > 0 || !(el instanceof patched.Element)) {
      return original(el, pseudoElt);
    }

    let full: CSSStyleDeclaration | null = null;
    const getFull = () => (full ??= original(el));

    return new Proxy({} as CSSStyleDeclaration, {
      get(_target, prop) {
        if (prop === 'display') return fastDisplay(el, getFull);
        if (prop === 'visibility') return fastVisibility(el, getFull);
        if (prop === 'getPropertyValue') {
          return (name: string) => {
            if (name === 'display') return fastDisplay(el, getFull);
            if (name === 'visibility') return fastVisibility(el, getFull);
            return getFull().getPropertyValue(name);
          };
        }
        const real = getFull();
        const value = Reflect.get(real, prop, real);
        return typeof value === 'function' ? value.bind(real) : value;
      },
      has(_target, prop) {
        if (prop === 'display' || prop === 'visibility' || prop === 'getPropertyValue') return true;
        return Reflect.has(getFull(), prop);
      },
      ownKeys() {
        return Reflect.ownKeys(getFull());
      },
      getOwnPropertyDescriptor(_target, prop) {
        return Reflect.getOwnPropertyDescriptor(getFull(), prop);
      },
    });
  };

  Object.defineProperty(win, 'getComputedStyle', {
    configurable: true,
    writable: true,
    value: fastGetComputedStyle,
  });
}
