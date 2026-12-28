/** What makes a drawn line chalk: a hand that wavers a little, the board's tooth, and the holes it leaves. For
 *  `filter: url(#ws2-chalk)`; whatever is drawn with it brings this along. */
export function ChalkGrain() {
  return (
    <svg className="ws2-chalk-grain" width="0" height="0" aria-hidden="true">
      <filter id="ws2-chalk" x="-8%" y="-25%" width="116%" height="150%">
        <feTurbulence type="fractalNoise" baseFrequency=".055" numOctaves="2" seed="3" result="hand" />
        <feDisplacementMap in="SourceGraphic" in2="hand" scale="2.6" result="drawn" />
        <feTurbulence type="fractalNoise" baseFrequency=".75" numOctaves="2" seed="4" result="tooth" />
        <feDisplacementMap in="drawn" in2="tooth" scale="1.7" result="rough" />
        <feTurbulence type="fractalNoise" baseFrequency=".62 .5" numOctaves="3" seed="11" />
        <feColorMatrix values="0 0 0 0 0  0 0 0 0 0  0 0 0 0 0  0 0 0 -3.9 2.95" result="holes" />
        <feComposite in="rough" in2="holes" operator="in" result="chalk" />
        <feGaussianBlur in="rough" stdDeviation="2.2" />
        <feComposite in2="holes" operator="in" />
        <feComponentTransfer result="dust"><feFuncA type="linear" slope=".22" /></feComponentTransfer>
        <feMerge><feMergeNode in="dust" /><feMergeNode in="chalk" /></feMerge>
      </filter>
    </svg>
  );
}
