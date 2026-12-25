import { act, cleanup, fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { PacingCompareView } from './PacingCompareView';

describe('PacingCompareView', () => {
  afterEach(() => {
    cleanup();
    vi.useRealTimers();
  });

  it('renders Left (Current) and Right (Tuned) panes side by side with controls', () => {
    render(<PacingCompareView />);

    const currentPane = screen.getByTestId('pane-current');
    const tunedPane = screen.getByTestId('pane-tuned');

    expect(within(currentPane).getByRole('heading', { name: 'Current' })).toBeInTheDocument();
    expect(within(tunedPane).getByRole('heading', { name: 'Tuned' })).toBeInTheDocument();

    expect(screen.getByRole('button', { name: 'Play Both' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Pause' })).toBeDisabled();
    expect(screen.getByRole('button', { name: 'Cut-in Now' })).toBeDisabled();
    expect(screen.getByRole('button', { name: 'Reset' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /Soft Voice Tone: Off/ })).toHaveAttribute('aria-pressed', 'false');
  });

  it('switches dialogue presets and resets playback cleanly', () => {
    render(<PacingCompareView />);

    const select = screen.getByLabelText('Dialogue preset') as HTMLSelectElement;
    expect(select.value).toBe('mixed-ellipsis');

    fireEvent.change(select, { target: { value: 'multi-turn' } });
    expect(select.value).toBe('multi-turn');
    expect(screen.getByText(/Three short back-and-forth exchanges/)).toBeInTheDocument();
    expect(screen.getByTestId('pane-current-elapsed')).toHaveTextContent('0 ms');
    expect(screen.getByTestId('pane-tuned-elapsed')).toHaveTextContent('0 ms');
  });

  it('progresses playback and shows Current and Tuned diverging during pre-speech', () => {
    vi.useFakeTimers();
    render(<PacingCompareView />);

    fireEvent.click(screen.getByRole('button', { name: 'Play Both' }));

    act(() => {
      vi.advanceTimersByTime(240);
    });

    expect(screen.getByTestId('pane-current-phase')).toHaveTextContent('speaking #1');
    expect(screen.getByTestId('pane-tuned-phase')).toHaveTextContent('pre-speech');

    const currentPane = screen.getByTestId('pane-current');
    expect(within(currentPane).getByText('记录很顺利。')).toBeInTheDocument();
  });

  it('interrupts both panes on Cut-in Now without leaking subsequent sentences', () => {
    vi.useFakeTimers();
    render(<PacingCompareView />);

    const select = screen.getByLabelText('Dialogue preset');
    fireEvent.change(select, { target: { value: 'mid-cut-in' } });
    fireEvent.click(screen.getByRole('button', { name: 'Play Both' }));

    act(() => {
      vi.advanceTimersByTime(2200);
    });

    fireEvent.click(screen.getByRole('button', { name: 'Cut-in Now' }));

    expect(screen.getByTestId('pane-current-phase')).toHaveTextContent('stopped (abrupt cut-in)');
    expect(screen.getByTestId('pane-tuned-phase')).toHaveTextContent(/cut-in settling|stopped/);

    act(() => {
      vi.advanceTimersByTime(10000);
    });

    expect(screen.getByTestId('pane-current-phase')).toHaveTextContent('stopped (abrupt cut-in)');
    expect(screen.getByTestId('pane-tuned-phase')).toHaveTextContent('stopped (cut-in settled)');

    const currentPane = screen.getByTestId('pane-current');
    const tunedPane = screen.getByTestId('pane-tuned');

    expect(within(currentPane).queryByText('等下一次结果吧。')).not.toBeInTheDocument();
    expect(within(tunedPane).queryByText('等下一次结果吧。')).not.toBeInTheDocument();
    expect(within(tunedPane).getByTestId('pane-tuned-cutoff')).toBeInTheDocument();
  });
});
