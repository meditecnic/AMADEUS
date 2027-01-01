import { act, cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { voiceEnvelope } from '../workstation/voiceEnvelope';
import AvatarViewer from './AvatarViewer';

const pack = vi.hoisted(() => ({ revision: 0, tell: () => {} }));
vi.mock('../assetPack', () => ({
  hasPackFile: () => true,
  packAsset: (path: string) => path,
  getAssetPackRevision: () => pack.revision,
  subscribeAssetPack: (listener: () => void) => { pack.tell = listener; return () => {}; },
}));
beforeEach(() => { pack.revision = 0; });
afterEach(() => { cleanup(); vi.useRealTimers(); vi.restoreAllMocks(); });

const portrait = () => screen.queryByAltText('Kurisu Calm');

it('falls back to the plain portrait when a mood cannot be drawn', () => {
  render(<AvatarViewer emotion="happy" isSpeaking={false} glitchState="none" variant="stage" />);
  fireEvent.error(portrait()!);
  expect(portrait()).toHaveAttribute('src', '/assets/images/kurisu_normal1.png');
});

it('is absent while the pack lists her portrait but the picture cannot be drawn, and comes back with the next pack', () => {
  render(<AvatarViewer emotion="neutral" isSpeaking={false} glitchState="none" variant="stage" />);
  fireEvent.error(portrait()!);
  expect(portrait()).toBeNull();
  expect(screen.getByTestId('avatar-absent')).toBeInTheDocument();
  act(() => { pack.revision += 1; pack.tell(); });
  expect(portrait()).toBeInTheDocument();
});

const faces = ['Kurisu Calm', 'Kurisu Talking Half', 'Kurisu Talking Open', 'Kurisu Blink'];
const face = () => faces.filter((alt) => screen.getByAltText(alt).style.opacity === '1').join();
const her = (isSpeaking: boolean) => <AvatarViewer emotion="neutral" isSpeaking={isSpeaking} glitchState="none" variant="stage" />;

it('asks for no frames while she is quiet, and moves her lips with her voice', () => {
  vi.useFakeTimers();
  const asked = vi.spyOn(window, 'requestAnimationFrame');
  const { rerender } = render(her(false));
  act(() => { vi.advanceTimersByTime(3000); });
  expect(asked).not.toHaveBeenCalled();
  expect(face()).toBe('Kurisu Calm');

  vi.spyOn(voiceEnvelope, 'get').mockReturnValue(1);
  rerender(her(true));
  act(() => { vi.advanceTimersByTime(200); });
  expect(face()).toBe('Kurisu Talking Open');
  rerender(her(false));
  expect(face()).toBe('Kurisu Calm');
});

it('has her eyes open after a line she began in the middle of a blink', () => {
  vi.useFakeTimers();
  vi.spyOn(Math, 'random').mockReturnValue(0);
  const { rerender } = render(her(false));
  act(() => { vi.advanceTimersByTime(4010); });
  act(() => { vi.advanceTimersByTime(40); });
  expect(face()).toBe('Kurisu Blink');
  rerender(her(true));
  act(() => { vi.advanceTimersByTime(1000); });
  rerender(her(false));
  expect(face()).toBe('Kurisu Calm');
});
