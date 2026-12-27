// The funnel on the graphics card. `three` only carries the draw calls; what is drawn comes from build.ts.
import {
  BufferAttribute, BufferGeometry, Color, DoubleSide, InstancedBufferAttribute, InstancedBufferGeometry, Mesh, PlaneGeometry, Scene, ShaderMaterial, Vector3, WebGLRenderer,
  type IUniform,
} from 'three';
import { pack, type Seg } from './build';
import { rad, type ConeFrame } from './frame';
import type { Plan } from './layout';
import type { Painter } from './painter';
import { BEZEL_FRAG, BEZEL_VERT, LINE_FRAG, LINE_VERT, SKIN_FRAG, SKIN_RINGS, SKIN_VERT, STAR_FRAG, STAR_VERT } from './shaders';
import type { Theme } from './theme';

type Uniforms = Record<string, IUniform>;
type Part = 'bezel' | 'skin' | 'struct' | 'world' | 'points' | 'rim' | 'thread' | 'plumb';
const ORDER: Record<Part, number> = { skin: 5, struct: 10, world: 11, thread: 12, points: 13, bezel: 1, rim: 14, plumb: 15 };

const corners = (x0: number, y0: number) => {
  const g = new InstancedBufferGeometry();
  g.setAttribute('position', new BufferAttribute(new Float32Array([x0, y0, 0, 1, y0, 0, 1, 1, 0, x0, 1, 0]), 3));
  g.setIndex([0, 1, 2, 0, 2, 3]);
  return g;
};
const material = (vertexShader: string, fragmentShader: string, uniforms: Uniforms, solid = false) => new ShaderMaterial({
  vertexShader, fragmentShader, uniforms, transparent: true, depthTest: false, depthWrite: false, ...(solid ? { side: DoubleSide, premultipliedAlpha: true } : {}),
});

/** Software drawing goes to the 2D painter, which is quicker at it. */
const SOFTWARE = /swiftshader|llvmpipe|softpipe|microsoft basic render/i;

