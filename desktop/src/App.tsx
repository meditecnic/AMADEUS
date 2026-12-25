import { lazy, startTransition, Suspense, useCallback, useEffect, useState } from 'react';
import { SalieriLogin, type EntranceCue } from './components/SalieriLogin';
import type { EntrancePhase } from './components/Workstation';
import { loadAssetPack } from './assetPack';
import { dataStatus, type DataStatus } from './workstation/dataApi';
import { useDelayedLoading } from './design-system/useDelayedLoading';
import { useReducedMotion } from './design-system/useReducedMotion';
/* App.css is imported once from main.tsx (tokens.css → App.css) — sole cascade owner. */

const loadWorkstation = () => import('./components/Workstation').then((m) => ({ default: m.Workstation }));
const LazyWorkstation = lazy(loadWorkstation);
const LazyDataRecovery = lazy(() => import('./workstation/DataRecovery').then((m) => ({ default: m.DataRecovery })));
const LazyPacingCompareView = lazy(() => import('./workstation/PacingCompareView').then((m) => ({ default: m.PacingCompareView })));

function isPacingCompareRoute(): boolean {
  if (typeof window === 'undefined') return false;
  try {
    return new URLSearchParams(window.location.search).get('compare') === 'pacing';
  } catch {
    return false;
  }
}

type AppStep = 'probe' | 'login' | 'workstation' | 'recovery';
/** Upper bound for the whole entrance; only reached if animation events never arrive. */
const ENTRANCE_FALLBACK_MS = 12000;
/** The workstation is drawn ahead under the login once the login has drawn itself in (its intro runs 3.4 s). */
const AHEAD_AFTER_MS = 3600;
const AHEAD_AFTER_REDUCED_MS = 400;
/** ...and not while a key, text input or click happened this recently. */
const TYPING_PAUSE_MS = 1500;

function App() {
  if (isPacingCompareRoute()) {
    return (
      <Suspense fallback={null}>
        <LazyPacingCompareView />
      </Suspense>
    );
  }
  return <AmadeusApp />;
}

