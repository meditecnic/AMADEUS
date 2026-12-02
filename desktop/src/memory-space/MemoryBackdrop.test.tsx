import { render } from '@testing-library/react';
import { describe, expect, it } from 'vitest';

import { plateGeometry } from './chartCoordinates';
import { MemoryBackdrop, backdropLayout } from './MemoryBackdrop';

describe('MemoryBackdrop: the back of the sheet', () => {
  it('is a static drawing that keeps off the chart: the plate and the cone lie on bare paper', () => {
    for (const [width, height] of [[1920, 1020], [1240, 948]]) {
      const { container, unmount } = render(<MemoryBackdrop width={width} height={height} worldline="steins_gate" />);
      const svg = container.querySelector('svg.m-backdrop')!;
      expect(svg).toHaveAttribute('aria-hidden', 'true');
      expect(svg).toHaveAttribute('data-worldline', 'steins_gate');
      // everything drawn sits under the mask
      const drawn = svg.querySelector(':scope > g');
      expect(drawn?.getAttribute('mask')).toMatch(/^url\(#.+-clear\)$/);
      expect(svg.querySelector('animate, animateTransform, image')).toBeNull();
      // the mask clears a margin round the plate's disc and round the cone's disc above it
      const { cx, cy, radius } = plateGeometry(width, height);
      const body = svg.querySelector('[data-zone="body"]')!;
      const disc = svg.querySelector('[data-zone="disc"]')!;
      expect(Number(body.getAttribute('cx'))).toBe(cx);
      expect(Number(body.getAttribute('r')) - radius).toBeGreaterThanOrEqual(radius * 0.15);
      expect(Math.abs(Number(body.getAttribute('cy')) - cy)).toBeLessThan(radius * 0.2);
      expect(Number(disc.getAttribute('rx'))).toBeGreaterThanOrEqual(radius * 1.45);
      unmount();
    }
  });

  it('keeps the construction inside the frame and FIG. 0 clear of the card, from 1920×1080 down to 1366×768', () => {
    // the memory space fills the window
    for (const [width, height] of [[1920, 1080], [1440, 900], [1240, 1008], [1366, 768], [1280, 800]]) {
      const { s, fig, card, axisEnd, captionBottom } = backdropLayout(width, height);
      expect(s).toBeLessThanOrEqual(1);
      // the x axis' arrow tip (and its label, set just inside it) stays 44px inside the 14px frame
      expect(axisEnd).toBeLessThanOrEqual(width - 58);
      // clear paper between FIG. 0 and the card, which stays in the lower right inside the frame
      expect(card.y - captionBottom).toBeGreaterThanOrEqual(32);
      expect(card.x + card.w).toBeLessThanOrEqual(width - 44);
      expect(card.y + card.h).toBeLessThanOrEqual(height - 30);
      const { container, unmount } = render(<MemoryBackdrop width={width} height={height} worldline="steins_gate" />);
      const placed = [...container.querySelectorAll('svg.m-backdrop g[transform]')].map((g) => g.getAttribute('transform'));
      expect(placed).toContain(`translate(${Math.round(fig.x * 10) / 10} ${Math.round(fig.y * 10) / 10}) scale(${s})`);
      expect(placed).toContain(`translate(${card.x} ${card.y})`);
      unmount();
    }
  });

  it('draws the β sheet in its own ink', () => {
    const { container } = render(<MemoryBackdrop width={1920} height={1020} worldline="beta" />);
    expect(container.querySelector('svg.m-backdrop')).toHaveAttribute('data-worldline', 'beta');
  });
});
