import { useState } from 'react';
import './butterfly.css';

/** β's empty conversation: a butterfly standing side-on on the composer's edge, facing her, opening its wings now and
 *  then. It flutters in from the left, off to the right once there is something to say, and in from the left again when
 *  the line is emptied. One specimen of the sheet, cut into the parts that move. */
export function RestingButterfly({ away }: { away: boolean }) {
  const [flight, setFlight] = useState<'here' | 'leaving' | 'gone'>(away ? 'gone' : 'here');
  const [landing, setLanding] = useState(0);
  if (away && flight === 'here') setFlight('leaving');
  if (!away && flight === 'gone') { setFlight('here'); setLanding(landing + 1); }
  if (flight === 'gone') return null;
  const flown = (event: { target: EventTarget; currentTarget: EventTarget }) => {
    if (flight === 'leaving' && event.target === event.currentTarget) setFlight('gone');
  };
  return (
    <span key={landing} className="ws2-fly" data-flight={flight} data-reduced-fade="transition" onAnimationEnd={flown} onTransitionEnd={flown}>
      <span className="path">
        {/* New parts for the way out: a wingbeat of the same name that has already run would not run again. */}
        <span key={flight} className="parts">
          <b className="shade" /><b className="wing far" /><b className="feelers" /><b className="body" /><b className="wing near" />
        </span>
      </span>
    </span>
  );
}
