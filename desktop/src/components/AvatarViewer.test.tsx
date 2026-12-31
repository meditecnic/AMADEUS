import { act, cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import AvatarViewer from './AvatarViewer';

const pack = vi.hoisted(() => ({ revision: 0, tell: () => {} }));
vi.mock('../assetPack', () => ({
  hasPackFile: () => true,
  packAsset: (path: string) => path,
  getAssetPackRevision: () => pack.revision,
  subscribeAssetPack: (listener: () => void) => { pack.tell = listener; return () => {}; },
}));
beforeEach(() => { pack.revision = 0; });
afterEach(cleanup);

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
