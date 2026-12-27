// Lines, points and one translucent skin: no textures, no lights.
import { BEZEL_INK_MIX, BEZEL_PAPER_GAIN } from './theme';

/** Does the way from the eye `o` to the point `p` pass through the cone's skin first? Then `p` is behind it. */
const HIDDEN_BY = /* glsl */ `
uniform float uHc; uniform float uSlope;
float hiddenBy(vec3 o, vec3 p){
  vec3 d = p - o;
  vec3 q = o - vec3(0., -uHc, 0.);
  float k = uSlope * uSlope;
  float A = d.x * d.x + d.z * d.z - k * d.y * d.y;
  float B = 2. * (q.x * d.x + q.z * d.z - k * q.y * d.y);
  float C = q.x * q.x + q.z * q.z - k * q.y * q.y;
  if (abs(A) < 1e-7) return 0.;
  float disc = B * B - 4. * A * C;
  if (disc < 0.) return 0.;
  float sq = sqrt(disc);
  float t1 = (-B - sq) / (2. * A);
  float t2 = (-B + sq) / (2. * A);
  float y1 = o.y + d.y * t1, y2 = o.y + d.y * t2;
  if (t1 > 1e-3 && t1 < .996 && y1 > -uHc && y1 < .002) return 1.;
  if (t2 > 1e-3 && t2 < .996 && y2 > -uHc && y2 < .002) return 1.;
  return 0.;
}`;

/** Screen-space quads along 3D segments. Flags in iG.y: 1 engraving, 2 hidden-line test. */
export const LINE_VERT = /* glsl */ `
uniform vec2 uRes; uniform float uPx; uniform float uFlat;
uniform float uFogNear; uniform float uFogFar; uniform float uFogMin;
uniform float uFocus; uniform float uDim; uniform vec3 uLight; uniform vec3 uCam;
attribute vec3 iA; attribute vec3 iB; attribute vec4 iP; attribute vec2 iR; attribute vec2 iG; attribute vec3 iC;
varying float vSide; varying float vHalf; varying float vDist; varying float vKind;
varying float vAlpha; varying float vRev; varying vec3 vCol; varying float vHi; varying vec3 vWp; varying float vFlags;
void main(){
  vec3 a = iA; vec3 b = iB;
  a.y *= (1. - uFlat); b.y *= (1. - uFlat);
  vec4 ca = projectionMatrix * viewMatrix * vec4(a, 1.);
  vec4 cb = projectionMatrix * viewMatrix * vec4(b, 1.);
  vec2 d = cb.xy / cb.w * uRes * .5 - ca.xy / ca.w * uRes * .5;
  float L = length(d);
  d = L > 1e-4 ? d / L : vec2(1., 0.);
  float t = position.x; float side = position.y;
  vec4 c = mix(ca, cb, t);
  float hw = max(iP.x, .6) * uPx * .5;
  float w = hw + uPx;
  c.xy += (vec2(-d.y, d.x) * side * w + d * (t * 2. - 1.) * uPx * .5) / (uRes * .5) * c.w;
  gl_Position = c;
  vSide = side * w; vHalf = hw;
  vec3 wp = mix(a, b, t);
  vWp = wp; vFlags = iG.y;
  vDist = iP.w + t * length(iB - iA);
  vKind = iP.z; vRev = mix(iR.x, iR.y, t);
  float fog = mix(1., uFogMin, smoothstep(uFogNear, uFogFar, c.w));
  float dim = (uFocus > -.5 && iG.x > -.5 && abs(iG.x - uFocus) > .5) ? uDim : 1.;
  vHi = (uFocus > -.5 && abs(iG.x - uFocus) < .5) ? 1. : 0.;
  float shade = 1.;
  if (mod(iG.y, 2.) > .5) {
    vec2 rd = normalize(vec2(wp.x, wp.z) + 1e-5);
    vec3 nrm = normalize(vec3(rd.x, -.9, rd.y));
    shade = (.22 + .78 * max(0., dot(nrm, normalize(uLight)))) * mix(.35, 1., smoothstep(-.15, .25, dot(nrm, normalize(uCam - wp))));
  }
  vAlpha = iP.y * fog * dim * shade;
  vCol = iC;
}`;

