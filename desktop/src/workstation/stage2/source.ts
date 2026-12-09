import { useCallback, useEffect, useRef, useState } from 'react';
import type { ComposeRequest, ModelAbilities, SearchPool, SearchPoolChange, Stage2Source, Stage2State, TurnExtras } from './types';

/*
 * Where the page gets what Stage 2 will carry beside a turn. Until the Stage 2 contract lands there is no source in a
 * build: the branch below is dead once Vite replaces import.meta.env.DEV, the dev-mock client is never bundled, and the
 * composer shows only what works today. Under `vite` (the dev-mock) the drafting scenario answers; tests set their own.
 */

let injected: Stage2Source | null | undefined;

/** Tests: stand a source in (or `null` for none); `undefined` restores the default. */
export function setStage2Source(source: Stage2Source | null | undefined) {
  injected = source;
}

async function loadSource(): Promise<Stage2Source | null> {
  if (injected !== undefined) return injected;
  if (import.meta.env.DEV && import.meta.env.MODE !== 'test') {
    const { devStage2Source } = await import('../../dev-mock/stage2-client');
    return devStage2Source;
  }
  return null;
}

const OFF: Stage2State = { enabled: false, abilities: {} };
const EMPTY: Record<string, TurnExtras> = {};
const TEXT_ONLY: ModelAbilities = { vision: false, web: 'unsupported' };

export interface Stage2 {
  enabled: boolean;
  abilitiesOf: (modelId: string) => ModelAbilities;
  /** What each turn of the open conversation carried, by turn_id. */
  turns: Record<string, TurnExtras>;
  /** The conversation `turns` was last read for (null before the first answer). */
  loadedFor: string | null;
  compose: (request: ComposeRequest) => Promise<boolean>;
  /** Ask again for the open conversation's turns (a turn started or finished). */
  refresh: () => void;
  /** The lookup pool (null where the source has none), and a change to it: false if it was refused. */
  pool: SearchPool | null;
  updatePool: (change: SearchPoolChange) => Promise<boolean>;
  /** Ask again for the pool (a lookup has used some of an allowance). */
  refreshPool: () => void;
}

/**
 * The prototype's view of one conversation. `revision` changes whenever a turn starts, finishes or is stopped, so a
 * sheet arrives with the end of her reply; `conversationId` null is a draft, which has no turns yet.
 */
export function useStage2(conversationId: string | null, revision: string): Stage2 {
  const [source, setSource] = useState<Stage2Source | null>(null);
  const [state, setState] = useState<Stage2State>(OFF);
  const [turns, setTurns] = useState<{ of: string | null; rows: Record<string, TurnExtras> }>({ of: null, rows: {} });
  const [tick, setTick] = useState(0);
  const asked = useRef(0);
  const [pool, setPool] = useState<SearchPool | null>(null);
  const [poolTick, setPoolTick] = useState(0);

  useEffect(() => {
    let live = true;
    void loadSource().then(async (found) => {
      if (!live || !found) return;
      const next = await found.state();
      if (!live) return;
      setSource(found);
      setState(next);
    });
    return () => { live = false; };
  }, []);

  useEffect(() => {
    if (!source || !state.enabled || !conversationId) {
      setTurns({ of: null, rows: {} });
      return undefined;
    }
    const ask = ++asked.current;
    void source.turns(conversationId).then((next) => {
      if (ask === asked.current) setTurns({ of: conversationId, rows: next });
    });
    return undefined;
  }, [source, state.enabled, conversationId, revision, tick]);

  useEffect(() => {
    if (!source?.searchPool || !state.enabled) return undefined;
    let live = true;
    void source.searchPool().then((next) => { if (live && next) setPool(next); });
    return () => { live = false; };
  }, [source, state.enabled, poolTick, revision]);

  const updatePool = useCallback(async (change: SearchPoolChange) => {
    if (!source?.updateSearchPool || !state.enabled) return false;
    const next = await source.updateSearchPool(change);
    if (next) setPool(next);
    return Boolean(next);
  }, [source, state.enabled]);
  const refreshPool = useCallback(() => setPoolTick((value) => value + 1), []);

  const abilitiesOf = useCallback((modelId: string) => state.abilities[modelId] ?? TEXT_ONLY, [state.abilities]);
  const compose = useCallback(
    (request: ComposeRequest) => (source && state.enabled ? source.compose(request) : Promise.resolve(false)),
    [source, state.enabled],
  );
  const refresh = useCallback(() => setTick((value) => value + 1), []);

  const shown = turns.of === conversationId ? turns.rows : EMPTY;
  const enabled = Boolean(source && state.enabled);
  return {
    enabled, abilitiesOf, turns: shown, loadedFor: turns.of, compose, refresh,
    pool: enabled ? pool : null, updatePool, refreshPool,
  };
}
