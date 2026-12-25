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

  it('progresses playback, shows pre-speech divergence, and backfills late Chinese subtitles in Tuned', () => {
    vi.useFakeTimers();
    render(<PacingCompareView />);

    fireEvent.click(screen.getByRole('button', { name: 'Play Both' }));

    act(() => {
      vi.advanceTimersByTime(240);
    });

    expect(screen.getByTestId('pane-current-phase')).toHaveTextContent('speaking #1');
    expect(screen.getByTestId('pane-tuned-phase')).toHaveTextContent('pre-speech');

    const currentPane = screen.getByTestId('pane-current');
    const tunedPane = screen.getByTestId('pane-tuned');
    expect(within(currentPane).getByText('记录很顺利。')).toBeInTheDocument();

    // At 600ms: Tuned has started Japanese #1 (at 480ms), Chinese is still pending (arrives at 900ms).
    act(() => {
      vi.advanceTimersByTime(360);
    });

    expect(screen.getByTestId('pane-tuned-phase')).toHaveTextContent('speaking #1');
    expect(within(tunedPane).getByText('記録は順調よ。')).toBeInTheDocument();
    expect(within(tunedPane).getByText('翻译中')).toBeInTheDocument();
    expect(within(tunedPane).queryByText('记录很顺利。')).not.toBeInTheDocument();

    // At 1000ms: Late Chinese subtitle has backfilled in Tuned.
    act(() => {
      vi.advanceTimersByTime(400);
    });

    expect(within(tunedPane).getByText('记录很顺利。')).toBeInTheDocument();
    expect(within(tunedPane).queryByText('翻译中')).not.toBeInTheDocument();
  });

  it('interrupts both panes on Cut-in Now without leaking subsequent sentences or pending subtitles', () => {
    vi.useFakeTimers();
    render(<PacingCompareView />);

    const select = screen.getByLabelText('Dialogue preset');
    fireEvent.change(select, { target: { value: 'mid-cut-in' } });
    fireEvent.click(screen.getByRole('button', { name: 'Play Both' }));

    act(() => {
      vi.advanceTimersByTime(2800);
    });

    fireEvent.click(screen.getByRole('button', { name: 'Cut-in Now' }));

    expect(screen.getByTestId('pane-current-phase')).toHaveTextContent('stopped (abrupt cut-in)');
    expect(screen.getByTestId('pane-tuned-phase')).toHaveTextContent(/cut-in (trailing off|finishing|settling)|stopped/);

    act(() => {
      vi.advanceTimersByTime(10000);
    });

    expect(screen.getByTestId('pane-current-phase')).toHaveTextContent('stopped (abrupt cut-in)');
    expect(screen.getByTestId('pane-tuned-phase')).toHaveTextContent('stopped (cut-in settled)');

    const currentPane = screen.getByTestId('pane-current');
    const tunedPane = screen.getByTestId('pane-tuned');

    expect(within(currentPane).queryByText('等下一次结果吧。')).not.toBeInTheDocument();
    expect(within(tunedPane).queryByText('等下一次结果吧。')).not.toBeInTheDocument();
    expect(within(tunedPane).queryByText('翻译中')).not.toBeInTheDocument();
    expect(within(tunedPane).getByTestId('pane-tuned-cutoff')).toBeInTheDocument();
  });
});
