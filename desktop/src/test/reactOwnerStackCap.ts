const CAP_MARKER = Symbol.for('amadeus.test.reactOwnerStackCap');
const OWNER_STACK_CAP = 1e9;
const INTERNALS_KEY = '__CLIENT_INTERNALS_DO_NOT_USE_OR_WARN_USERS_THEY_CANNOT_UPGRADE';
const COUNTER_KEY = 'recentlyCreatedOwnerStacks';

type TaggedGetter = (() => number) & { [CAP_MARKER]?: true };

export interface JsxDevModuleLike {
  jsxDEV: (
    type: unknown,
    config: Record<string, unknown>,
    maybeKey?: unknown,
    isStaticChildren?: boolean,
  ) => unknown;
}

function upgradeError(reason: string): Error {
  return new Error(
    `[test/setup] React owner-stack fast-path contract failed (${reason}). `
    + 'React or Vitest was likely upgraded and changed internal owner-stack tracking; '
    + 'update desktop/src/test/reactOwnerStackCap.ts and desktop/src/test/setup.ts instead of silently losing the speedup.',
  );
}

/**
 * Reports React's development owner-stack budget as spent so React reuses its shared
 * unknown-owner stack instead of capturing a new `Error` for every JSX element.
 *
 * Fails loudly at test startup if React's internals shape changes OR if `jsxDEV` no longer
 * observes this counter to skip per-element stack allocation.
 */
export function installReactOwnerStackCap(
  reactModule: Record<string, unknown>,
  jsxDevModule: JsxDevModuleLike,
): void {
  const internals = reactModule[INTERNALS_KEY];
  if (!internals || typeof internals !== 'object') {
    throw upgradeError(`React.${INTERNALS_KEY} is missing or not an object`);
  }

  const descriptor = Object.getOwnPropertyDescriptor(internals, COUNTER_KEY);
  if (!descriptor) {
    throw upgradeError(`React.${INTERNALS_KEY}.${COUNTER_KEY} is missing`);
  }

  const existingGetter = descriptor.get as TaggedGetter | undefined;
  if (existingGetter?.[CAP_MARKER]) {
    return;
  }

  if (!descriptor.configurable) {
    throw upgradeError(`React.${INTERNALS_KEY}.${COUNTER_KEY} is not configurable`);
  }
  if (!('value' in descriptor) || typeof descriptor.value !== 'number') {
    throw upgradeError(
      `React.${INTERNALS_KEY}.${COUNTER_KEY} expected a numeric data property, got ${typeof descriptor.value}`,
    );
  }

  let reads = 0;
  const getter: TaggedGetter = () => {
    reads += 1;
    return OWNER_STACK_CAP;
  };
  getter[CAP_MARKER] = true;

  Object.defineProperty(internals, COUNTER_KEY, {
    configurable: true,
    enumerable: descriptor.enumerable ?? true,
    get: getter,
    set: () => {},
  });

  // Live probe: prove React's jsxDEV both reads the counter and reuses the shared debug stack.
  try {
    if (typeof jsxDevModule?.jsxDEV !== 'function') {
      throw upgradeError('react/jsx-dev-runtime.jsxDEV is not a function');
    }
    const first = jsxDevModule.jsxDEV('div', {}, undefined, false) as Record<string, unknown> | null;
    const second = jsxDevModule.jsxDEV('div', {}, undefined, false) as Record<string, unknown> | null;
    if (reads < 2) {
      throw upgradeError(
        `jsxDEV did not read ${COUNTER_KEY} (observed ${reads} reads across 2 elements)`,
      );
    }
    if (
      !first || !second
      || !('_debugStack' in first) || !('_debugStack' in second)
      || !Object.is(first._debugStack, second._debugStack)
    ) {
      throw upgradeError(
        `jsxDEV still allocated distinct _debugStack objects after setting ${COUNTER_KEY}=${OWNER_STACK_CAP}`,
      );
    }
  } catch (error) {
    Object.defineProperty(internals, COUNTER_KEY, descriptor);
    throw error;
  }
}
