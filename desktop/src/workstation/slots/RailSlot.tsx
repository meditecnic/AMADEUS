import type { RefObject } from 'react';
import { MotionConfig } from 'motion/react';

import { HistorySidebar } from '../../components/HistorySidebar';
import type { IdentityMode } from '../../components/SettingsModal';
import type { WorkstationComposerHandle } from '../composer/WorkstationComposer';
import { wsTransition } from '../motionTokens';
import { nextConversationNumber } from '../numbering';
import { SideColumn, SideGrip } from '../SideGrip';
import type { ConversationManagerController } from '../useConversationManager';
import type { Rail } from './useRail';

/**
 * The conversation list's place in the workstation. The root keeps what is said and to whom; this passes it on and
 * tells the root what the person chose.
 */
export function RailSlot({ rail, conv, worldline, turns, speakingId, defaultIdentityMode, relocating, reducedMotion, inert, overlayRoot, composerRef }: {
  rail: Rail;
  conv: ConversationManagerController;
  worldline: 'steins_gate' | 'beta';
  turns: React.ComponentProps<typeof HistorySidebar>['conversationTurns'];
  speakingId: string | undefined;
  defaultIdentityMode: IdentityMode;
  relocating: boolean;
  reducedMotion: boolean;
  inert: boolean;
  overlayRoot: HTMLElement | null;
  composerRef: RefObject<WorkstationComposerHandle | null>;
}) {
  return (
    <>
      {/* Folding and opening the list is one short move, whatever starts it (#467). */}
      <SideColumn collapsed={rail.collapsed} reduced={reducedMotion} inert={inert} list={(folded) => (
        <MotionConfig transition={wsTransition(worldline, 'base')} reducedMotion="user">
        <HistorySidebar
          conversationTurns={turns}
          speakingId={speakingId}
          isCollapsed={folded}
          onToggle={() => rail.setCollapsed((v) => !v)}
          conversations={conv.conversations}
          nextNo={nextConversationNumber(conv.conversations, defaultIdentityMode)}
          activeId={conv.pendingConversation?.conversationId ?? conv.activeConversationId}
          searchResults={conv.searchResults}
          searchQuery={conv.conversationSearch}
          onSearchChange={conv.setConversationSearch}
          onPick={(conversation, byPointer) => composerRef.current?.turnTo(conversation.id, byPointer)}
          onSelect={(conversation) => {
            const turned = () => composerRef.current?.turned(conversation.id);
            if (relocating) { turned(); return; }
            if (window.innerWidth < 1240) {
              rail.setCollapsed(true);
              if (document.activeElement !== composerRef.current?.fieldElement()) rail.toggleRef.current?.focus({ preventScroll: true });
            }
            void conv.selectConversation(conversation).finally(turned);
          }}
          onNew={() => {
            if (relocating) return;
            const here = conv.activeConversationId;
            void conv.createConversation(defaultIdentityMode, { reuseEmpty: true }).then(async (made) => {
              // Already on the unused one: the note stirs and the cursor waits in the line, or the button looks dead.
              if (made.status !== 'created' || made.conversation.id !== here || !await made.entered) return;
              document.querySelector('.ws2-fly, .ws2-chalk-head')?.animate?.(
                [{ rotate: '0deg' }, { rotate: '1.6deg' }, { rotate: '-1deg' }, { rotate: '0deg' }],
                { duration: window.matchMedia?.('(prefers-reduced-motion: reduce)').matches ? 0 : 420, easing: 'ease-in-out' },
              );
              // The field takes the cursor only once it is drawn open again.
              requestAnimationFrame(() => composerRef.current?.fieldElement()?.focus({ preventScroll: true }));
            });
          }}
          onRename={(conversation, title) => conv.renameConversation(conversation, title)}
          onTogglePin={conv.toggleConversationPin}
          onDelete={(conversation) => { conv.requestDeleteConversation(conversation); }}
          onForget={(conversation) => { if (relocating) return; conv.setForgetError(null); conv.setForgetTarget(conversation); }}
          busy={relocating || (conv.conversationBusy && !conv.pendingConversation)}
          loadFailed={conv.conversationListFailed && conv.conversationListWorldline !== worldline}
          refreshFailed={conv.conversationListFailed && conv.conversationListWorldline === worldline}
          onRetry={() => { void conv.loadConversations().catch(() => undefined); }}
        />
        </MotionConfig>
      )} />
      <SideGrip
        root={overlayRoot}
        width={rail.width}
        collapsed={rail.collapsed}
        inert={inert}
        onWidth={rail.settleWidth}
        onCollapsed={rail.setCollapsed}
        onResizing={rail.setResizing}
      />
    </>
  );
}
