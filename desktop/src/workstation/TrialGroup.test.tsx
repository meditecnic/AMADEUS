import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { apiFetch } from '../apiBase';
import { TrialGroup } from './TrialGroup';
import { useTrialOptions } from './trialOptions';

vi.mock('../apiBase', async (importOriginal) => ({ ...await importOriginal<typeof import('../apiBase')>(), apiFetch: vi.fn() }));

const asked = vi.mocked(apiFetch);
const answer = (body: unknown, ok = true) => ({ ok, status: ok ? 200 : 500, json: async () => body } as Response);
const recommended = { available: true, persona: 'grounded', old_talk: true, pacing: true };

function Page() {
  useTrialOptions(true);
  return <TrialGroup />;
}

afterEach(() => {
  cleanup();
  asked.mockReset();
});

it('is not there outside a trial copy', async () => {
  asked.mockResolvedValue(answer({ ...recommended, available: false }));
  render(<Page />);
  await waitFor(() => expect(asked).toHaveBeenCalled());
  expect(screen.queryByRole('region', { name: '试用开关' })).toBeNull();
});

it('switches each on its own, and all back to what is recommended', async () => {
  let kept = { ...recommended };
  asked.mockImplementation(async (_path, init) => {
    if (init?.method === 'PATCH') kept = { ...kept, ...JSON.parse(String(init.body)) };
    return answer(kept);
  });
  render(<Page />);
  const persona = await screen.findByRole('button', { name: '启用新人格' });
  const pacing = screen.getByRole('button', { name: '启用说话节奏' });
  expect(persona).toHaveAttribute('aria-pressed', 'true');
  expect(screen.queryByRole('button', { name: '恢复推荐' })).toBeNull();

  fireEvent.click(persona);
  await waitFor(() => expect(persona).toHaveAttribute('aria-pressed', 'false'));
  expect(pacing).toHaveAttribute('aria-pressed', 'true');
  expect(kept).toEqual({ ...recommended, persona: 'usual' });

  fireEvent.click(screen.getByRole('button', { name: '恢复推荐' }));
  await waitFor(() => expect(persona).toHaveAttribute('aria-pressed', 'true'));
});

it('says when a switch was not kept, and leaves it as it was', async () => {
  asked.mockResolvedValue(answer(recommended));
  render(<Page />);
  const oldTalk = await screen.findByRole('button', { name: '启用接上旧事' });
  asked.mockResolvedValue(answer(null, false));
  fireEvent.click(oldTalk);
  expect(await screen.findByRole('alert')).toBeInTheDocument();
  expect(oldTalk).toHaveAttribute('aria-pressed', 'true');
});
