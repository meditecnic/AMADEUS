import { render } from '@testing-library/react';
import { describe, expect, it } from 'vitest';

import { plateGeometry } from './chartCoordinates';
import { MemoryBackdrop } from './MemoryBackdrop';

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

  it('draws the β sheet in its own ink', () => {
    const { container } = render(<MemoryBackdrop width={1920} height={1020} worldline="beta" />);
    expect(container.querySelector('svg.m-backdrop')).toHaveAttribute('data-worldline', 'beta');
  });
});
