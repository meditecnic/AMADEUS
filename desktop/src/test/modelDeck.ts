import { fireEvent, screen, within } from '@testing-library/react';

/** With the model deck open: another connection's tile on its rail, then the first model it lists (its default). */
export function chooseConnection(name: RegExp | string) {
  fireEvent.click(within(screen.getByRole('group', { name: '连接' })).getByRole('button', { name }));
  fireEvent.click(within(screen.getByRole('listbox', { name: '模型' })).getAllByRole('option')[0]);
}
