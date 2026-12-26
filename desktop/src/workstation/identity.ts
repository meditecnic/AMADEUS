import type { IdentityMode } from '../components/SettingsModal';

/** The two people she tells apart, by the one name each has everywhere. One's own is the name given in the settings,
 *  where a line is signed with it; a list only says which of the two it was. */
export const identityName = (mode: IdentityMode, selfName = '') => (mode === 'self' ? selfName.trim() || 'SELF' : 'OKABE');
