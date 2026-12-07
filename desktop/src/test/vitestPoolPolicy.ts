export type ManagedVitestPool = 'vmForks' | 'forks';

export interface ResolvedWorkerConfig {
  maxWorkers?: number | string | null;
  fileParallelism?: boolean;
  watch?: boolean;
  cpuCount: number;
}

export function hasExplicitPoolFlag(argv: readonly string[]): boolean {
  return argv.some((arg) => arg === '--pool' || arg.startsWith('--pool='));
}

function parseVitestPercentageWorkers(raw: string, cpuCount: number): number | null {
  const trimmed = raw.trim();
  if (!/^\d+(?:\.\d+)?%$/.test(trimmed)) return null;
  const pct = Number.parseInt(trimmed, 10);
  if (!Number.isFinite(pct) || pct <= 0) return null;
  return Math.max(1, Math.min(cpuCount, Math.round((pct / 100) * cpuCount)));
}

function parseStrictPositiveInt(raw: string): number | null {
  const trimmed = raw.trim();
  if (!/^\d+$/.test(trimmed)) return null;
  const parsed = Number.parseInt(trimmed, 10);
  return Number.isFinite(parsed) && parsed > 0 ? parsed : null;
}

function isTruthyCiEnv(env: Readonly<Record<string, string | undefined>>): boolean {
  const ci = env.CI?.trim().toLowerCase();
  return Boolean(ci && ci !== 'false' && ci !== '0');
}

/**
 * Conservatively pre-selects Vitest's pool before Vite's `config` hook runs so multi-worker
 * runs keep native `pool: 'vmForks'` (enabling Vitest's `__vitest_vm__` environment and
 * `vmMemoryLimit`), while any single-worker or uncertain invocation falls back to native `forks`.
 *
 * Returns `undefined` when the caller passed an explicit `--pool` CLI flag.
 */
export function selectInitialPool(
  argv: readonly string[],
  env: Readonly<Record<string, string | undefined>>,
  cpuCount: number,
): ManagedVitestPool | undefined {
  if (hasExplicitPoolFlag(argv)) return undefined;
  if (!Number.isFinite(cpuCount) || cpuCount < 1) return 'forks';

  let explicitMaxWorkersRaw: string | null = null;
  let hasRunFlag = false;
  let hasWatchFlag = false;
  let hasNoWatchFlag = false;

  for (let i = 0; i < argv.length; i += 1) {
    const arg = argv[i];
    if (
      arg === '--fileParallelism=false'
      || arg === '--file-parallelism=false'
      || arg === '--no-fileParallelism'
      || arg === '--no-file-parallelism'
      || arg === '--inspect'
      || arg.startsWith('--inspect=')
      || arg === '--inspect-brk'
      || arg.startsWith('--inspect-brk=')
      || arg === '--inspectBrk'
      || arg.startsWith('--inspectBrk=')
    ) {
      return 'forks';
    }
    if (arg === '--maxWorkers' || arg === '--max-workers') {
      const next = argv[i + 1];
      if (next === undefined || next.startsWith('-')) return 'forks';
      explicitMaxWorkersRaw = next;
      i += 1;
    } else if (arg.startsWith('--maxWorkers=')) {
      explicitMaxWorkersRaw = arg.slice('--maxWorkers='.length);
    } else if (arg.startsWith('--max-workers=')) {
      explicitMaxWorkersRaw = arg.slice('--max-workers='.length);
    } else if (arg === 'run' || arg === '--run' || arg === '--run=true') {
      hasRunFlag = true;
    } else if (arg === '--run=false' || arg === '--watch' || arg === '--watch=true' || arg === '-w') {
      hasWatchFlag = true;
    } else if (arg === '--no-watch' || arg === '--watch=false') {
      hasNoWatchFlag = true;
    }
  }

  // Vitest 4.1.10 applies `VITEST_MAX_WORKERS` last in `resolveConfig`, overriding CLI `--maxWorkers`.
  if (env.VITEST_MAX_WORKERS !== undefined && env.VITEST_MAX_WORKERS !== '') {
    const envWorkers = parseStrictPositiveInt(env.VITEST_MAX_WORKERS);
    return envWorkers !== null && envWorkers >= 2 ? 'vmForks' : 'forks';
  }

  if (explicitMaxWorkersRaw !== null) {
    const trimmed = explicitMaxWorkersRaw.trim();
    const workers = trimmed.endsWith('%')
      ? parseVitestPercentageWorkers(trimmed, cpuCount)
      : parseStrictPositiveInt(trimmed);
    return workers !== null && workers >= 2 ? 'vmForks' : 'forks';
  }

  // Conservatively assume watch mode unless run/no-watch/CI is clearly active and `--watch` is not.
  const isProvablyNonWatch = !hasWatchFlag && (hasRunFlag || hasNoWatchFlag || isTruthyCiEnv(env));
  const defaultWorkers = isProvablyNonWatch
    ? Math.max(cpuCount - 1, 1)
    : Math.max(Math.floor(cpuCount / 2), 1);

  return defaultWorkers >= 2 ? 'vmForks' : 'forks';
}