export const LINE_FRAG = /* glsl */ `
uniform vec3 uCam; uniform float uFlat;
${HIDDEN_BY}
uniform float uReveal; uniform vec3 uHiCol; uniform float uDash; uniform float uOpacity; uniform float uPx;
varying float vSide; varying float vHalf; varying float vDist; varying float vKind;
varying float vAlpha; varying float vRev; varying vec3 vCol; varying float vHi; varying vec3 vWp; varying float vFlags;
void main(){
  if (vRev > uReveal) discard;
  float hid = (vFlags > .5 && uFlat < .5) ? hiddenBy(uCam, vWp) : 0.;
  float aa = 1. - smoothstep(vHalf - .5 * uPx, vHalf + .5 * uPx, abs(vSide));
  float m = 1.;
  float p = vDist * uDash;
  float fw = max(fwidth(p), 1e-4);
  if (vKind > .5 && vKind < 1.5) {
    float q = fract(p / 11.) * 11.;
    m = smoothstep(0., fw, q) * (1. - smoothstep(5. - fw, 5., q));
  } else if (vKind > 1.5 && vKind < 2.5) {
    float q = fract(p / 53.) * 53.;
    m = (q < 34. || (q > 41. && q < 46.)) ? 1. : 0.;
  } else if (vKind > 2.5) {
    m = fract(p / 5.) * 5. < 1.6 ? 1. : 0.;
  }
  if (hid > .5) {
    if (mod(vFlags, 2.) > .5) discard;
    m *= fract(p / 7.) * 7. < 3. ? .5 : 0.;
  }
  float a = aa * m * vAlpha * uOpacity;
  if (a < .004) discard;
  gl_FragColor = vec4(mix(vCol, uHiCol, vHi * .85), a);
}`;

/** One quad a day. iS: radius px, kind (0 talk, 1 fact, 2 fragment, 3 diary), arm, pinned. iT: index, order, found. */
export const STAR_VERT = /* glsl */ `
uniform vec2 uRes; uniform float uPx; uniform float uFlat;
uniform float uFogNear; uniform float uFogFar; uniform float uFogMin;
uniform float uFocus; uniform float uDim; uniform float uHover; uniform float uAppear; uniform float uLit;
attribute vec3 iPos; attribute vec4 iS; attribute vec3 iT;
uniform vec3 uCam;
${HIDDEN_BY}
varying vec2 vUv; varying float vR; varying float vKind; varying float vAlpha; varying float vPin; varying float vHid; varying float vFound;
void main(){
  vHid = uFlat < .5 ? hiddenBy(uCam, iPos) : 0.;
  vec3 p = iPos; p.y *= (1. - uFlat);
  vec4 c = projectionMatrix * viewMatrix * vec4(p, 1.);
  float found = uLit * iT.z;
  float r = iS.x * uPx * (1. + .4 * (abs(iT.x - uHover) < .5 ? 1. : 0.)) + found * 1.2 * uPx;
  float R = r + (iS.w > .5 ? 5. * uPx : 0.) + 2. * uPx;
  vec2 corner = position.xy * 2. - 1.;
  c.xy += corner * R / (uRes * .5) * c.w;
  gl_Position = c;
  vUv = corner * R; vR = r; vKind = iS.y; vPin = iS.w; vFound = found;
  float dim = (uFocus > -.5 && abs(iS.z - uFocus) > .5) ? uDim : 1.;
  dim *= mix(1., .3, uLit * (1. - iT.z));
  vAlpha = mix(1., uFogMin, smoothstep(uFogNear, uFogFar, c.w)) * dim * smoothstep(iT.y, iT.y + .06, uAppear);
}`;

