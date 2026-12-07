import { VmForksPoolWorker, type PoolOptions, type PoolRunnerInitializer, type WorkerRequest } from 'vitest/node';
import { VmBatchSplitter } from './src/test/vmBatchSplitter';

/**
 * Vitest 4.1.10 forces `isolate = false` for `vmForks`/`vmThreads` so workers are reused,
 * but `groupSpecs()` then packs all test files into one `run` request whenever `maxWorkers === 1`
 * (or `fileParallelism === false`), causing `runVmTests` to run every file in a single shared
 * VM context and leak `vi.mock()` registries across files.
 *
 * Wrapping `VmForksPoolWorker` with `VmBatchSplitter` preserves worker process reuse while
 * guaranteeing a fresh jsdom VM context and module graph for every file at any worker count
 * on both Linux and Windows.
 */
export class IsolatedVmForksWorker extends VmForksPoolWorker {
  override readonly name = 'isolatedVmForks' as unknown as 'vmForks';
  private messageListeners = new Set<(message: unknown) => void>();
  private readonly splitter = new VmBatchSplitter(
    (msg) => super.send(msg as WorkerRequest),
    (res) => {
      for (const listener of [...this.messageListeners]) {
        listener(res);
      }
    },
  );
  private readonly onWorkerMessage = (raw: unknown) => {
    this.splitter.receive(raw);
  };
  private readonly onWorkerError = () => {
    this.splitter.reset();
  };

  override async start(): Promise<void> {
    await super.start();
    super.on('message', this.onWorkerMessage);
    super.on('error', this.onWorkerError);
  }

  override async stop(): Promise<void> {
    this.splitter.reset();
    this.messageListeners.clear();
    await super.stop();
  }

  override on(event: string, callback: (arg: any) => any): void {
    if (event === 'message') {
      this.messageListeners.add(callback);
      return;
    }
    super.on(event, callback);
  }

  override off(event: string, callback: (arg: any) => any): void {
    if (event === 'message') {
      this.messageListeners.delete(callback);
      return;
    }
    super.off(event, callback);
  }

  override send(message: WorkerRequest): void {
    this.splitter.send(message);
  }
}

export const isolatedVmForksPool: PoolRunnerInitializer = {
  name: 'isolatedVmForks',
  createPoolWorker: (options: PoolOptions) => new IsolatedVmForksWorker(options),
};