/** Null when this machine cannot, or would only pretend to. */
export function glPainter(canvas: HTMLCanvasElement, onLost: () => void): Painter | null {
  if (typeof WebGL2RenderingContext === 'undefined') return null;
  let renderer: WebGLRenderer;
  try {
    const gl = canvas.getContext('webgl2', { alpha: true, antialias: false, depth: false, stencil: false, premultipliedAlpha: true });
    if (!gl) return null;
    const info = gl.getExtension('WEBGL_debug_renderer_info');
    if (SOFTWARE.test(String(gl.getParameter(info ? info.UNMASKED_RENDERER_WEBGL : gl.RENDERER)))) return null;
    renderer = new WebGLRenderer({ canvas, context: gl, alpha: true, antialias: false });
  } catch { return null; }
  renderer.setClearColor(0x000000, 0);

  const scene = new Scene();
  const parts: Partial<Record<Part, Mesh<BufferGeometry, ShaderMaterial>>> = {};
  const shared = {
    uRes: { value: [1, 1] }, uPx: { value: 1 }, uFlat: { value: 0 }, uFogNear: { value: 3 }, uFogFar: { value: 6 }, uFogMin: { value: 0.45 },
    uLight: { value: new Vector3(-0.55, 0.75, 0.45) }, uCam: { value: new Vector3() }, uHc: { value: 1 }, uSlope: { value: 1 },
  };
  let plan: Plan | null = null;
  let index = new Map<string, number>();
  let shown: ReadonlySet<string> | null = null;

  const put = (name: Part, geometry: BufferGeometry | null, mat?: ShaderMaterial) => {
    const old = parts[name];
    if (old) { scene.remove(old); old.geometry.dispose(); old.material.dispose(); delete parts[name]; }
    if (!geometry || !mat) return;
    const mesh = new Mesh(geometry, mat);
    mesh.frustumCulled = false;
    mesh.renderOrder = ORDER[name];
    parts[name] = mesh;
    scene.add(mesh);
  };
  const lines = (name: Part, segs: readonly Seg[], uDash: number, hi: string) => {
    if (!segs.length) { put(name, null); return; }
    const packed = pack(segs);
    const g = corners(0, -1);
    for (const [key, size] of [['iA', 3], ['iB', 3], ['iP', 4], ['iR', 2], ['iG', 2], ['iC', 3]] as const) g.setAttribute(key, new InstancedBufferAttribute(packed[key], size));
    g.instanceCount = packed.count;
    put(name, g, material(LINE_VERT, LINE_FRAG, {
      ...shared, uReveal: { value: 2 }, uFocus: { value: -1 }, uDim: { value: 0.16 }, uHiCol: { value: new Color(hi) }, uDash: { value: uDash }, uOpacity: { value: 1 },
    }));
  };
  const points = (of: Plan, frame: ConeFrame, theme: Theme) => {
    const n = of.points.length;
    if (!n) { put('points', null); return; }
    const [pos, s, t] = [new Float32Array(n * 3), new Float32Array(n * 4), new Float32Array(n * 3)];
    of.points.forEach((point, i) => {
      pos.set(frame.pos(point.theta, point.phi), i * 3);
      s.set([of.dense ? Math.max(1.1, point.radius * 0.68) : point.radius, { talk: 0, fact: 1, fragment: 2, diary: 3 }[point.kind], point.arm, point.pinned ? 1 : 0], i * 4);
      t.set([i, i / n, 0], i * 3);
    });
    const g = corners(0, 0);
    g.setAttribute('iPos', new InstancedBufferAttribute(pos, 3));
    g.setAttribute('iS', new InstancedBufferAttribute(s, 4));
    g.setAttribute('iT', new InstancedBufferAttribute(t, 3));
    g.instanceCount = n;
    put('points', g, material(STAR_VERT, STAR_FRAG, {
      ...shared, uFocus: { value: -1 }, uDim: { value: 0.2 }, uHover: { value: -1 }, uAppear: { value: 2 }, uLit: { value: 0 },
      uInk: { value: new Color(theme.ink) }, uPaper: { value: new Color(theme.paper) }, uHer: { value: new Color(theme.her) }, uPencil: { value: new Color(theme.pencil) },
    }));
  };
  const skin = (of: Plan, frame: ConeFrame, theme: Theme) => {
    if (of.origin === null) { put('skin', null); return; }
    const [rows, cols] = [48, 120];
    const slope = frame.rToday / frame.hc;
    const len = Math.hypot(1, slope);
    const [pos, normal, idx]: number[][] = [[], [], []];
    for (let i = 0; i <= rows; i += 1) for (let j = 0; j <= cols; j += 1) {
      const phi = (j / cols) * 360;
      pos.push(...frame.pos((i / rows) * frame.thToday, phi));
      normal.push(Math.sin(rad(phi)) / len, -slope / len, Math.cos(rad(phi)) / len);
      if (i < rows && j < cols) { const a = i * (cols + 1) + j; const c = a + cols + 1; idx.push(a, c, a + 1, a + 1, c, c + 1); }
    }
    const g = new BufferGeometry();
    g.setAttribute('position', new BufferAttribute(new Float32Array(pos), 3));
    g.setAttribute('normal', new BufferAttribute(new Float32Array(normal), 3));
    g.setIndex(idx);
    const kept = of.rings.slice(-SKIN_RINGS).map((ring) => ring.theta);
    put('skin', g, material(SKIN_VERT, SKIN_FRAG, {
      uFlat: shared.uFlat, uCam: shared.uCam, uLight: shared.uLight, uInk: { value: new Color(theme.dots ? theme.struct : theme.ink) },
      uRings: { value: Array.from({ length: SKIN_RINGS }, (_, i) => kept[i] ?? 1e9) }, uNR: { value: kept.length },
      uThToday: { value: frame.thToday }, uHc: { value: frame.hc }, uA: { value: theme.skin }, uReveal: { value: 1 },
    }, true));
  };

  const lost = (event: Event) => { event.preventDefault(); onLost(); };
  canvas.addEventListener('webglcontextlost', lost);
  let accent = '#fff';
  return {
    setPlan(next, frame, theme, layers) {
      plan = next;
      index = new Map(next.points.map((point, i) => [point.key, i]));
      shown = null;
      accent = theme.acc;
      shared.uHc.value = frame.hc;
      shared.uSlope.value = frame.rToday / frame.hc;
      const plane = new PlaneGeometry(frame.rim * 2.2, frame.rim * 2.2);
      plane.rotateX(-Math.PI / 2);
      put('bezel', plane, material(BEZEL_VERT, BEZEL_FRAG, {
        uFlat: shared.uFlat, uPaper: { value: new Color(theme.paper) }, uInk: { value: new Color(theme.ink) }, uHole: { value: frame.rToday }, uDisk: { value: frame.rim },
      }, true));
      skin(next, frame, theme);
      lines('struct', layers.struct, 520, accent);
      lines('world', layers.world, 420, accent);
      lines('rim', layers.rim, 420, accent);
      points(next, frame, theme);
    },
    setOver({ thread, plumb }) { lines('thread', thread, 420, accent); lines('plumb', plumb, 420, accent); },
    resize(width, height, ratio) {
      renderer.setPixelRatio(ratio);
      renderer.setSize(width, height, false);
      shared.uRes.value = [width * ratio, height * ratio];
      shared.uPx.value = ratio;
    },
    draw(view) {
      shared.uFlat.value = view.flat;
      shared.uCam.value.copy(view.camera.position);
      shared.uFogNear.value = view.away - 0.9;
      shared.uFogFar.value = view.away + 1.4;
      const set = (name: Part, values: Record<string, unknown>) => {
        const uniforms = parts[name]?.material.uniforms;
        if (uniforms) for (const [key, value] of Object.entries(values)) uniforms[key].value = value;
      };
      set('struct', { uReveal: view.reveal.struct });
      set('skin', { uReveal: Math.min(1, view.reveal.struct) });
      set('world', { uReveal: view.reveal.world, uFocus: view.focus });
      set('rim', { uReveal: view.reveal.rim, uFocus: view.focus });
      set('thread', { uReveal: view.thread });
      set('plumb', { uOpacity: view.far });
      set('points', { uAppear: view.reveal.points, uFocus: view.focus, uHover: view.hover === null ? -1 : index.get(view.hover) ?? -1, uLit: view.lit ? 1 : 0 });
      if (shown !== view.lit && plan && parts.points) {
        shown = view.lit;
        const t = parts.points.geometry.getAttribute('iT') as InstancedBufferAttribute;
        plan.points.forEach((point, i) => t.setZ(i, view.lit?.has(point.key) ? 1 : 0));
        t.needsUpdate = true;
      }
      // Over the cone seen from above, under it seen from below.
      if (parts.bezel) parts.bezel.renderOrder = view.camera.position.y >= 0 ? 13.5 : 1;
      renderer.render(scene, view.camera);
    },
    dispose() {
      canvas.removeEventListener('webglcontextlost', lost);
      for (const name of Object.keys(parts) as Part[]) put(name, null);
      renderer.dispose();
      renderer.forceContextLoss();
    },
  };
}