export const STAR_FRAG = /* glsl */ `
uniform vec3 uInk; uniform vec3 uPaper; uniform vec3 uHer; uniform vec3 uPencil; uniform float uPx;
varying vec2 vUv; varying float vR; varying float vKind; varying float vAlpha; varying float vPin; varying float vHid; varying float vFound;
void main(){
  float d = vKind > 2.5 ? abs(vUv.x) + abs(vUv.y) : length(vUv);
  float aa = .75 * uPx;
  float a = 1. - smoothstep(vR - aa, vR + aa, d);
  vec3 col = uInk;
  if (vKind < .5) a *= .72;
  else if (vKind > 1.5 && vKind < 2.5) {
    float ring = 1. - smoothstep(.55 * uPx, .55 * uPx + aa, abs(d - vR));
    float fill = 1. - smoothstep(vR - aa, vR, d);
    col = mix(uPaper, uInk, ring / max(ring + fill * .9, 1e-3));
    a = max(ring, fill * .9);
  } else if (vKind > 2.5) col = uHer;
  if (vHid > .5) a = (vKind > 2.5 ? a : 1. - smoothstep(.5 * uPx, .5 * uPx + aa, abs(d - max(vR, 1.6 * uPx)))) * .5;
  if (vPin > .5) a = max(a, (1. - smoothstep(.5 * uPx, .5 * uPx + aa, abs(length(vUv) - (vR + 3.6 * uPx)))) * .55);
  if (vFound > .5) { col = uPencil; a = max(a, 1. - smoothstep(vR - aa, vR + aa, d)); }
  a *= vAlpha;
  if (a < .004) discard;
  gl_FragColor = vec4(col, a);
}`;

/** The table round the disc: a matte band that hides a little of what is under it. */
export const BEZEL_VERT = /* glsl */ `
varying vec3 vW;
void main(){ vW = position; gl_Position = projectionMatrix * viewMatrix * vec4(position.x, 0., position.z, 1.); }`;

export const BEZEL_FRAG = /* glsl */ `
uniform vec3 uPaper; uniform vec3 uInk; uniform float uHole; uniform float uDisk; uniform float uFlat;
varying vec3 vW;
void main(){
  float r = length(vW.xz);
  float aa = fwidth(r) * 1.2;
  float inDisk = 1. - smoothstep(uDisk - aa, uDisk + aa, r);
  float band = smoothstep(uHole - aa, uHole + aa, r) * inDisk;
  float a = (band * .5 + inDisk * (1. - band) * .04) * (1. - uFlat);
  if (a < .003) discard;
  gl_FragColor = vec4((uPaper * ${BEZEL_PAPER_GAIN} + uInk * ${BEZEL_INK_MIX}) * a, a);
}`;

/** The skin: months take turns light and dark, the edges gather light. */
export const SKIN_VERT = /* glsl */ `
uniform float uFlat; varying vec3 vW; varying vec3 vN;
void main(){ vec3 p = position; p.y *= (1. - uFlat); vW = position; vN = normal; gl_Position = projectionMatrix * viewMatrix * vec4(p, 1.); }`;

export const SKIN_RINGS = 64;

export const SKIN_FRAG = /* glsl */ `
uniform vec3 uInk; uniform vec3 uCam; uniform vec3 uLight;
uniform float uRings[${SKIN_RINGS}]; uniform float uNR; uniform float uThToday; uniform float uHc; uniform float uFlat; uniform float uA; uniform float uReveal;
varying vec3 vW; varying vec3 vN;
void main(){
  float th = uThToday * (1. + vW.y / uHc);
  float k = 0.;
  for (int i = 0; i < ${SKIN_RINGS}; i++) { if (float(i) >= uNR) break; if (uRings[i] < th) k += 1.; }
  vec3 n = normalize(vN);
  float facing = dot(n, normalize(uCam - vW));
  float lam = max(0., dot(n * sign(facing + 1e-4), normalize(uLight)));
  float a = (mod(k, 2.) > .5 ? 1. : .45) * (.55 + .45 * lam) + pow(1. - abs(facing), 3.) * .9;
  a *= uA * (1. - uFlat) * uReveal;
  if (facing < 0.) a *= .55;
  gl_FragColor = vec4(uInk * a, a);
}`;