/**
 * Computes Vitest's effective worker count from its already-resolved config.
 * Any missing/invalid/non-parallel state conservatively returns `1`.
 */
export function resolveEffectiveMaxWorkers(input: ResolvedWorkerConfig): number {
  const { maxWorkers, fileParallelism, watch, cpuCount } = input;
  if (fileParallelism === false) return 1;
  if (!Number.isFinite(cpuCount) || cpuCount < 1) return 1;

  if (maxWorkers !== undefined && maxWorkers !== null) {
    if (typeof maxWorkers === 'number') {
      return Number.isFinite(maxWorkers) && maxWorkers > 0 ? Math.floor(maxWorkers) : 1;
    }
    if (typeof maxWorkers === 'string') {
      const trimmed = maxWorkers.trim();
      const parsed = trimmed.endsWith('%')
        ? parseVitestPercentageWorkers(trimmed, cpuCount)
        : parseStrictPositiveInt(trimmed);
      return parsed ?? 1;
    }
    return 1;
  }

  if (watch === false) {
    return Math.max(cpuCount - 1, 1);
  }
  return Math.max(Math.floor(cpuCount / 2), 1);
}

export interface MutableVitestPoolConfig {
  pool?: unknown;
  isolate?: boolean;
  maxWorkers?: number | string;
  fileParallelism?: boolean;
  watch?: boolean;
}

/**
 * Authoritative `configureVitest` safety net: after Vitest resolves CLI flags, percentages,
 * `VITEST_MAX_WORKERS`, watch mode, and `fileParallelism`, downgrade `vmForks` back to isolated
 * native `forks` unless `>= 2` workers are guaranteed.
 */
export function enforceIsolatedSingleWorkerPool(
  configs: {
    projectConfig: MutableVitestPoolConfig;
    vitestConfig: MutableVitestPoolConfig;
  },
  options: {
    hasPoolCliOverride: boolean;
    cpuCount: number;
  },
): boolean {
  if (options.hasPoolCliOverride) return false;
  if (configs.projectConfig.pool !== 'vmForks') return false;

  const effectiveWorkers = resolveEffectiveMaxWorkers({
    maxWorkers: configs.projectConfig.maxWorkers ?? configs.vitestConfig.maxWorkers,
    fileParallelism: configs.projectConfig.fileParallelism ?? configs.vitestConfig.fileParallelism,
    watch: configs.vitestConfig.watch,
    cpuCount: options.cpuCount,
  });

  if (effectiveWorkers >= 2) return false;

  configs.projectConfig.pool = 'forks';
  configs.projectConfig.isolate = true;
  if (configs.vitestConfig.pool === 'vmForks') {
    configs.vitestConfig.pool = 'forks';
    configs.vitestConfig.isolate = true;
  }
  return true;
}
