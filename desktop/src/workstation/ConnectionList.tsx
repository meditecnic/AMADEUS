import type { ProviderMetadata } from '../components/ProviderControls';
import type { ChatCheckState } from './ConnectionCheck';

export type ConnectionLamp = 'ok' | 'manual' | 'idle' | 'checking' | 'bad' | 'key' | 'pending' | 'off';

export function connectionLamp(row: ProviderMetadata, check: ChatCheckState | undefined): ConnectionLamp {
  if (row.enabled === false) return 'off';
  if (row.credential_required && !row.configured) return 'key';
  if (row.selector_admission === 'pending') return 'pending';
  if (check?.status === 'checking') return 'checking';
  if (check?.status === 'failed') return 'bad';
  if (check?.status === 'ok') return 'ok';
  return row.selector_admission === 'manual' ? 'manual' : 'idle';
}
