// The shape of time: every conversation of this scope as a point in the light cone, today the disc on top, the first
// day at the tip. It is a way to step back and land again on a page, never a door to go through first.
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';

import { buildChartModel, type ChartModel } from './chartCoordinates';
import { MemoryCone } from './cone/MemoryCone';
import { copy } from './copy';
import { clearSlow, machineKey, readChoice, readSlowUntil, writeChoice, writeSlow } from './displayPrefs';
import type { ChartScope } from './scope';
import { MemoryPlate, type ChartSelection } from './MemoryPlate';
import {
  applyContextLoss, applyCreateFailure, applyReducedMotionChange, applyRetry3d, applySlow, applyUserChoice, decideSurface,
  type CapabilityState,
} from './renderCapability';
import type { Talk } from './said/talks';
import type { MemoryChart } from './types';
import { probeWebGL } from './webglProbe';

const POINT = 'talk:';
export const pointOf = (talkId: string) => `${POINT}${talkId}`;
const talkOf = (id: string) => (id.startsWith(POINT) ? id.slice(POINT.length) : null);

const iso = (at: number) => new Date(at).toISOString();

/** The conversations as the cone's records: no topics, so each is a loose point at its own date. */
export function shapeOf(talks: readonly Talk[], scope: ChartScope, today: number): ChartModel {
  const chart: MemoryChart = {
    scope: { session_id: scope.sessionId, worldline: scope.worldline, identity_mode: scope.identityMode },
    generated_at: iso(today),
    origin_at: talks.length ? iso(Math.min(...talks.map((talk) => talk.at))) : null,
    topics: [],
    facts: talks.map((talk) => ({
      id: pointOf(talk.id), label: talk.title, topic_id: null, created_at: iso(talk.at), updated_at: iso(talk.lastAt),
      is_pinned: false, evidence_count: 1, version_count: 1, resident: false,
    })),
    experiences: [],
    counts: { facts: talks.length, experiences: 0, topics: 0 },
    truncated: false,
  };
  return buildChartModel(chart, { today, lastOpen: null });
}

export type ShapeProps = {
  talks: readonly Talk[] | null;
  scope: ChartScope;
  /** The conversation on the page: lit, with its lines down to today's disc and across to its date. */
  current: string | null;
  /** Conversations that hold what is being looked for. */
  lit: ReadonlySet<string>;
  /** The day the pointer or the keys rest on in the list: where it is, before it is opened. */
  peek: string | null;
  /** The line the page is on, written beside its point when stepped back. */
  line: string | null;
  width: number;
  height: number;
  reducedMotion: boolean;
  /** Out of sight: the cone stops turning and the callout stops following it. */
  hidden: boolean;
  /** Stepped back: the cone has the sheet and turns freely. */
  far: boolean;
  onPick: (talkId: string) => void;
};

export function Shape({ talks, scope, current, lit, peek, line, width, height, reducedMotion, hidden, far, onPick }: ShapeProps) {
  const [today] = useState(() => Date.now());
  const model = useMemo(() => (talks ? shapeOf(talks, scope, today) : null), [talks, scope, today]);
  const byId = useMemo(() => new Map((talks ?? []).map((talk) => [talk.id, talk])), [talks]);

  const decide = useCallback((reduced: boolean): CapabilityState => {
    const probe = probeWebGL();
    const now = Date.now();
    return decideSurface({ choice: readChoice(), probe, reducedMotion: reduced, slowUntil: readSlowUntil(machineKey(probe.renderer), now), now });
  }, []);
  const [capability, setCapability] = useState<CapabilityState>(() => decide(reducedMotion));
  const capabilityRef = useRef(capability);
  capabilityRef.current = capability;
  const [coneKey, setConeKey] = useState(0);
  useEffect(() => {
    setCapability((state) => applyReducedMotionChange(state, reducedMotion, () => decide(false)));
  }, [reducedMotion, decide]);

  const selection: ChartSelection = current ? { kind: 'star', id: pointOf(current) } : null;
  const marks = useMemo(() => {
    const ids = new Set(lit);
    if (peek && peek !== current) ids.add(peek);
    return [...ids].map(pointOf);
  }, [lit, peek, current]);
  const pick = (next: ChartSelection) => {
    if (next?.kind !== 'star') return;
    const talkId = talkOf(next.id);
    if (talkId && byId.has(talkId)) onPick(talkId);
  };
  const describe = (id: string) => {
    const talk = byId.get(talkOf(id) ?? '');
    return talk ? copy.point(talk.at, talk.title) : null;
  };
  const choose3d = () => {
    const kind = capability.notice?.kind;
    if (kind === 'create-fail' || kind === 'context-loss') { setCapability(applyRetry3d()); setConeKey((key) => key + 1); return; }
    writeChoice('3d');
    clearSlow(machineKey(probeWebGL().renderer));
    setCapability(applyUserChoice('3d'));
  };
  const [entering, setEntering] = useState(true);
  const here = current ? byId.get(current) ?? null : null;
  const callout = here ? { id: pointOf(here.id), date: copy.date(here.at), title: far ? here.title : null, line: far ? line : null } : null;
  const empty = talks !== null && !talks.length;

  return (
    <figure className="m-shape" data-testid="memory-shape" data-surface-kind={capability.surface} data-far={far || undefined}
      aria-label={copy.shape}>
      <div className="m-shape-draw">
        {capability.surface === '3d' ? (
          <MemoryCone
            key={coneKey}
            model={model}
            width={width}
            height={height}
            selection={selection}
            focusTopic={null}
            reducedMotion={reducedMotion}
            hidden={hidden}
            entering={entering}
            timed={capability.reason === 'healthy'}
            worldline={scope.worldline}
            marks={marks}
            describe={describe}
            callout={callout}
            onEntered={() => setEntering(false)}
            onSelect={pick}
            onOverview={() => undefined}
            onUnavailable={() => setCapability((state) => applyCreateFailure(state))}
            onContextLost={() => {
              const next = applyContextLoss(capabilityRef.current);
              setCapability(next);
              if (next.surface === '3d') setConeKey((key) => key + 1);
            }}
            onSlow={() => {
              writeSlow(machineKey(probeWebGL().renderer), Date.now());
              setCapability((state) => applySlow(state));
            }}
          />
        ) : (
          <MemoryPlate
            model={model}
            soul={model ? 'ready' : 'loading'}
            width={width}
            height={height}
            selection={selection}
            focusTopic={null}
            framedTopic={null}
            reducedMotion={reducedMotion}
            entering={entering}
            worldline={scope.worldline}
            marks={marks}
            onEntered={() => setEntering(false)}
            onSelect={pick}
            onOverview={() => undefined}
          />
        )}
      </div>
      <figcaption className="m-shape-cap">
        <span className="fig">
          <span className="name">{copy.shape}</span>
          {talks?.length ? <span className="span">{copy.shapeSpan(talks[0].at, today, talks.length)}</span> : null}
          <i className="lead" aria-hidden="true" />
        </span>
        <span className="how">{empty ? copy.shapeNone : copy.shapeHow}</span>
        {capability.notice ? (
          <span className="m-shape-note" role="status" data-testid="memory-fallback">
            {capability.notice.text}
            {capability.notice.action ? <button type="button" onClick={choose3d}>{capability.notice.action}</button> : null}
          </span>
        ) : null}
      </figcaption>
    </figure>
  );
}
