import './butterfly.css';

/** β's empty conversation: a butterfly on the composer's edge, opening its wings now and then. The first character sends
 *  it off; an emptied line brings it back. One specimen of the sheet, cut into the parts that move. */
export function RestingButterfly() {
  return (
    <span className="ws2-fly" data-reduced-fade="transition">
      <b className="shade" /><b className="feelers" /><b className="wing l" /><b className="wing r" /><b className="body" />
    </span>
  );
}
