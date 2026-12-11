import { fireEvent, screen, within } from '@testing-library/react';

/** With the model deck open: a connection's tile on its rail, by the connection's name, then one of the models it
 *  lists, by the model's name. */
export function chooseConnection(connection: RegExp | string, model: RegExp | string) {
  fireEvent.click(within(screen.getByRole('group', { name: '连接' })).getByRole('button', { name: connection }));
  fireEvent.click(within(screen.getByRole('listbox', { name: '模型' })).getByRole('option', { name: model }));
}

/** With the model deck open: the connections on its rail, by name, and which one is in use or lacks its key. With
 *  a single connection the deck has no rail, and there is nothing else to switch to: none. */
export function deckConnections() {
  const rail = screen.queryByRole('group', { name: '连接' });
  const tiles = rail ? within(rail).getAllByRole('button') : [];
  return tiles.map((tile) => ({ name: tile.getAttribute('aria-label') ?? '', note: tile.getAttribute('aria-description'), tile }));
}