function AmadeusApp() {
  const [step, setStep] = useState<AppStep>('probe');
  const [fault, setFault] = useState<DataStatus | null>(null);
  const [backendVerified, setBackendVerified] = useState(false);
  useEffect(() => {
    let cancelled = false;
    // A database that failed its startup check (the backend then answers only its data routes)
    // opens on the recovery sheet instead.
    void Promise.all([loadAssetPack(), dataStatus().catch(() => null)]).then(([, data]) => {
      if (cancelled) return;
      if (data !== null) setBackendVerified(true);
      if (data?.available === false || data?.status === 'corrupt') {
        setFault(data);
        setStep('recovery');
        return;
      }
      setStep('login');
    });
    return () => { cancelled = true; };
  }, []);
  const [worldline, setWorldline] = useState<'steins_gate' | 'beta'>(() => {
    try {
      const stored = localStorage.getItem('amadeus_pc_worldline');
      return stored === 'beta' ? 'beta' : 'steins_gate';
    } catch {
      return 'steins_gate';
    }
  });
  const reducedMotion = useReducedMotion();
  const probeLoading = useDelayedLoading(step === 'probe');
  // The login terminal stays mounted over the workstation while the entrance plays, then lets go.
  const [loginOverlay, setLoginOverlay] = useState(false);
  const [entrance, setEntrance] = useState<EntrancePhase>('none');
  const [easterEgg, setEasterEgg] = useState(false);
  // The workstation has drawn its first frames behind the terminal; the pen's sweep waits for this.
  const [stageReady, setStageReady] = useState(false);
  const handleStageReady = useCallback(() => setStageReady(true), []);
  // While the password is typed the workstation is mounted under the login, locked (U 11-10): its layout, paint,
  // pictures, layers and the GPU's shaders are all made then, so accepting the password only unlocks it and the pen
  // can sweep almost at once. Locked, it reads nothing, connects nothing and plays nothing (Workstation `locked`).
  // Each visit gets a fresh one (`ahead` is the key): the one a logout leaves is unmounted with what it held.
  const [ahead, setAhead] = useState(0);
  const [aheadMounted, setAheadMounted] = useState(false);
  /** This visit's workstation has been drawn under the login: the pen can sweep as soon as the password is in. */
  const [prepared, setPrepared] = useState(false);
  const handlePrepared = useCallback(() => setPrepared(true), []);
  useEffect(() => {
    if (step !== 'login' || aheadMounted) return undefined;
    let cancelled = false;
    let idle = 0;
    let timer = 0;
    // Drawing it holds the page for a moment (longer on the first run after an install, while the GPU builds its
    // shaders): never under the user's fingers, so it waits for a pause in typing or clicks.
    let lastActivity = 0;
    const onActivity = () => { lastActivity = performance.now(); };
    window.addEventListener('keydown', onActivity, true);
    window.addEventListener('input', onActivity, true);
    window.addEventListener('pointerdown', onActivity, true);
    const attempt = () => {
      if (cancelled) return;
      const active = performance.now() - lastActivity < TYPING_PAUSE_MS;
      if (active) { timer = window.setTimeout(attempt, TYPING_PAUSE_MS); return; }
      const mount = () => {
        void loadWorkstation().then(() => {
          if (cancelled) return;
          if (performance.now() - lastActivity < TYPING_PAUSE_MS) {
            timer = window.setTimeout(attempt, TYPING_PAUSE_MS);
            return;
          }
          startTransition(() => setAheadMounted(true));
        }).catch(() => undefined);
      };
      if (typeof window.requestIdleCallback === 'function') idle = window.requestIdleCallback(mount, { timeout: 1500 });
      else mount();
    };
    timer = window.setTimeout(attempt, reducedMotion ? AHEAD_AFTER_REDUCED_MS : AHEAD_AFTER_MS);
    return () => {
      cancelled = true;
      window.removeEventListener('keydown', onActivity, true);
      window.removeEventListener('input', onActivity, true);
      window.removeEventListener('pointerdown', onActivity, true);
      window.clearTimeout(timer);
      if (idle) window.cancelIdleCallback(idle);
    };
  }, [step, aheadMounted, reducedMotion]);

  useEffect(() => {
    try {
      localStorage.setItem('amadeus_pc_worldline', worldline);
    } catch {
      // The selected line still remains valid for the current runtime.
    }
  }, [worldline]);

  const handleLoginSuccess = (result?: { easterEgg: boolean }) => {
    setEasterEgg(Boolean(result?.easterEgg));
    setStageReady(false);
    // The workstation mounts at once, held still behind the terminal; it plays exactly once per login.
    setLoginOverlay(true);
    setEntrance(reducedMotion ? 'none' : 'hold');
    setStep('workstation');
  };

  const handleEntranceCue = useCallback((cue: EntranceCue) => {
    if (cue === 'draft') setEntrance((e) => (e === 'hold' ? 'draft' : e));
    else if (cue === 'docked') setEntrance((e) => (e === 'hold' || e === 'draft' ? 'docked' : e));
    else if (cue === 'gone') setLoginOverlay(false);
    else {
      setLoginOverlay(false);
      setEntrance((e) => (e === 'none' ? e : 'done'));
    }
  }, []);

  const handleEntranceSettled = useCallback(() => {
    setEntrance((e) => (e === 'none' ? e : 'done'));
  }, []);

  const entering = entrance === 'hold' || entrance === 'draft' || entrance === 'docked';
  useEffect(() => {
    if (!entering) return;
    const id = window.setTimeout(() => {
      setLoginOverlay(false);
      setEntrance('done');
    }, ENTRANCE_FALLBACK_MS);
    return () => window.clearTimeout(id);
  }, [entering]);

  const handleLogout = useCallback(() => {
    setLoginOverlay(false);
    setEntrance('none');
    // The last visit's "drawn" must not reach the next login: it would sweep before this visit's workstation exists,
    // and the workstation would then play its entrance a second time over itself (U 11-10).
    setStageReady(false);
    // Unmount this visit's workstation immediately so WS, heartbeats, timers, audio and pending fetch callbacks
    // stop on confirmation; login fades in directly via `.app-view-enter`.
    setAheadMounted(false);
    setPrepared(false);
    setAhead((n) => n + 1);
    setStep('login');
  }, []);

  const wl = worldline === 'beta' ? 'beta' : 'sg';

  return (
    <main className="app-main-container" data-wl={wl}>
      {step === 'probe' && (
        <div
          className="app-probe-layer"
          data-loading-stage={probeLoading.stage}
          data-testid="app-probe-layer"
        >
          {probeLoading.showIndicator ? (
            <div className="app-probe-indicator" data-reduced-fade="in">
              <span className="app-probe-dot" aria-hidden="true" />
              {probeLoading.showCopy ? (
                <span className="app-probe-copy" role="status" data-reduced-fade="in">正在读取本地状态…</span>
              ) : null}
            </div>
          ) : null}
        </div>
      )}

      {step === 'recovery' && fault && (
        <div
          className="app-recovery-layer app-view-enter"
          data-motion-surface="app-ready"
          data-reduced-fade="in"
        >
          <Suspense fallback={null}>
            <LazyDataRecovery status={fault} worldline={worldline} />
          </Suspense>
        </div>
      )}

      {(step === 'workstation' || (step === 'login' && aheadMounted)) && (
        <Suspense fallback={null}>
          <LazyWorkstation
            key={ahead}
            worldline={worldline}
            onWorldlineChange={setWorldline}
            onLogout={handleLogout}
            entrance={step === 'workstation' ? entrance : 'locked'}
            onEntranceSettled={handleEntranceSettled}
            onStageReady={handleStageReady}
            onPrepared={handlePrepared}
            easterEgg={easterEgg}
          />
        </Suspense>
      )}

      {(step === 'login' || loginOverlay) && (
        <div
          className={`app-login-layer${loginOverlay ? '' : ' app-view-enter'}${loginOverlay && reducedMotion ? ' is-passthrough' : ''}`}
          data-motion-surface={loginOverlay ? undefined : 'app-ready'}
          data-reduced-fade={loginOverlay ? undefined : 'in'}
        >
          <SalieriLogin
            worldline={worldline}
            onLoginSuccess={handleLoginSuccess}
            onEntranceCue={handleEntranceCue}
            stageReady={stageReady}
            stagePrepared={prepared && aheadMounted}
            backendVerified={backendVerified}
          />
        </div>
      )}
    </main>
  );
}

export default App;
