import React, { useState, useEffect, useRef, useLayoutEffect, useSyncExternalStore } from 'react';
import * as assetPackMod from '../assetPack';
import { mouthFrame, voiceEnvelope } from '../workstation/voiceEnvelope';

// The portraits are original game art, shipped only in the optional asset pack.
const art = (path: string) => assetPackMod.packAsset?.(path) ?? '';

const EMOTION_MAP: Record<string, { base: string; blink: string }> = {
  neutral: {
    base: '/assets/images/kurisu_normal',
    blink: '/assets/images/kurisu_eyes_closed1.png'
  },
  tsundere: {
    base: '/assets/images/kurisu_sided_angry',
    blink: '/assets/images/kurisu_sided_eyes_closed1.png'
  },
  embarrassed: {
    base: '/assets/images/kurisu_sided_blush',
    blink: '/assets/images/kurisu_sided_eyes_closed1.png'
  },
  intellectual: {
    base: '/assets/images/kurisu_sided_thinking',
    blink: '/assets/images/kurisu_sided_eyes_closed1.png'
  },
  happy: {
    base: '/assets/images/kurisu_happy',
    blink: '/assets/images/kurisu_eyes_closed1.png'
  },
  surprised: {
    base: '/assets/images/kurisu_sided_surprised',
    blink: '/assets/images/kurisu_sided_eyes_closed1.png'
  },
  annoyed: {
    base: '/assets/images/kurisu_annoyed',
    blink: '/assets/images/kurisu_eyes_closed1.png'
  },
  disappointed: {
    base: '/assets/images/kurisu_disappointed',
    blink: '/assets/images/kurisu_eyes_closed1.png'
  },
  sad: {
    base: '/assets/images/kurisu_sad',
    blink: '/assets/images/kurisu_eyes_closed1.png'
  },
};

type Emotion = 'neutral' | 'tsundere' | 'embarrassed' | 'intellectual' | 'happy' | 'surprised' | 'annoyed' | 'disappointed' | 'sad';

interface AvatarViewerProps {
  emotion: Emotion;
  isSpeaking: boolean;
  glitchState: 'none' | 'light' | 'heavy';
  /** stage: layout and lighting come from the workstation stylesheet (no inline sizing, no glow ring). */
  variant?: 'legacy' | 'stage';
}

