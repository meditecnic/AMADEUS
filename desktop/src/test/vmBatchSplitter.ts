export interface WorkerBatchRequest {
  __vitest_worker_request__: true;
  type: 'run' | 'collect';
  context: {
    files: unknown[];
    [key: string]: unknown;
  };
  [key: string]: unknown;
}

export interface WorkerFinishedResponse {
  __vitest_worker_response__: true;
  type: 'testfileFinished';
  error?: unknown;
  [key: string]: unknown;
}

export function isMultiFileBatchRequest(message: unknown): message is WorkerBatchRequest {
  if (!message || typeof message !== 'object') return false;
  const req = message as Partial<WorkerBatchRequest>;
  return req.__vitest_worker_request__ === true
    && (req.type === 'run' || req.type === 'collect')
    && Array.isArray(req.context?.files)
    && req.context.files.length > 1;
}

export function isStopRequest(message: unknown): boolean {
  if (!message || typeof message !== 'object') return false;
  const req = message as { __vitest_worker_request__?: unknown; type?: unknown };
  return req.__vitest_worker_request__ === true && req.type === 'stop';
}

export function isTestfileFinished(message: unknown): message is WorkerFinishedResponse {
  if (!message || typeof message !== 'object') return false;
  const res = message as Partial<WorkerFinishedResponse>;
  return res.__vitest_worker_response__ === true && res.type === 'testfileFinished';
}

/**
 * Splits Vitest's single-worker multi-file VM batch requests into one-file-per-request
 * messages so every test file runs in a fresh jsdom VM context while reusing the worker process.
 */
export class VmBatchSplitter {
  private batch: {
    template: WorkerBatchRequest;
    remaining: unknown[];
    firstError?: unknown;
  } | null = null;

  constructor(
    private readonly forwardSend: (message: unknown) => void,
    private readonly emitResponse: (message: unknown) => void,
  ) {}

  send(message: unknown): void {
    if (isMultiFileBatchRequest(message)) {
      const [first, ...rest] = message.context.files;
      this.batch = { template: message, remaining: rest };
      this.forwardSend({
        ...message,
        context: { ...message.context, files: [first] },
      });
      return;
    }
    if (isStopRequest(message)) {
      this.batch = null;
    }
    this.forwardSend(message);
  }

  receive(raw: unknown): void {
    if (this.batch && isTestfileFinished(raw)) {
      if (raw.error !== undefined && this.batch.firstError === undefined) {
        this.batch.firstError = raw.error;
      }
      if (this.batch.remaining.length > 0) {
        const nextFile = this.batch.remaining.shift()!;
        this.forwardSend({
          ...this.batch.template,
          context: { ...this.batch.template.context, files: [nextFile] },
        });
        return;
      }
      const firstError = this.batch.firstError;
      this.batch = null;
      const finalResponse = firstError !== undefined && raw.error === undefined
        ? { ...raw, error: firstError }
        : raw;
      this.emitResponse(finalResponse);
      return;
    }
    this.emitResponse(raw);
  }

  reset(): void {
    this.batch = null;
  }
}

/**
 * Returns true when Vitest's `groupSpecs()` will run with `maxWorkers === 1` and therefore
 * pack multiple test files into a single non-isolated VM batch request unless split.
 */
export function isSingleWorkerInvocation(
  argv: readonly string[],
  env: Readonly<Record<string, string | undefined>>,
  cpuCount: number,
): boolean {
  let explicitMaxWorkers: number | null = null;
  for (let i = 0; i < argv.length; i += 1) {
    const arg = argv[i];
    if (
      arg === '--fileParallelism=false'
      || arg === '--file-parallelism=false'
      || arg === '--no-fileParallelism'
      || arg === '--no-file-parallelism'
    ) {
      return true;
    }
    if (arg === '--maxWorkers' || arg === '--max-workers') {
      const next = argv[i + 1];
      if (next !== undefined) explicitMaxWorkers = Number.parseInt(next, 10);
    } else if (arg.startsWith('--maxWorkers=')) {
      explicitMaxWorkers = Number.parseInt(arg.slice('--maxWorkers='.length), 10);
    } else if (arg.startsWith('--max-workers=')) {
      explicitMaxWorkers = Number.parseInt(arg.slice('--max-workers='.length), 10);
    }
  }
  if (explicitMaxWorkers !== null && !Number.isNaN(explicitMaxWorkers)) {
    return explicitMaxWorkers <= 1;
  }
  if (env.VITEST_MAX_WORKERS) {
    const parsed = Number.parseInt(env.VITEST_MAX_WORKERS, 10);
    if (!Number.isNaN(parsed)) return parsed <= 1;
  }
  // Vitest's default `resolveMaxWorkers` is `Math.max(availableParallelism() - 1, 1)` (or `floor(cpus/2)` in watch).
  return cpuCount <= 2;
}
