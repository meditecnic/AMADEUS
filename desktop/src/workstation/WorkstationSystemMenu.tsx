import type { ComponentProps, ReactNode, RefObject } from 'react';
import { AboutPanel } from './AboutPanel';
import { AssetPackGroup } from './AssetPackGroup';
import { ConnectionsPanel } from './ConnectionsPanel';
import { DataPanel, RelocationRestartBanner, type DataRelocationState } from './DataPanel';
import { SoundChannel, SystemMenu, type MenuSection } from './SystemMenu';
import { TrialGroup } from './TrialGroup';
import { UsagePanel } from './UsagePanel';
import { VoiceOutputGroup } from './VoiceOutputGroup';
import { WorldlinePanel } from './WorldlinePanel';

export interface SoundSettings {
  voiceVolume: number;
  onVoiceVolume: (value: number) => void;
  voiceOn: boolean;
  onVoiceOn: (on: boolean) => void;
  bgmVolume: number;
  onBgmVolume: (value: number) => void;
  bgmOn: boolean;
  onBgmOn: (on: boolean) => void;
  sfxVolume: number;
  onSfxVolume: (value: number) => void;
  sfxOn: boolean;
  onSfxOn: (on: boolean) => void;
}

export function WorkstationSystemMenu({
  open,
  mounted,
  section,
  onSection,
  onClose,
  returnFocusRef,
  updateMark,
  relocation,
  onRelocationChange,
  worldline,
  connections,
  sound,
  voiceOutput,
  usage,
  about,
  settings,
  character,
}: {
  open: boolean;
  mounted: boolean;
  section: MenuSection;
  onSection: (section: MenuSection) => void;
  onClose: () => void;
  returnFocusRef: RefObject<HTMLButtonElement | null>;
  updateMark: boolean;
  relocation: DataRelocationState | null;
  onRelocationChange: (state: DataRelocationState | null) => void;
  worldline: ComponentProps<typeof WorldlinePanel>;
  connections: ComponentProps<typeof ConnectionsPanel>;
  sound: SoundSettings;
  voiceOutput: ComponentProps<typeof VoiceOutputGroup>;
  usage: ComponentProps<typeof UsagePanel>;
  about: ComponentProps<typeof AboutPanel>;
  settings: ReactNode;
  character: ComponentProps<typeof AssetPackGroup>;
}) {
  return (
    <SystemMenu
      open={open}
      section={section}
      onSection={onSection}
      onClose={onClose}
      returnFocusRef={returnFocusRef}
      marks={updateMark ? { about: '有新版本' } : undefined}
    >
      {/* Fixed slots keep the embedded SettingsModal mounted across sections, so unsaved drafts survive. */}
      {mounted && (
      <div className="ws2-conn">
      {open && relocation && (
        <div className="ws2-conn-relocate">
          <RelocationRestartBanner state={relocation} onUpdate={onRelocationChange} />
        </div>
      )}
      <div className="ws2-conn-detail">
      <SystemMenu.Pane section="worldline">
        <WorldlinePanel {...worldline} />
      </SystemMenu.Pane>
      <SystemMenu.Pane section="connections">
        <ConnectionsPanel {...connections} />
      </SystemMenu.Pane>
      <SystemMenu.Pane section="sound">
        <div className="ws2-sound-panel">
          <SoundChannel
            name="角色语音"
            hint="红莉栖的日语语音"
            volume={sound.voiceVolume}
            onVolume={sound.onVoiceVolume}
            enabled={sound.voiceOn}
            onEnabled={sound.onVoiceOn}
          />
          <SoundChannel name="背景音乐" hint="BGM" volume={sound.bgmVolume} onVolume={sound.onBgmVolume} enabled={sound.bgmOn} onEnabled={sound.onBgmOn} />
          <SoundChannel name="界面音效" hint="送信 · 菜单 · 提示" volume={sound.sfxVolume} onVolume={sound.onSfxVolume} enabled={sound.sfxOn} onEnabled={sound.onSfxOn} />
          <VoiceOutputGroup {...voiceOutput} />
        </div>
      </SystemMenu.Pane>
      <SystemMenu.Pane section="data">
        <DataPanel relocation={relocation} onRelocationChange={onRelocationChange} />
      </SystemMenu.Pane>
      <SystemMenu.Pane section="usage">
        <UsagePanel {...usage} />
      </SystemMenu.Pane>
      <SystemMenu.Pane section="about">
        <AboutPanel {...about} />
      </SystemMenu.Pane>
      <SystemMenu.Pane section="character">
        <TrialGroup />
      </SystemMenu.Pane>
      <div className="ws2-settings-host" hidden={section !== 'character'}>
        {settings}
      </div>
      <SystemMenu.Pane section="character">
        <AssetPackGroup {...character} />
      </SystemMenu.Pane>
      </div>
      </div>
      )}
    </SystemMenu>
  );
}