const AvatarViewer: React.FC<AvatarViewerProps> = ({
  emotion,
  isSpeaking,
  glitchState,
  variant = 'legacy',
}) => {
  const packRevision = useSyncExternalStore(
    (cb) => assetPackMod.subscribeAssetPack?.(cb) ?? (() => {}),
    () => assetPackMod.getAssetPackRevision?.() ?? 0,
  );
  const [imgError, setImgError] = useState<{ 1?: boolean; 2?: boolean; 3?: boolean; blink?: boolean }>({});
  // The pack lists her portrait, but the picture itself cannot be drawn: then she is not there.
  const [broken, setBroken] = useState(false);
  useEffect(() => {
    setImgError({});
    setBroken(false);
  }, [packRevision, emotion]);

  const [isBlinking, setIsBlinking] = useState(false);
  const img1Ref = useRef<HTMLImageElement>(null);
  const img2Ref = useRef<HTMLImageElement>(null);
  const img3Ref = useRef<HTMLImageElement>(null);
  const imgBlinkRef = useRef<HTMLImageElement>(null);
  const config = EMOTION_MAP[emotion] || EMOTION_MAP.neutral;

  const isSpeakingRef = useRef(isSpeaking);
  const isBlinkingRef = useRef(isBlinking);
  useEffect(() => {
    isSpeakingRef.current = isSpeaking;
    isBlinkingRef.current = isBlinking;
  }, [isSpeaking, isBlinking]);

  useEffect(() => {
    let blinkTimer: number | null = null;
    let openTimer: number | null = null;
    let isCurrent = true;

    const blinkCycle = () => {
      const nextBlinkTime = 4000 + Math.random() * 3000;
      blinkTimer = window.setTimeout(() => {
        if (!isCurrent) return;
        if (!isSpeaking) {
          setIsBlinking(true);
          openTimer = window.setTimeout(() => {
            if (!isCurrent) return;
            setIsBlinking(false);
            blinkCycle();
          }, 150);
        } else {
          blinkCycle();
        }
      }, nextBlinkTime);
    };

    blinkCycle();

    return () => {
      isCurrent = false;
      if (blinkTimer !== null) window.clearTimeout(blinkTimer);
      if (openTimer !== null) window.clearTimeout(openTimer);
    };
  }, [isSpeaking]);

  let glitchClass = '';
  if (glitchState === 'heavy') glitchClass = 'glitch-heavy';
  else if (glitchState === 'light') glitchClass = 'glitch-light';

  const hasMainSprite = !broken && (assetPackMod.hasPackFile
    ? assetPackMod.hasPackFile('assets/images/kurisu_normal1.png')
    : Boolean(assetPackMod.packAsset?.('assets/images/kurisu_normal1.png')));

  const plain = art('/assets/images/kurisu_normal1.png');
  const img1 = imgError[1] ? plain : art(`${config.base}1.png`);
  const img2 = imgError[2] ? art('/assets/images/kurisu_normal2.png') : art(`${config.base}2.png`);
  const img3 = imgError[3] ? art('/assets/images/kurisu_normal3.png') : art(`${config.base}3.png`);
  const imgBlink = imgError.blink ? art('/assets/images/kurisu_eyes_closed1.png') : art(config.blink);

  useLayoutEffect(() => {
    if (!hasMainSprite) return undefined;
    let rafId: number | null = null;
    // Lips read the same envelope as the voice scope; a frame holds ≥70 ms so syllables read as shapes, not flicker.
    let mouth: 1 | 2 | 3 = 1;
    let changedAt = 0;
    let lastShown = -1;
    const apply = (now: number) => {
      const speaking = isSpeakingRef.current;
      const blinking = isBlinkingRef.current;
      const next = speaking ? mouthFrame(voiceEnvelope.get(), mouth) : 1;
      if (next !== mouth && ((next === 1 && !speaking) || now - changedAt >= 70)) { mouth = next; changedAt = now; }
      const mouthLevel = mouth;
      const showBlink = blinking && !speaking;
      const o1 = (!showBlink && mouthLevel === 1) ? 1 : 0;
      const o2 = (!showBlink && mouthLevel === 2) ? 1 : 0;
      const o3 = (!showBlink && mouthLevel === 3) ? 1 : 0;
      const oBlink = showBlink ? 1 : 0;
      // Written only when a frame changes: an unchanged write still costs the page a style pass every frame.
      const shown = o1 * 1 + o2 * 2 + o3 * 3 + oBlink * 4;
      if (shown !== lastShown) {
        lastShown = shown;
        if (img1Ref.current) img1Ref.current.style.opacity = String(o1);
        if (img2Ref.current) img2Ref.current.style.opacity = String(o2);
        if (img3Ref.current) img3Ref.current.style.opacity = String(o3);
        if (imgBlinkRef.current) imgBlinkRef.current.style.opacity = String(oBlink);
      }
      rafId = requestAnimationFrame(apply);
    };
    rafId = requestAnimationFrame(apply);
    return () => { if (rafId) cancelAnimationFrame(rafId); };
  }, [hasMainSprite, packRevision]);

  if (!hasMainSprite) {
    return (
      <div className={`avatar-viewer-container avatar-absent${variant === 'stage' ? ' avatar-stage' : ''}`} data-testid="avatar-absent" />
    );
  }

  return (
    <div
      className={`avatar-viewer-container${variant === 'stage' ? ' avatar-stage' : ''}`}
      style={variant === 'stage' ? undefined : {
        height: '100%',
        width: '100%',
        display: 'flex',
        alignItems: 'center',
        justifyContent: 'center',
        overflow: 'hidden',
        maxHeight: '720px'
      }}
    >
      {variant !== 'stage' && (
        <div
          className={`avatar-glow-ring${isSpeaking ? ' paused' : ''}`}
          style={{
            width: '280px',
            height: '280px',
            background: 'radial-gradient(circle, rgba(255,108,0,0.14) 0%, rgba(0,0,0,0) 70%)',
            zIndex: 1
          }}
        />
      )}

      <div
        className={`avatar-sprite-wrapper breath-animation ${glitchClass}`}
        style={variant === 'stage' ? undefined : { zIndex: 2 }}
      >
        <img
          src={img1}
          alt="Kurisu Calm"
          className="avatar-sprite-layer"
          ref={img1Ref}
          onError={() => {
            if (img1 === plain) setBroken(true);
            else setImgError((prev) => ({ ...prev, 1: true }));
          }}
        />

        <img
          src={img2}
          alt="Kurisu Talking Half"
          className="avatar-sprite-layer"
          ref={img2Ref}
          onError={() => {
            setImgError((prev) => (prev[2] ? prev : { ...prev, 2: true }));
          }}
        />

        <img
          src={img3}
          alt="Kurisu Talking Open"
          className="avatar-sprite-layer"
          ref={img3Ref}
          onError={() => {
            setImgError((prev) => (prev[3] ? prev : { ...prev, 3: true }));
          }}
        />

        <img
          src={imgBlink}
          alt="Kurisu Blink"
          className="avatar-sprite-layer"
          ref={imgBlinkRef}
          onError={() => {
            setImgError((prev) => (prev.blink ? prev : { ...prev, blink: true }));
          }}
        />
      </div>
    </div>
  );
};

export default React.memo(AvatarViewer);
