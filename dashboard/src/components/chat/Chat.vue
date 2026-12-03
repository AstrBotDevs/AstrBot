<template>
  <div
    v-if="props.active"
    class="chat-ui"
    :style="{
      '--astrbot-chat-sidebar-width': `${isMobile || isOnboardingWorkspace ? 0 : (isSidebarCollapsed ? 56 : sidebarWidth) + (pairedNavigation ? 56 : 0)}px`,
      '--astrbot-workbench-preferred-width': chatHeader.workbenchWidth ? `${chatHeader.workbenchWidth}px` : undefined,
    }"
    :class="{ 'is-dark': isDark, 'sidebar-collapsed': isSidebarCollapsed }"
  >
    <v-navigation-drawer
      v-if="!isOnboardingWorkspace"
      class="chat-sidebar"
      :class="{ collapsed: isSidebarCollapsed, 'sidebar-page-navigation': sidebarNavigation, 'chat-sidebar--paired': pairedNavigation, resizing: sidebarResizing }"
      :model-value="isMobile ? mobileDrawer.open : true"
      @update:model-value="isMobile && mobileDrawer.SET($event)"
      :permanent="!isMobile"
      :temporary="isMobile"
      :mobile-breakpoint="0"
      :rail="isSidebarCollapsed"
      :width="isMobile ? CHAT_SIDEBAR_WIDTH.default : sidebarWidth"
      :order="1"
      :rail-width="56"
      location="left"
      floating
    >
      <div class="sidebar-top">
        <div
          class="chat-sidebar-brand"
          :class="{ collapsed: isSidebarCollapsed }"
          data-tauri-drag-region
        >
          <div
            v-if="!isSidebarCollapsed"
            class="chat-sidebar-brand-title Outfit"
          >
            <ChatUILogo v-if="!pairedNavigation" class="chat-sidebar-brand-logo" />
            <span class="chat-sidebar-brand-copy">
              <span class="chat-sidebar-brand-name">{{ pairedNavigation ? t("core.navigation.chat") : "AstrBot" }}</span>
              <span v-if="!sidebarNavigation" class="chat-sidebar-brand-mode">ChatUI</span>
            </span>
          </div>
          <button
            v-if="isSidebarCollapsed"
            class="chat-sidebar-brand-toggle chat-sidebar-rail-btn"
            type="button"
            :aria-label="t('core.navigation.expandSidebar')"
            @click.stop="toggleChatSidebar"
          >
            <span class="chat-sidebar-rail-icon-stack">
              <ChatUILogo
                v-if="!pairedNavigation"
                class="chat-sidebar-brand-logo chat-sidebar-brand-logo--collapsed"
              />
              <PanelLeft :size="20" class="sidebar-panel-toggle-icon" />
            </span>
          </button>
          <v-btn
            v-else
            class="chat-sidebar-brand-toggle"
            icon
            rounded="sm"
            variant="text"
            :ripple="false"
            :aria-label="t('core.navigation.collapseSidebar')"
            @click.stop="toggleChatSidebar"
          >
            <PanelLeft :size="20" class="sidebar-panel-toggle-icon" />
          </v-btn>
        </div>

        <v-btn
          v-if="sidebarNavigation && !pairedNavigation"
          class="new-chat-btn sidebar-back-btn"
          :class="{ 'icon-only': isSidebarCollapsed }"
          variant="text"
          :icon="isSidebarCollapsed"
          :aria-label="t('core.navigation.backToNavigation')"
          @click="backToNavigation"
        >
          <ChevronLeft :size="20" :class="{ 'mr-2': !isSidebarCollapsed }" />
          <span v-if="!isSidebarCollapsed">{{ t('core.navigation.backToNavigation') }}</span>
          <v-tooltip v-if="isSidebarCollapsed" activator="parent" location="right"
            :text="t('core.navigation.backToNavigation')" :open-delay="0" />
        </v-btn>

        <button
          v-if="isSidebarCollapsed"
          class="new-chat-btn sidebar-provider-btn icon-only chat-sidebar-rail-btn"
          :class="{ 'sidebar-workspace-btn--active': isProviderWorkspace }"
          type="button"
          :title="tm('actions.providerConfig')"
          @click="openProviderWorkspace()"
        >
          <Box :size="18" class="sidebar-action-icon" />
        </button>
        <v-btn
          v-else
          class="new-chat-btn sidebar-provider-btn"
          :class="{ 'sidebar-workspace-btn--active': isProviderWorkspace }"
          variant="text"
          @click="openProviderWorkspace()"
        >
          <Box :size="18" class="sidebar-action-icon mr-2" />
          <span>{{ tm("actions.providerConfig") }}</span>
        </v-btn>

        <button
          v-if="isSidebarCollapsed"
          class="new-chat-btn icon-only chat-sidebar-rail-btn"
          type="button"
          :title="tm('actions.newChat')"
          @click="startNewChat"
        >
          <SquarePen :size="18" class="sidebar-action-icon" />
        </button>
        <v-btn v-else class="new-chat-btn" variant="text" @click="startNewChat">
          <SquarePen :size="18" class="sidebar-action-icon mr-2" />
          <span>{{ tm("actions.newChat") }}</span>
        </v-btn>
      </div>

      <div
        v-if="!isSidebarCollapsed"
        ref="sidebarContent"
        class="sidebar-content"
        @scroll.passive="loadMoreSessions"
      >
        <ProjectList
          ref="sidebarProjects"
          :projects="projects"
          :project-sessions="projectSessionsById"
          :loading-project-ids="loadingProjectSessionIds"
          :selected-project-id="selectedProjectId"
          :active-session-id="currSessionId"
          :is-session-running="isSessionRunning"
          @create-project="openCreateProjectDialog"
          @edit-project="openEditProjectDialog"
          @delete-project="handleDeleteProject"
          @toggle-project="handleProjectToggle"
          @select-project="selectProject"
          @select-session="selectProjectSession"
          @edit-session-title="editProjectSessionTitle"
          @delete-session="deleteProjectSession"
        />

        <section class="sidebar-section session-list">
          <div class="sidebar-section-header">
            <button
              type="button"
              class="session-section-toggle"
              :aria-expanded="sessionsExpanded"
              @click="sessionsExpanded = !sessionsExpanded"
            >
              <span>{{ tm("conversation.title") }}</span>
              <ChevronDown
                v-if="sessionsExpanded"
                class="expanded-chevron"
                :size="16"
                aria-hidden="true"
              />
              <ChevronRight v-else :size="16" aria-hidden="true" />
            </button>
          </div>
          <div
            v-for="session in sidebarSessions"
            v-show="sessionsExpanded"
            :key="session.session_id"
            class="session-item"
            :class="{
              active:
                !isProviderWorkspace &&
                !isOnboardingWorkspace &&
                currSessionId === session.session_id,
              running: isSessionRunning(session.session_id),
            }"
            role="button"
            tabindex="0"
            @click="selectSession(session.session_id)"
            @keydown.enter="selectSession(session.session_id)"
            @keydown.space.prevent="selectSession(session.session_id)"
          >
            <span class="session-title">{{ sessionTitle(session) }}</span>
            <div class="session-actions" @click.stop>
              <v-btn
                icon
                size="x-small"
                variant="text"
                class="session-action-btn"
                :title="tm('conversation.editDisplayName')"
                @click="editSidebarSessionTitle(session)"
              >
                <Pencil :size="15" />
              </v-btn>
              <v-btn
                icon
                size="x-small"
                variant="text"
                class="session-action-btn"
                :title="tm('actions.deleteChat')"
                @click="deleteSidebarSession(session)"
              >
                <Trash2 :size="15" />
              </v-btn>
            </div>
            <v-progress-circular
              v-if="isSessionRunning(session.session_id)"
              class="session-progress"
              indeterminate
              size="16"
              width="2"
            />
          </div>
          <v-progress-linear
            v-if="sessionsExpanded && sessionsPagination.loading"
            color="primary"
            height="2"
            indeterminate
            :aria-label="tm('conversation.loading')"
          />
          <ChatLoadError
            v-if="sessionsExpanded && sessionsPagination.error"
            :message="tm('conversation.loadFailed')"
            :loading="sessionsPagination.loading"
            @retry="getSessions(sessionsPagination.append)"
          />
        </section>
      </div>

      <div class="sidebar-footer">
        <v-btn
          class="settings-btn"
          :class="{ 'icon-only': isSidebarCollapsed }"
          variant="text"
          :icon="isSidebarCollapsed"
          :aria-label="t('core.common.settings')"
          @click="settingsOpen = true"
        >
          <Settings
            :size="20"
            :class="['sidebar-action-icon', { 'mr-2': !isSidebarCollapsed }]"
          />
          <span v-if="!isSidebarCollapsed">{{
            t("core.common.settings")
          }}</span>
        </v-btn>
      </div>
      <div
        v-if="!isMobile && !isSidebarCollapsed"
        class="chat-sidebar-resize-handle"
        role="separator"
        tabindex="0"
        aria-orientation="vertical"
        :aria-label="tm('actions.resizeSidebar')"
        :aria-valuenow="sidebarWidth"
        :aria-valuemin="CHAT_SIDEBAR_WIDTH.min"
        :aria-valuemax="sidebarMaxWidth"
        @pointerdown="startSidebarResize"
        @pointermove="resizeSidebar"
        @pointerup="sidebarResizing = false"
        @pointercancel="sidebarResizing = false"
        @lostpointercapture="sidebarResizing = false"
        @dblclick="customizer.SET_CHAT_SIDEBAR_WIDTH(CHAT_SIDEBAR_WIDTH.default)"
        @keydown.left.prevent="setSidebarWidth(sidebarWidth - 24)"
        @keydown.right.prevent="setSidebarWidth(sidebarWidth + 24)"
      />
    </v-navigation-drawer>

    <ChatSettingsDialog
      v-model="settingsOpen"
      v-model:enable-streaming="enableStreaming"
      v-model:enable-reasoning="enableReasoning"
      v-model:send-shortcut="sendShortcut"
      v-model:transport-mode="transportMode"
      v-model:stt-provider="selectedSttProvider"
      :stt-providers="sttProviders"
      @configure-stt="openProviderWorkspace('speech_to_text')"
    />

    <main
      class="chat-main"
      :class="{
        'empty-chat': isEmptyChat,
        'has-side-panel':
          workbenchVisible ||
          threadPanelOpen ||
          refsSidebarOpen ||
          chatHeader.workspaceFilesOpen,
      }"
      v-on="dragEvents"
    >
      <transition name="drop-fade">
        <div
          v-if="isDragging && !isProviderWorkspace && !isOnboardingWorkspace"
          class="chat-drop-overlay"
        >
          <div class="chat-drop-overlay-content">
            <v-icon size="48" color="primary">mdi-cloud-upload</v-icon>
            <span class="chat-drop-text">{{ tm("input.dropToUpload") }}</span>
          </div>
        </div>
      </transition>
      <section v-if="isProviderWorkspace" class="provider-workspace-shell">
        <ProviderChatCompletionPanel
          v-if="providerWorkspaceType === 'chat_completion'"
          class="provider-workspace-page"
          :show-border="false"
        />
        <ProviderPage
          v-else
          class="provider-workspace-page"
          :default-tab="providerWorkspaceType"
          embedded
        />
      </section>

      <section v-else-if="isOnboardingWorkspace" class="onboarding-workspace-shell">
        <OnboardingSetup
          :key="onboardingMountKey"
          @model-saved="handleOnboardingModelSaved"
          @session-created="handleOnboardingSessionCreated"
        />
      </section>

      <ProjectView
        v-else-if="selectedProject"
        :project="selectedProject"
        :sessions="projectSessions"
        @select-session="selectProjectSession"
        @edit-session-title="editProjectSessionTitle"
        @delete-session="deleteProjectSession"
      >
        <section class="project-composer-shell">
          <ChatInput
            ref="inputRef"
            v-model:prompt="draft"
            :staged-images-url="stagedImagesUrl"
            :staged-audio-url="stagedAudioUrl"
            :staged-files="stagedNonImageFiles"
            :disabled="sending"
            :is-recording="isRecording"
            :recording-mode="recordingMode"
            :voice-busy="voiceBusy"
            :audio-levels="audioLevels"
            :is-running="
              Boolean(currSessionId && isSessionRunning(currSessionId))
            "
            :token-usage="tokenUsageIndicator"
            :session-id="currSessionId || null"
            :current-session="currentSession"
            :reply-to="chatInputReplyTarget"
            :send-shortcut="sendShortcut"
            :show-provider-selector="false"
            :reasoning-effort="currentReasoningEffort.effort"
            :reasoning-effort-levels="currentReasoningEffort.levels"
            :failed-uploads="failedUploadViews"
            :active-uploads="activeUploadViews"
            :placeholder="tm('input.projectPlaceholder')"
            @send="sendCurrentMessage"
            @stop="stopCurrentSession"
            @update:reasoning-effort="setReasoningEffort"
            @config-changed="handleChatConfigChanged"
            @remove-image="removeImage"
            @remove-audio="removeAudio"
            @remove-file="removeFile"
            @retry-failed-upload="retryFailedUpload"
            @discard-failed-upload="discardFailedUpload"
            @cancel-active-upload="cancelActiveUpload"
            @start-recording="startRecording"
            @stop-recording="stopRecording"
            @cancel-recording="cancelRecording"
            @paste-image="handlePaste"
            @file-select="handleFilesSelected"
            @clear-reply="replyTarget = null"
          />
        </section>
      </ProjectView>

      <div
        v-else
        class="conversation-stack"
        :class="{ 'is-empty': isEmptyChat }"
      >
        <Teleport to="#chat-workbench-header">
          <button
            v-if="!workbenchVisible"
            type="button"
            class="workbench-launcher"
            :title="tm('workbench.title')"
            :aria-label="tm('workbench.title')"
            @click="workbench?.tabs.length ? (workbench.open = true) : openWorkbenchPage()"
          >
            <PanelRightOpen :size="18" />
          </button>
        </Teleport>
        <v-progress-linear
          v-if="activeSessionPagination?.loading"
          class="history-loading"
          color="primary"
          height="2"
          indeterminate
          absolute
          location="top"
          :aria-label="tm('history.loading')"
        />
        <section
          ref="messagesContainer"
          class="messages-panel"
          :class="{ 'history-anchor-locked': suppressAutoScroll }"
          tabindex="0"
          @scroll="handleMessagesScroll"
          @wheel.passive="handleMessagesInteraction"
          @touchstart.passive="handleMessagesInteraction"
          @touchmove.passive="handleMessagesInteraction"
          @pointerdown="handleMessagesInteraction"
          @keydown="handleMessagesInteraction"
        >
          <div v-if="loadingMessages" class="center-state">
            <v-progress-circular indeterminate size="32" width="3" />
          </div>

          <div
            v-else-if="!activeMessages.length && activeSessionPagination?.error"
            class="welcome-state"
          >
            <ChatLoadError
              :message="tm('history.loadFailed')"
              :loading="loadingMessages"
              @retry="retryCurrentSessionLoad"
            />
          </div>

          <div v-else-if="!activeMessages.length" class="welcome-state">
            <div class="welcome-title">{{ tm("welcome.title") }}</div>
          </div>

          <div
            v-if="!loadingMessages && activeMessages.length"
            ref="messagesContent"
            class="messages-list-shell"
          >
            <ChatLoadError
              v-if="activeSessionPagination?.error"
              class="history-load-error"
              :message="tm('history.loadEarlierFailed')"
              :loading="activeSessionPagination.loading"
              @retry="retryCurrentSessionLoad"
            />
            <ChatMessageList
              v-model:edit-draft="messageEditDraft"
              :messages="activeMessages"
              :is-dark="isDark"
              :is-message-streaming="isMessageStreaming"
              :enable-edit="
                !Boolean(currSessionId && isSessionRunning(currSessionId))
              "
              enable-regenerate
              enable-thread-selection
              :manage-refs-sidebar="false"
              :editing-message-id="editingMessage?.id || null"
              :saving-edit="savingMessageEdit"
              @open-edit="openMessageEdit"
              @cancel-edit="cancelMessageEdit"
              @save-edit="saveMessageEdit"
              @regenerate="handleRegenerateMessage"
              @regenerate-with-model="handleRegenerateMessage"
              @select-bot-text="handleBotTextSelection"
              @open-thread="openThreadPanel"
              @open-refs="openRefsSidebar"
              @button-click="handleButtonClick"
              @configure-models="openProviderWorkspace()"
            />
          </div>
        </section>

        <section ref="composerShell" class="composer-shell">
          <button
            v-if="isAwayFromBottom && !shouldStickToBottom"
            class="scroll-to-bottom"
            type="button"
            :aria-label="tm('actions.scrollToBottom')"
            :title="tm('actions.scrollToBottom')"
            @click="scrollToBottom(true)"
          >
            <span
              v-if="currSessionId && isSessionRunning(currSessionId)"
              class="scroll-running-dots"
              aria-hidden="true"
            >
              <span v-for="dot in 3" :key="dot" />
            </span>
            <ArrowDown
              v-else
              :size="20"
              :stroke-width="1.75"
              aria-hidden="true"
            />
          </button>
          <ChatInput
            ref="inputRef"
            v-model:prompt="draft"
            :staged-images-url="stagedImagesUrl"
            :staged-audio-url="stagedAudioUrl"
            :staged-files="stagedNonImageFiles"
            :disabled="sending"
            :is-recording="isRecording"
            :recording-mode="recordingMode"
            :voice-busy="voiceBusy"
            :audio-levels="audioLevels"
            :is-running="
              Boolean(currSessionId && isSessionRunning(currSessionId))
            "
            :token-usage="tokenUsageIndicator"
            :session-id="currSessionId || null"
            :current-session="currentSession"
            :reply-to="chatInputReplyTarget"
            :send-shortcut="sendShortcut"
            :show-provider-selector="false"
            :reasoning-effort="currentReasoningEffort.effort"
            :reasoning-effort-levels="currentReasoningEffort.levels"
            :failed-uploads="failedUploadViews"
            :active-uploads="activeUploadViews"
            :placeholder="
              activeProject ? tm('input.projectPlaceholder') : undefined
            "
            @send="sendCurrentMessage"
            @stop="stopCurrentSession"
            @update:reasoning-effort="setReasoningEffort"
            @config-changed="handleChatConfigChanged"
            @remove-image="removeImage"
            @remove-audio="removeAudio"
            @remove-file="removeFile"
            @retry-failed-upload="retryFailedUpload"
            @discard-failed-upload="discardFailedUpload"
            @cancel-active-upload="cancelActiveUpload"
            @start-recording="startRecording"
            @stop-recording="stopRecording"
            @cancel-recording="cancelRecording"
            @paste-image="handlePaste"
            @file-select="handleFilesSelected"
            @clear-reply="replyTarget = null"
          />
        </section>
      </div>
    </main>

    <div
      v-if="threadSelection.visible"
      class="thread-selection-action"
      :style="{
        left: `${threadSelection.left}px`,
        top: `${threadSelection.top}px`,
      }"
    >
      <button
        class="thread-selection-button"
        type="button"
        :disabled="threadSelection.message?.can_fork === false"
        :title="
          threadSelection.message?.can_fork === false
            ? tm(
                `history.${
                  threadSelection.message?.fork_unavailable_reason ||
                  'context_unavailable'
                }`,
              )
            : tm('thread.askInThread')
        "
        :aria-label="
          threadSelection.message?.can_fork === false
            ? tm(
                `history.${
                  threadSelection.message?.fork_unavailable_reason ||
                  'context_unavailable'
                }`,
              )
            : tm('thread.askInThread')
        "
        @click="createThreadFromSelection"
      >
        {{ tm("thread.askInThread") }}
      </button>
    </div>

    <ProjectDialog
      v-model="projectDialogOpen"
      :project="editingProject"
      :error-message="projectDialogError"
      :saving="savingProject"
      @save="saveProject"
    />
    <v-dialog v-model="sessionTitleDialogOpen" max-width="420">
      <v-card>
        <v-card-title class="text-h3 pa-4 pb-0 pl-6">
          {{ tm("conversation.editDisplayName") }}
        </v-card-title>
        <v-card-text>
          <v-text-field
            v-model="sessionTitleDraft"
            :label="tm('conversation.displayName')"
            variant="outlined"
            density="comfortable"
            hide-details
            autofocus
            @keydown.enter="saveSessionTitleDialog"
          />
        </v-card-text>
        <v-card-actions>
          <v-spacer />
          <v-btn variant="text" @click="sessionTitleDialogOpen = false">
            {{ t("core.common.cancel") }}
          </v-btn>
          <v-btn
            color="primary"
            variant="tonal"
            :loading="savingSessionTitle"
            @click="saveSessionTitleDialog"
          >
            {{ t("core.common.save") }}
          </v-btn>
        </v-card-actions>
      </v-card>
    </v-dialog>
    <ThreadPanel
      v-model="threadPanelOpen"
      :thread="activeThread"
      :is-dark="isDark"
      :deleting="deletingThread"
      :get-provider-selection="getSelectedProviderSelection"
      :get-reasoning-effort="getThreadReasoningEffort"
      @config-resolved="handleThreadConfigResolved"
      @delete="deleteThread"
      @configure-models="openProviderWorkspace()"
    />
    <ChatWorkbench
      v-if="workbench?.tabs.length"
      :open="workbenchVisible"
      :session-id="currSessionId"
      header-target="#chat-workbench-header"
      :tabs="workbench.tabs"
      :active-id="workbench.activeId"
      :is-dark="isDark"
      @select="workbench.activeId = $event"
      @close-tab="closeWorkbenchTab"
      @resize="chatHeader.workbenchWidth = $event"
      @new-tab="openWorkbenchPage()"
      @open-page="openWorkbenchPage"
      @close="workbench.open = false"
    />
    <RefsSidebar v-model="refsSidebarOpen" :refs="selectedRefs" />
    <WorkspaceFilesPanel
      :model-value="chatHeader.workspaceFilesOpen"
      :project-id="activeProject?.project_id || ''"
      :workspace-type="activeProject?.workspace_type || 'session'"
      :session-id="
        sessionProject?.project_id === activeProject?.project_id
          ? currSessionId || undefined
          : undefined
      "
      @update:model-value="chatHeader.SET_WORKSPACE_FILES_OPEN"
    />
  </div>
</template>

<script setup lang="ts">
import {
  computed,
  defineAsyncComponent,
  markRaw,
  nextTick,
  onBeforeUnmount,
  onMounted,
  onUnmounted,
  provide,
  reactive,
  ref,
  toRef,
  watch,
} from "vue";
import { useRoute, useRouter } from "vue-router";
import { useDisplay } from "vuetify";
import { isAxiosError } from "axios";
import {
  ArrowDown,
  ChevronLeft,
  ChevronDown,
  ChevronRight,
  Box,
  PanelLeft,
  PanelRightOpen,
  Pencil,
  Settings,
  SquarePen,
  Trash2,
} from "@lucide/vue";
import { chatApi, configProfileApi } from "@/api/v1";
import ChatSettingsDialog from "@/components/chat/ChatSettingsDialog.vue";
import ChatToolbarContext from "@/components/chat/ChatToolbarContext.vue";
import ProjectDialog, {
  type ProjectFormData,
} from "@/components/chat/ProjectDialog.vue";
import ProjectList, { type Project } from "@/components/chat/ProjectList.vue";
import ProjectView from "@/components/chat/ProjectView.vue";
import ChatInput from "@/components/chat/ChatInput.vue";
import ChatMessageList from "@/components/chat/ChatMessageList.vue";
import ChatUILogo from "@/components/chat/ChatUILogo.vue";
import type { RegenerateModelSelection } from "@/components/chat/RegenerateMenu.vue";
import ChatLoadError from "@/components/chat/ChatLoadError.vue";
import ThreadPanel from "@/components/chat/ThreadPanel.vue";
import ChatWorkbench from "@/components/chat/ChatWorkbench.vue";
import { workbenchChatKey } from "@/utils/chatViews";
import { chatPreferences } from "@/utils/chatPreferences";
import { getStoredSelectedChatConfigId } from "@/utils/chatConfigBinding";
import { resolveReasoningEffort } from "@/utils/reasoningEffort";
import { useChatWorkbench } from "@/composables/useChatWorkbench";
import WorkspaceFilesPanel from "@/components/chat/WorkspaceFilesPanel.vue";
import RefsSidebar from "@/components/chat/message_list_comps/RefsSidebar.vue";
import { useSessions, type Session } from "@/composables/useSessions";
import {
  useMessages,
  type ChatRecord,
  type ChatThread,
  type MessagePart,
  type TransportMode,
} from "@/composables/useMessages";
import { useMediaHandling } from "@/composables/useMediaHandling";
import { useChatVoice } from "@/composables/useChatVoice";
import { useProjects } from "@/composables/useProjects";
import { useDragUpload } from "@/composables/useDragUpload";
import type { ProviderConfig } from "@/composables/useProviderCatalog";
import { useProviderModelSelection } from "@/composables/useProviderModelSelection";
import { useChatHeaderStore } from "@/stores/chatHeader";
import { useHeaderContextStore } from "@/stores/headerContext";
import { useMobileDrawerStore } from "@/stores/mobileDrawer";
import { CHAT_SIDEBAR_WIDTH, chatSidebarWidthFor, useCustomizerStore } from "@/stores/customizer";
import ProviderPage from "@/views/ProviderPage.vue";
import ProviderChatCompletionPanel from "@/components/provider/ProviderChatCompletionPanel.vue";
const OnboardingSetup = defineAsyncComponent(
  () => import("@/components/onboarding/OnboardingSetup.vue"),
);
import { useI18n, useModuleI18n } from "@/i18n/composables";
import { askForConfirmation, useConfirmDialog } from "@/utils/confirmDialog";
import { contextLimit, formatTokenCount } from "@/utils/providerMetadata";
import { useToast } from "@/utils/toast";
import { readChatDraft, writeChatDraft } from "@/utils/chatDraftStorage";

const props = withDefaults(
  defineProps<{ chatboxMode?: boolean; active?: boolean }>(),
  {
    chatboxMode: false,
    active: true,
  },
);

const route = useRoute();
const router = useRouter();
const chatHeader = useChatHeaderStore();
const headerContext = useHeaderContextStore();
const mobileDrawer = useMobileDrawerStore();

/* Project the chat toolbar context (model selector + session title) into the
   top toolbar only while the chat page is actually visible. */
watch(
  () => props.active,
  (active) =>
    headerContext.SET_COMPONENT(active ? markRaw(ChatToolbarContext) : null),
  { immediate: true },
);
onUnmounted(() => headerContext.SET_COMPONENT(null));
const customizer = useCustomizerStore();
const sidebarNavigation = computed(() => customizer.chatNavigationInSidebar && !props.chatboxMode);
const { t } = useI18n();
const { tm } = useModuleI18n("features/chat");
const { tm: welcomeTm } = useModuleI18n("features/welcome");
const confirmDialog = useConfirmDialog();
const toast = useToast();
const {
  sessions,
  sessionsPagination,
  currSessionId,
  getSessions,
  newSession,
  newChat,
  deleteSession,
  updateSessionTitle,
} = useSessions(props.chatboxMode);
const {
  projects,
  selectedProjectId,
  getProjects,
  createProject,
  updateProject,
  deleteProject: deleteProjectById,
  addSessionToProject,
  getProjectSessions,
} = useProjects();

const {
  stagedFiles,
  stagedImagesUrl,
  stagedAudioUrl,
  stagedNonImageFiles,
  failedUploadViews,
  activeUploadViews,
  processAndUploadImage,
  processAndUploadFile,
  handlePaste,
  removeImage,
  removeAudio,
  removeFile,
  retryFailedUpload,
  discardFailedUpload,
  cancelActiveUpload,
  clearStaged,
  cleanupMediaCache,
} = useMediaHandling();

const { isDragging, dragEvents } = useDragUpload((files) => {
  if (isProviderWorkspace.value || isOnboardingWorkspace.value) return;
  handleFilesSelected(files);
});

type WorkspaceView = "chat" | "providers" | "onboarding";

const activeWorkspace = ref<WorkspaceView>(
  getRouteSessionId() === "models"
    ? "providers"
    : getRouteSessionId() === "onboarding"
      ? "onboarding"
      : "chat",
);
const onboardingMountKey = ref(0);
const projectDialogOpen = ref(false);
const editingProject = ref<Project | null>(null);
const projectDialogError = ref("");
const savingProject = ref(false);
const sessionTitleDialogOpen = ref(false);
const sessionTitleDraft = ref("");
const editingSessionTitleId = ref("");
const refreshProjectSessionsAfterTitleSave = ref(false);
const savingSessionTitle = ref(false);
const messageEditDraft = ref("");
const editingMessage = ref<ChatRecord | null>(null);
const savingMessageEdit = ref(false);
const projectSessions = ref<Session[]>([]);
const projectSessionsById = ref<Record<string, Session[]>>({});
const loadingProjectSessionIds = ref<string[]>([]);
const loadingSessions = ref(false);
const draft = ref(readChatDraft(currSessionId.value));
const selectedTokenProviderId = ref("");
const messagesContainer = ref<HTMLElement | null>(null);
const sidebarContent = ref<HTMLElement | null>(null);
const sessionsExpanded = ref(chatPreferences().global.sessionsExpanded !== false);

watch(sessionsExpanded, (expanded) => {
  chatPreferences((preferences) => {
    preferences.global.sessionsExpanded = expanded;
  });
});

const sidebarProjects = ref<InstanceType<typeof ProjectList> | null>(null);
const sidebarProjectElement = computed<HTMLElement | null>(
  () => sidebarProjects.value?.$el || null,
);
const messagesContent = ref<HTMLElement | null>(null);
const composerShell = ref<HTMLElement | null>(null);
const inputRef = ref<InstanceType<typeof ChatInput> | null>(null);
const shouldStickToBottom = ref(true);
const autoScrollPaused = ref(false);
const suppressAutoScroll = ref(false);
const LOAD_EARLIER_SCROLL_THRESHOLD = 120;
const isAwayFromBottom = ref(false);
let lastMessagesScrollTop = 0;
let lastMessagesScrollHeight = 0;
let lastMessagesClientHeight = 0;
let touchScrollY = 0;
let scrollIntent = 0;
let autoScrollFrame: number | null = null;
const replyTarget = ref<ChatRecord | null>(null);
const threadPanelOpen = ref(false);
const activeThread = ref<ChatThread | null>(null);
const deletingThread = ref(false);
const refsSidebarOpen = ref(false);
const selectedRefs = ref<Record<string, unknown> | null>(null);
const threadSelection = reactive<{
  visible: boolean;
  left: number;
  top: number;
  message: ChatRecord | null;
  selectedText: string;
}>({
  visible: false,
  left: 0,
  top: 0,
  message: null,
  selectedText: "",
});
const settingsOpen = ref(false);
const enableStreaming = ref(true);
const enableReasoning = ref(true);
// Persisted manual reasoning effort; it applies only when the model supports it.
const manualReasoningEffort = ref(
  chatPreferences().global.reasoningEffort || "",
);
const sendShortcut = ref<"enter" | "shift_enter">("enter");
const DRAFT_SAVE_DELAY_MS = 300;
let activeDraftSessionId = currSessionId.value;
let draftSaveTimer: number | null = null;
let chatResizeObserver: ResizeObserver | null = null;
let chatMutationObserver: MutationObserver | null = null;
const {
  mode: recordingMode,
  busy: voiceBusy,
  levels: audioLevels,
  isRecording,
  sttProviders,
  selectedSttProvider,
  loadProviders: loadSttProviders,
  start: startRecording,
  finish: stopRecording,
  cancel: cancelRecording,
} = useChatVoice({
  draft,
  stagedFiles,
  contextKey: () =>
    `${currSessionId.value}:${selectedProjectId.value}:${activeWorkspace.value}:${props.active}`,
  send: sendCurrentMessage,
  configureStt: () => { void openProviderWorkspace("speech_to_text"); },
});
watch(settingsOpen, (open) => {
  if (open) void loadSttProviders();
});
const { smAndDown: isMobile, width: viewportWidth } = useDisplay();

const pairedNavigation = computed(() => sidebarNavigation.value && !isMobile.value);
// The widest sidebar this viewport allows, and the width shown now.
const sidebarMaxWidth = computed(() =>
  chatSidebarWidthFor(
    CHAT_SIDEBAR_WIDTH.max,
    viewportWidth.value,
    pairedNavigation.value ? 56 : 0,
  ),
);
const sidebarWidth = computed(() =>
  Math.min(customizer.chatSidebarWidth, sidebarMaxWidth.value),
);

const isSidebarCollapsed = computed(
  () => !isMobile.value && customizer.chatSidebarCollapsed,
);
const isProviderWorkspace = computed(
  () => activeWorkspace.value === "providers",
);
const isOnboardingWorkspace = computed(
  () => activeWorkspace.value === "onboarding",
);

const providerWorkspaceType = computed(() =>
  route.query.type === "speech_to_text" || route.query.type === "text_to_speech"
    ? route.query.type
    : "chat_completion",
);

async function backToNavigation() {
  const previousRoute = sessionStorage.getItem("astrbot:last_bot_route") || "/";
  await router.push(previousRoute.startsWith("/chat") ? "/" : previousRoute);
  if (isMobile.value) mobileDrawer.SET(true);
}

// Drag the sidebar's right edge, the same way as the workbench's left edge.
const sidebarResizing = ref(false);
let sidebarResizeStartX = 0;
let sidebarResizeStartWidth = 0;

function startSidebarResize(event: PointerEvent) {
  if (event.button !== 0) return;
  event.preventDefault();
  sidebarResizeStartX = event.clientX;
  sidebarResizeStartWidth = sidebarWidth.value;
  sidebarResizing.value = true;
  (event.currentTarget as HTMLElement).setPointerCapture(event.pointerId);
}

function resizeSidebar(event: PointerEvent) {
  if (!sidebarResizing.value) return;
  setSidebarWidth(sidebarResizeStartWidth + event.clientX - sidebarResizeStartX);
}

// Save only a real change, so a click or a key press at the viewport limit
// never stores the narrowed width over the user's preference.
function setSidebarWidth(width: number) {
  const next = Math.max(
    CHAT_SIDEBAR_WIDTH.min,
    Math.min(Math.round(width), sidebarMaxWidth.value),
  );
  if (next !== sidebarWidth.value) customizer.SET_CHAT_SIDEBAR_WIDTH(next);
}

function toggleChatSidebar() {
  if (isMobile.value) {
    mobileDrawer.SET(false);
    return;
  }
  customizer.SET_CHAT_SIDEBAR_COLLAPSED(!customizer.chatSidebarCollapsed);
}

const {
  loadingMessages,
  sending,
  loadedSessions,
  sessionDetails,
  sessionProjects,
  activeMessages,
  paginationBySession,
  isSessionRunning,
  isMessageStreaming,
  isUserMessage,
  messageParts,
  loadSessionMessages,
  loadEarlierMessages,
  createLocalExchange,
  sendMessageStream,
  sendButtonInteraction,
  editMessage,
  continueEditedMessage,
  regenerateMessage,
  stopSession,
} = useMessages({
  currentSessionId: currSessionId,
  onSessionsChanged: async () => {
    await getSessions();
    if (currSessionId.value) {
      // Refresh backend-resolved default provider after turns (e.g. /provider command).
      void syncActiveSessionConfig(currSessionId.value);
    }
  },
  onStreamUpdate: (sessionId) => {
    if (sessionId === currSessionId.value && shouldStickToBottom.value) {
      scrollToBottom();
    }
  },
  reasoningEffortFor: (providerId) => reasoningEffortFor(providerId).requestEffort,
});

function handleButtonClick(payload: {
  message: ChatRecord;
  callbackData: string;
}) {
  if (!currSessionId.value) return;
  sendButtonInteraction({
    sessionId: currSessionId.value,
    sourceMessageId: payload.message.id,
    callbackData: payload.callbackData,
  });
}

const activeSessionPagination = computed(() =>
  currSessionId.value ? paginationBySession[currSessionId.value] : undefined,
);

const transportMode = ref<TransportMode>(
  chatPreferences().global.transportMode === "websocket"
    ? "websocket"
    : "sse",
);

watch(transportMode, (mode) => {
  chatPreferences((preferences) => { preferences.global.transportMode = mode; });
});

watch(draft, (value) => {
  if (draftSaveTimer !== null) window.clearTimeout(draftSaveTimer);
  const sessionId = activeDraftSessionId;
  draftSaveTimer = window.setTimeout(() => {
    writeChatDraft(sessionId, value);
    draftSaveTimer = null;
  }, DRAFT_SAVE_DELAY_MS);
});

watch(currSessionId, (sessionId) => {
  flushDraft();
  activeDraftSessionId = sessionId;
  draft.value = readChatDraft(sessionId);
});

const isDark = computed(() => customizer.uiTheme === "PurpleThemeDark");
const canSend = computed(
  () =>
    Boolean(draft.value.trim() || stagedFiles.value.length) && !sending.value,
);
const currentSession = computed(
  () =>
    sessions.value.find(
      (session) => session.session_id === currSessionId.value,
    ) ||
    projectSessions.value.find(
      (session) => session.session_id === currSessionId.value,
    ) ||
    Object.values(projectSessionsById.value)
      .flat()
      .find((session) => session.session_id === currSessionId.value) ||
    sessionDetails[currSessionId.value] ||
    null,
);
const sessionProject = computed(() =>
  currSessionId.value ? sessionProjects[currSessionId.value] : null,
);
const sidebarSessions = computed(() => {
  const current = currentSession.value;
  if (
    current &&
    !sessionProject.value &&
    !sessions.value.some((session) => session.session_id === current.session_id)
  ) {
    return [current, ...sessions.value];
  }
  return sessions.value;
});
const currentSessionTitle = computed(() =>
  currentSession.value ? sessionTitle(currentSession.value) : "",
);
const selectedProject = computed(
  () =>
    projects.value.find(
      (project) => project.project_id === selectedProjectId.value,
    ) || null,
);
const activeProject = computed(() => {
  if (isProviderWorkspace.value || isOnboardingWorkspace.value) return null;
  if (selectedProject.value) return selectedProject.value;
  const projectId = sessionProject.value?.project_id;
  return (
    projects.value.find((project) => project.project_id === projectId) || null
  );
});
const isEmptyChat = computed(
  () =>
    !isProviderWorkspace.value &&
    !isOnboardingWorkspace.value &&
    !selectedProject.value &&
    !loadingMessages.value &&
    !activeMessages.value.length,
);
const { state: workbench, closeTab: closeWorkbenchTab, openPage: openWorkbenchPage } = useChatWorkbench(currSessionId, toRef(chatHeader, "workbenchWidth"));
const workbenchVisible = computed(() =>
  Boolean(
    workbench.value?.open &&
      !isProviderWorkspace.value &&
      !isOnboardingWorkspace.value &&
      !selectedProject.value,
  ),
);
watch(workbenchVisible, (open) => {
  if (open) closeSecondaryPanels();
});
watch([threadPanelOpen, refsSidebarOpen, () => chatHeader.workspaceFilesOpen], (panels) => {
  if (panels.some(Boolean) && workbench.value) workbench.value.open = false;
});
const chatHeaderTitle = computed(() =>
  isOnboardingWorkspace.value
    ? welcomeTm("guide.title")
    : currentSessionTitle.value || selectedProject.value?.title || "",
);
const chatHeaderSubtitle = computed(() =>
  !isOnboardingWorkspace.value && currentSessionTitle.value
    ? sessionProject.value?.title || selectedProject.value?.title || ""
    : "",
);
const chatInputReplyTarget = computed(() =>
  replyTarget.value?.id == null
    ? null
    : {
        messageId: replyTarget.value.id,
        selectedText: replyPreview(replyTarget.value.id, ""),
      },
);
const currentTokenProvider = computed(() => {
  const selectedProvider = tokenProviderConfigs.value.find(
    (provider) => provider.id === selectedTokenProviderId.value,
  );
  return selectedProvider || tokenProviderConfigs.value[0] || null;
});
const currentTokenMetadata = computed(() => {
  const model = currentTokenProvider.value?.model;
  return model ? tokenModelMetadata.value[model] || null : null;
});
const latestContextTokens = computed(() => {
  for (let index = activeMessages.value.length - 1; index >= 0; index -= 1) {
    const message = activeMessages.value[index];
    if (isUserMessage(message)) continue;
    const stats = message.content?.agentStats;
    if (!stats) continue;
    if (stats.current_context_tokens != null) {
      return readTokenCount(stats.current_context_tokens);
    }
    const usage = stats.token_usage;
    if (!usage) continue;
    return (
      readTokenCount(usage.input_other) +
      readTokenCount(usage.input_cached) +
      readTokenCount(usage.output)
    );
  }
  return 0;
});
const tokenUsageIndicator = computed(() => {
  const used = latestContextTokens.value;
  const limit = contextLimit(
    currentTokenProvider.value,
    currentTokenMetadata.value,
  );
  if (used <= 0 || limit <= 0) return null;

  const percent = (used / limit) * 100;
  return {
    used,
    limit,
    percent: Math.min(100, Math.max(0, percent)),
    tooltip: tm("tokenUsage.tooltip", {
      used: formatTokenCount(used),
      limit: formatTokenCount(limit),
      percent: formatUsagePercent(percent),
    }),
  };
});

function getSelectedProviderSelection() {
  const inputSelection = inputRef.value?.getCurrentSelection();
  if (
    currentProviderId.value &&
    inputSelection?.providerId === currentProviderId.value
  ) {
    selectedTokenProviderId.value = inputSelection.providerId;
    return inputSelection;
  }
  selectedTokenProviderId.value = currentProviderId.value;
  return {
    providerId: currentProviderId.value,
    modelName: currentModelName.value,
  };
}

const {
  providerCatalog,
  selectedProviderId: currentProviderId,
  selectedModelName: currentModelName,
  setSelection: setProviderSelection,
} = useProviderModelSelection();
const { providers: tokenProviderConfigs, modelMetadata: tokenModelMetadata } =
  providerCatalog;

interface ChatRunnerConfig {
  agentRunnerType: string;
  defaultProviderId: string;
}

const activeSessionConfig = ref<ChatRunnerConfig | null>(null);
const threadConfig = ref<ChatRunnerConfig | null>(null);
let sessionConfigSeq = 0;

async function syncActiveSessionConfig(
  sessionId: string | null,
  { loadHistory = false } = {},
) {
  const seq = ++sessionConfigSeq;
  try {
    if (sessionId) {
      const data = loadHistory
        ? await loadSessionMessages(sessionId)
        : (await chatApi.getSession(sessionId, { page: 1, page_size: 1 })).data?.data;
      if (seq !== sessionConfigSeq) return;
      activeSessionConfig.value =
        typeof data?.default_provider_id === "string"
          ? {
              agentRunnerType: data.agent_runner_type || "astrbot",
              defaultProviderId: data.default_provider_id,
            }
          : null;
      return;
    }

    // Unsaved new chat: preview the stored config profile until session creation.
    const confId = getStoredSelectedChatConfigId() || "default";
    const res = await configProfileApi.get(confId);
    if (seq !== sessionConfigSeq) return;
    const config = ((res.data.data as any)?.config || {}) as any;
    const runtime = config?.agent?.runtime || "astrbot";
    const rawProviderId =
      runtime === "astrbot" ? config?.agent?.config?.model?.provider_id : "";
    activeSessionConfig.value = {
      agentRunnerType: runtime,
      defaultProviderId: typeof rawProviderId === "string" ? rawProviderId.trim() : "",
    };
  } catch (error) {
    if (seq !== sessionConfigSeq) return;
    console.error("Failed to resolve default provider for reasoning effort:", error);
    activeSessionConfig.value = null;
  }
}

function handleChatConfigChanged(payload: {
  configId: string;
  agentRunnerType: string;
  defaultProviderId: string | null;
  source: "sync" | "user";
}) {
  if (currSessionId.value) {
    // Passive mounts/syncs from opening the "+" menu must not overwrite
    // backend-resolved session providers (/provider overrides, wildcard routes).
    if (payload.source === "user") {
      void syncActiveSessionConfig(currSessionId.value);
    }
    return;
  }
  ++sessionConfigSeq;
  activeSessionConfig.value =
    payload.defaultProviderId === null
      ? null
      : {
          agentRunnerType: payload.agentRunnerType,
          defaultProviderId: payload.defaultProviderId,
        };
}

function handleThreadConfigResolved(payload: {
  threadId: string;
  agentRunnerType: string;
  defaultProviderId: string;
}) {
  if (payload.threadId !== activeThread.value?.thread_id) return;
  threadConfig.value = payload;
}

function reasoningEffortFor(
  providerId: string,
  config = activeSessionConfig.value,
) {
  if (!config || !["astrbot", "internal"].includes(config.agentRunnerType.toLowerCase())) {
    return { levels: [], effort: null, requestEffort: null };
  }
  let provider: ProviderConfig | undefined;
  if (providerId) {
    provider = tokenProviderConfigs.value.find((item) => item.id === providerId);
  } else {
    // Mirror ProviderManager._resolve_using_provider: use the resolved default
    // provider first, falling back to the first enabled provider when unset.
    provider =
      (config.defaultProviderId
        ? tokenProviderConfigs.value.find(
            (item) => item.id === config.defaultProviderId,
          )
        : undefined) || tokenProviderConfigs.value[0];
  }
  const metadata =
    (provider?.id ? tokenModelMetadata.value[`provider:${provider.id}`] : null) ||
    (provider?.model ? tokenModelMetadata.value[provider.model] : null);
  const selection = resolveReasoningEffort(
    provider, metadata, manualReasoningEffort.value,
  );
  const requestEffort =
    selection.effort === "none"
      ? metadata?.reasoning_off_value ?? "none"
      : selection.effort;
  return { ...selection, requestEffort };
}

const currentReasoningEffort = computed(() =>
  reasoningEffortFor(currentProviderId.value),
);

function getThreadReasoningEffort(providerId: string) {
  return reasoningEffortFor(providerId, threadConfig.value).requestEffort;
}

watch(
  currSessionId,
  (sessionId) => {
    ++sessionConfigSeq;
    activeSessionConfig.value = null;
    if (!sessionId) void syncActiveSessionConfig(null);
  },
  { immediate: true, flush: "sync" },
);

watch(
  () => activeThread.value?.thread_id || null,
  () => {
    // ThreadPanel loads thread detail immediately and emits config-resolved.
    threadConfig.value = null;
  },
  { flush: "sync" },
);

function setReasoningEffort(effort: string) {
  manualReasoningEffort.value = effort;
  chatPreferences((preferences) => {
    preferences.global.reasoningEffort = effort;
  });
}

function readSessionProviderSelection(sessionId: string) {
  const selection = chatPreferences().sessions[sessionId]?.provider;
  return selection?.providerId ? selection : null;
}

function writeSessionProviderSelection(
  sessionId: string,
  selection: { providerId?: string; modelName?: string } | null,
) {
  if (!sessionId) return;
  chatPreferences((preferences) => {
    const session = (preferences.sessions[sessionId] ||= {});
    if (selection?.providerId) session.provider = { providerId: selection.providerId, modelName: selection.modelName || "" };
    else delete session.provider;
  });
}

// Remember the model picked by the user for the active session.
watch([currentProviderId, currentModelName], ([providerId, modelName]) => {
  writeSessionProviderSelection(currSessionId.value, {
    providerId,
    modelName,
  });
});

provide("isDark", isDark);

watch(
  [chatHeaderTitle, chatHeaderSubtitle, activeProject, currentSession, isProviderWorkspace, isOnboardingWorkspace],
  ([title, subtitle, project, session, providers, onboarding]) => {
    chatHeader.SET_CONTEXT({
      title,
      subtitle,
      projectId: project?.project_id,
      titleSessionId: session && !providers && !onboarding ? session.session_id : "",
    });
  },
  { immediate: true },
);

watch(
  () => chatHeader.renameRequest,
  (request) => {
    if (!request) return;
    chatHeader.renameRequest = null;
    // Save the header's in-place edit through the rename dialog's save path,
    // for the conversation that was open when editing started.
    editingSessionTitleId.value = request.sessionId;
    sessionTitleDraft.value = request.title;
    refreshProjectSessionsAfterTitleSave.value = false;
    saveSessionTitleDialog().catch((error) => {
      console.error("Failed to rename the conversation:", error);
      toast.error(tm("conversation.displayNameUpdateFailed"));
    });
  },
);

watch(
  () => chatHeader.workspaceFilesOpen,
  (open) => {
    if (!open) return;
    threadSelection.visible = false;
    threadPanelOpen.value = false;
    activeThread.value = null;
    refsSidebarOpen.value = false;
    selectedRefs.value = null;
  },
);

onMounted(async () => {
  window.addEventListener("beforeunload", flushDraft);
  if (typeof ResizeObserver !== "undefined") {
    chatResizeObserver = new ResizeObserver((entries) => {
      if (
        entries.some(
          (entry) =>
            entry.target === sidebarContent.value ||
            entry.target === sidebarProjectElement.value,
        )
      ) {
        loadMoreSessions();
      }
      const container = messagesContainer.value;
      if (!container) return;
      let composerResized = false;
      let messagesResized = false;
      for (const entry of entries) {
        if (entry.target === composerShell.value) {
          composerResized = true;
          const height = Math.ceil(entry.target.getBoundingClientRect().height);
          container.style.setProperty("--chat-composer-height", `${height}px`);
        }
        if (entry.target === messagesContent.value) {
          messagesResized = true;
        }
      }
      if (!composerResized && !messagesResized) return;

      if (shouldStickToBottom.value && !autoScrollPaused.value) {
        scrollToBottom();
      } else {
        isAwayFromBottom.value =
          container.scrollHeight -
            container.scrollTop -
            container.clientHeight >
          2;
      }
    });
    if (composerShell.value) chatResizeObserver.observe(composerShell.value);
    if (sidebarContent.value) chatResizeObserver.observe(sidebarContent.value);
    if (sidebarProjectElement.value)
      chatResizeObserver.observe(sidebarProjectElement.value);
    if (messagesContent.value)
      chatResizeObserver.observe(messagesContent.value);
  }
  if (typeof MutationObserver !== "undefined") {
    chatMutationObserver = new MutationObserver(() => {
      if (
        !suppressAutoScroll.value &&
        shouldStickToBottom.value &&
        !autoScrollPaused.value
      ) {
        scrollToBottom();
      }
    });
    if (messagesContent.value) {
      chatMutationObserver.observe(messagesContent.value, {
        childList: true,
        characterData: true,
        subtree: true,
      });
    }
  }

  loadingSessions.value = true;
  try {
    await Promise.all([getSessions(), getProjects(), loadTokenProviders()]);
    const routeSessionId = getRouteSessionId();
    if (routeSessionId === "models") {
      activeWorkspace.value = "providers";
    } else if (routeSessionId === "onboarding") {
      if (activeWorkspace.value !== "onboarding") {
        enterOnboardingWorkspace();
      }
    } else if (routeSessionId) {
      await selectSession(routeSessionId, false);
    }
  } finally {
    loadingSessions.value = false;
  }
});

onBeforeUnmount(() => {
  flushDraft();
  window.removeEventListener("beforeunload", flushDraft);
  chatResizeObserver?.disconnect();
  chatMutationObserver?.disconnect();
  if (autoScrollFrame !== null) {
    window.cancelAnimationFrame(autoScrollFrame);
    autoScrollFrame = null;
  }
  chatHeader.CLEAR_CONTEXT();
  cleanupMediaCache();
});

watch(
  [composerShell, messagesContent, sidebarContent, sidebarProjectElement],
  (elements, previousElements) => {
    if (!chatResizeObserver) return;
    for (const element of previousElements) {
      if (element) chatResizeObserver.unobserve(element);
    }
    for (const element of elements) {
      if (element) chatResizeObserver.observe(element);
    }
  },
  { flush: "post" },
);

watch(
  [() => sessionsPagination.loading, () => mobileDrawer.open, sessionsExpanded],
  () => loadMoreSessions(),
  { flush: "post" },
);

watch(
  messagesContent,
  (element, previousElement) => {
    if (!chatMutationObserver) return;
    if (previousElement) chatMutationObserver.disconnect();
    if (element) {
      chatMutationObserver.observe(element, {
        childList: true,
        characterData: true,
        subtree: true,
      });
    }
  },
  { flush: "post" },
);

watch(
  () => route.params.conversationId,
  async () => {
    const routeSessionId = getRouteSessionId();
    if (routeSessionId === "models") {
      activeWorkspace.value = "providers";
      return;
    }
    if (routeSessionId === "onboarding") {
      enterOnboardingWorkspace();
      return;
    }
    if (routeSessionId && routeSessionId !== currSessionId.value) {
      showChatWorkspace();
      selectedProjectId.value = null;
      await selectSession(routeSessionId, false);
    } else if (
      !routeSessionId &&
      (currSessionId.value ||
        (route.path === basePath() && activeWorkspace.value !== "chat"))
    ) {
      showChatWorkspace();
      currSessionId.value = "";
    }
  },
);

watch(activeMessages, () => {
  if (!suppressAutoScroll.value && shouldStickToBottom.value) {
    scrollToBottom();
  }
});

function getRouteSessionId() {
  const raw = route.params.conversationId;
  return Array.isArray(raw) ? raw[0] : raw || "";
}

function basePath() {
  return props.chatboxMode ? "/chatbox" : "/chat";
}

function closeSecondaryPanels() {
  threadSelection.visible = false;
  threadPanelOpen.value = false;
  activeThread.value = null;
  refsSidebarOpen.value = false;
  selectedRefs.value = null;
  chatHeader.SET_WORKSPACE_FILES_OPEN(false);
}

function showChatWorkspace() {
  const returningFromProviders = activeWorkspace.value === "providers";
  activeWorkspace.value = "chat";
  if (returningFromProviders) {
    void loadTokenProviders();
  }
}

function enterOnboardingWorkspace() {
  closeSecondaryPanels();
  selectedProjectId.value = null;
  currSessionId.value = "";
  replyTarget.value = null;
  activeWorkspace.value = "onboarding";
  onboardingMountKey.value += 1;
}

function handleOnboardingModelSaved(payload: {
  providerId: string;
  modelName: string;
}) {
  if (payload.providerId) {
    setProviderSelection(payload.providerId, payload.modelName);
  }
  void loadTokenProviders();
}

function handleOnboardingSessionCreated() {
  void getSessions();
}

async function openProviderWorkspace(type = "chat_completion") {
  closeSecondaryPanels();
  settingsOpen.value = false;
  activeWorkspace.value = "providers";
  await router.push({ path: `${basePath()}/models`, query: { type } });
}

function sessionTitle(session: Session) {
  return session.display_name?.trim() || tm("conversation.newConversation");
}

function syncSelectedTokenProvider() {
  if (typeof window === "undefined") return;
  selectedTokenProviderId.value =
    chatPreferences().global.provider?.providerId || "";
}

async function loadTokenProviders() {
  syncSelectedTokenProvider();
  try {
    await providerCatalog.load("chat_completion");
  } catch (error) {
    console.error("Failed to load provider context metadata:", error);
  }
}

function readTokenCount(value: unknown) {
  const count = Number(value || 0);
  return Number.isFinite(count) && count > 0 ? count : 0;
}

function formatUsagePercent(value: number) {
  if (!Number.isFinite(value) || value <= 0) return "0";
  if (value >= 10) return String(Math.round(value));
  if (value >= 1) return String(Math.round(value * 10) / 10);
  return String(Math.round(value * 100) / 100);
}

async function startNewChat() {
  showChatWorkspace();
  selectedProjectId.value = null;
  replyTarget.value = null;
  newChat();
  await focusChatInput();
}

function openCreateProjectDialog() {
  editingProject.value = null;
  projectDialogError.value = "";
  projectDialogOpen.value = true;
}

function openEditProjectDialog(project: Project) {
  editingProject.value = project;
  projectDialogError.value = "";
  projectDialogOpen.value = true;
}

async function selectProject(projectId: string) {
  showChatWorkspace();
  selectedProjectId.value = projectId;
  currSessionId.value = "";
  replyTarget.value = null;
  await router.push(basePath());
  await loadProjectSessions(projectId);
  await focusChatInput();
}

async function loadProjectSessions(projectId = selectedProjectId.value) {
  if (!projectId) {
    projectSessions.value = [];
    return [];
  }
  const sessions = await getProjectSessions(projectId);
  projectSessionsById.value = {
    ...projectSessionsById.value,
    [projectId]: sessions,
  };
  if (projectId === selectedProjectId.value) {
    projectSessions.value = sessions;
  }
  return sessions;
}

async function handleProjectToggle(projectId: string, expanded: boolean) {
  if (!expanded || projectSessionsById.value[projectId]) return;
  if (loadingProjectSessionIds.value.includes(projectId)) return;
  loadingProjectSessionIds.value = [
    ...loadingProjectSessionIds.value,
    projectId,
  ];
  try {
    await loadProjectSessions(projectId);
  } finally {
    loadingProjectSessionIds.value = loadingProjectSessionIds.value.filter(
      (item) => item !== projectId,
    );
  }
}

async function handleDeleteProject(projectId: string) {
  await deleteProjectById(projectId);
  const nextSessionsById = { ...projectSessionsById.value };
  delete nextSessionsById[projectId];
  projectSessionsById.value = nextSessionsById;
  loadingProjectSessionIds.value = loadingProjectSessionIds.value.filter(
    (item) => item !== projectId,
  );
  if (selectedProjectId.value === projectId) {
    selectedProjectId.value = null;
    projectSessions.value = [];
  }
}

function openSessionTitleDialog(
  sessionId: string,
  title: string,
  refreshProjectSessions = false,
) {
  editingSessionTitleId.value = sessionId;
  sessionTitleDraft.value = title;
  refreshProjectSessionsAfterTitleSave.value = refreshProjectSessions;
  sessionTitleDialogOpen.value = true;
}

async function saveSessionTitleDialog() {
  if (!editingSessionTitleId.value) return;

  savingSessionTitle.value = true;
  try {
    const sessionId = editingSessionTitleId.value;
    const displayName = sessionTitleDraft.value.trim();
    await chatApi.updateSession(sessionId, {
      display_name: displayName,
    });
    updateSessionTitle(sessionId, displayName);
    if (sessionDetails[sessionId]) {
      sessionDetails[sessionId].display_name = displayName;
    }
    const projectSession = projectSessions.value.find(
      (session) => session.session_id === sessionId,
    );
    if (projectSession) {
      projectSession.display_name = displayName;
    }
    Object.values(projectSessionsById.value).forEach((projectSessionList) => {
      const cachedProjectSession = projectSessionList.find(
        (session) => session.session_id === sessionId,
      );
      if (cachedProjectSession) {
        cachedProjectSession.display_name = displayName;
      }
    });
    if (refreshProjectSessionsAfterTitleSave.value) {
      await loadProjectSessions();
    } else {
      await getSessions();
    }
    sessionTitleDialogOpen.value = false;
  } finally {
    savingSessionTitle.value = false;
  }
}

function editSidebarSessionTitle(session: Session) {
  openSessionTitleDialog(session.session_id, session.display_name || "");
}

async function deleteSidebarSession(session: Session) {
  const title = sessionTitle(session);
  const message = tm("conversation.confirmDelete", { name: title });
  if (!(await askForConfirmation(message, confirmDialog))) return;

  const wasCurrent = currSessionId.value === session.session_id;
  await deleteSession(session.session_id);
  if (wasCurrent) {
    selectedProjectId.value = null;
    await router.push(basePath());
  }
}

async function selectProjectSession(sessionId: string) {
  selectedProjectId.value = null;
  await selectSession(sessionId);
}

async function editProjectSessionTitle(sessionId: string, title: string) {
  openSessionTitleDialog(sessionId, title, true);
}

async function deleteProjectSession(
  sessionId: string,
  projectId = selectedProjectId.value,
) {
  await deleteSession(sessionId);
  if (projectId) {
    await loadProjectSessions(projectId);
  } else {
    await loadProjectSessions();
  }
}

async function saveProject(formData: ProjectFormData, projectId?: string) {
  savingProject.value = true;
  projectDialogError.value = "";
  try {
    if (projectId) {
      await updateProject(
        projectId,
        formData.title,
        formData.emoji,
        formData.description,
        formData.workspace_type,
        formData.workspace_path,
      );
    } else {
      await createProject(
        formData.title,
        formData.emoji,
        formData.description,
        formData.workspace_type,
        formData.workspace_path,
      );
    }
    projectDialogOpen.value = false;
    editingProject.value = null;
  } catch (error) {
    projectDialogError.value =
      error instanceof Error ? error.message : "Failed to save project";
  } finally {
    savingProject.value = false;
  }
}

watch(projectDialogOpen, (open) => {
  if (!open) {
    projectDialogError.value = "";
    savingProject.value = false;
  }
});

async function selectSession(sessionId: string, pushRoute = true) {
  showChatWorkspace();
  selectedProjectId.value = null;
  currSessionId.value = sessionId;
  replyTarget.value = null;
  // Enter the loading state before route navigation can render an empty chat.
  const configReady = syncActiveSessionConfig(sessionId, {
    loadHistory: !loadedSessions[sessionId],
  });
  if (pushRoute && route.path !== `${basePath()}/${sessionId}`) {
    await router.push(`${basePath()}/${sessionId}`);
    if (currSessionId.value !== sessionId) return;
  }
  await configReady;
  if (currSessionId.value !== sessionId) return;
  const storedSelection = readSessionProviderSelection(sessionId);
  setProviderSelection(
    storedSelection?.providerId || "",
    storedSelection?.modelName || "",
  );
  scrollToBottom(true);
  await focusChatInput();
}

provide(workbenchChatKey, async ({ mode, text, sessionId }) => {
  if (sessionId !== (currSessionId.value || null)) throw new Error("The active session has changed.");
  if (typeof text !== "string" || !text.trim() || text.length > 100000) throw new Error("Message text must contain 1–100000 characters.");
  if (mode === "fill") {
    draft.value = draft.value ? `${draft.value.trimEnd()}\n\n${text}` : text;
    await focusChatInput();
  } else if (mode === "send") {
    if (!currSessionId.value) throw new Error("Open a chat session before sending.");
    if (sending.value || isSessionRunning(currSessionId.value)) throw new Error("Wait for the current reply to finish.");
    await sendCurrentMessage(text);
  } else {
    throw new Error("Unsupported chat action.");
  }
  return { sessionId: currSessionId.value || null };
});

async function sendCurrentMessage(viewText?: string) {
  if (viewText === undefined && !canSend.value) return;

  const draftSessionId = activeDraftSessionId;
  const draftText = viewText ?? draft.value;
  const text = draftText.trim();
  const outgoingParts = viewText === undefined ? buildOutgoingParts(text) : [{ type: "plain", text }];
  sending.value = true;
  try {
    let sessionId = currSessionId.value;
    const targetProjectId = selectedProjectId.value;
    const targetProject = selectedProject.value;
    if (!sessionId) {
      sessionId = await newSession();
      await nextTick();
      draft.value = draftText;
      await syncActiveSessionConfig(sessionId);
      if (targetProjectId) {
        await addSessionToProject(sessionId, targetProjectId);
        sessionProjects[sessionId] = targetProject
          ? {
              project_id: targetProject.project_id,
              title: targetProject.title,
              emoji: targetProject.emoji,
            }
          : null;
        await loadProjectSessions(targetProjectId);
        selectedProjectId.value = null;
      }
      // 关联项目后再刷新，否则新会话会短暂出现在"对话"列表
      await getSessions();
    }

    const messageId = crypto.randomUUID?.() || `${Date.now()}-${Math.random()}`;
    const selection = getSelectedProviderSelection();
    writeSessionProviderSelection(sessionId, selection);
    const { userRecord, botRecord } = createLocalExchange({
      sessionId,
      messageId,
      parts: outgoingParts,
    });
    updateTitleFromText(sessionId, text);

    if (viewText === undefined) {
      if (draftSaveTimer !== null) {
        window.clearTimeout(draftSaveTimer);
        draftSaveTimer = null;
      }
      writeChatDraft(draftSessionId, "");
      writeChatDraft(activeDraftSessionId, "");
      draft.value = "";
      replyTarget.value = null;
      clearStaged({ revokeUrls: false });
    }
    scrollToBottom(true);

    sendMessageStream({
      sessionId,
      messageId,
      parts: outgoingParts,
      transport: transportMode.value,
      enableStreaming: enableStreaming.value,
      enableReasoning: enableReasoning.value,
      selectedProvider: selection?.providerId || "",
      selectedModel: selection?.modelName || "",
      userRecord,
      botRecord,
    });
  } catch (error) {
    console.error("Failed to send message:", error);
    if (viewText !== undefined) throw error;
  } finally {
    sending.value = false;
    await focusChatInput();
  }
}

function flushDraft() {
  if (draftSaveTimer !== null) {
    window.clearTimeout(draftSaveTimer);
    draftSaveTimer = null;
  }
  writeChatDraft(activeDraftSessionId, draft.value);
}

function buildOutgoingParts(text: string): MessagePart[] {
  const parts: MessagePart[] = [];
  if (replyTarget.value?.id != null) {
    parts.push({
      type: "reply",
      message_id: replyTarget.value.id,
      selected_text: "",
    });
  }
  if (text) {
    parts.push({ type: "plain", text });
  }
  stagedFiles.value.forEach((file) => {
    parts.push({
      type: file.type,
      attachment_id: file.attachment_id,
      filename: file.filename,
      embedded_url: file.url,
    });
  });
  return parts;
}

function updateTitleFromText(sessionId: string, text: string) {
  const session = sessions.value.find((item) => item.session_id === sessionId);
  const projectSession = projectSessions.value.find(
    (item) => item.session_id === sessionId,
  );
  const cachedProjectSessions = Object.values(projectSessionsById.value)
    .flat()
    .filter((item) => item.session_id === sessionId);
  if (
    (!session && !projectSession && !cachedProjectSessions.length) ||
    session?.display_name ||
    projectSession?.display_name ||
    cachedProjectSessions.some((item) => item.display_name) ||
    !text
  ) {
    return;
  }
  updateSessionTitle(sessionId, text.slice(0, 40));
  if (projectSession) {
    projectSession.display_name = text.slice(0, 40);
  }
  cachedProjectSessions.forEach((item) => {
    item.display_name = text.slice(0, 40);
  });
}

function replyPreview(messageId?: string | number, fallback?: string) {
  if (fallback) return truncate(fallback, 80);
  const found = activeMessages.value.find(
    (message) => String(message.id) === String(messageId),
  );
  const text = found ? plainTextFromMessage(found) : "";
  return text ? truncate(text, 80) : tm("reply.replyTo");
}

function plainTextFromMessage(message: ChatRecord) {
  return messageParts(message)
    .filter((part) => part.type === "plain" && part.text)
    .map((part) => part.text)
    .join("\n");
}

function truncate(value: string, max: number) {
  return value.length > max ? `${value.slice(0, max)}...` : value;
}

function scrollToMessage(messageId?: string | number) {
  if (!messageId) return;
  const index = activeMessages.value.findIndex(
    (message) => String(message.id) === String(messageId),
  );
  if (index < 0) return;
  shouldStickToBottom.value = false;
  const rows = messagesContainer.value?.querySelectorAll(".message-row");
  rows?.[index]?.scrollIntoView({ behavior: "smooth", block: "center" });
}

function openMessageEdit(message: ChatRecord) {
  if (message.can_edit === false) return;
  messageEditDraft.value = plainTextFromMessage(message);
  editingMessage.value = message;
  nextTick(() => scrollToMessage(message.id));
}

function cancelMessageEdit() {
  editingMessage.value = null;
  messageEditDraft.value = "";
}

async function saveMessageEdit() {
  if (!currSessionId.value || !editingMessage.value) return;
  const sessionId = currSessionId.value;
  const target = editingMessage.value;
  savingMessageEdit.value = true;
  try {
    const result = await editMessage(sessionId, target, messageEditDraft.value);
    if (
      currSessionId.value !== sessionId ||
      !activeMessages.value.includes(target)
    ) {
      cancelMessageEdit();
      return;
    }
    cancelMessageEdit();

    if (result.needsRegenerate && result.truncatedAfterMessage) {
      const selection = getSelectedProviderSelection();
      continueEditedMessage({
        sessionId,
        sourceRecord: target,
        enableStreaming: enableStreaming.value,
        enableReasoning: enableReasoning.value,
        selectedProvider: selection?.providerId || "",
        selectedModel: selection?.modelName || "",
      });
      scrollToBottom(true);
    } else if (result.needsRegenerate) {
      const index = activeMessages.value.findIndex(
        (message) => String(message.id) === String(target.id),
      );
      const nextBot = activeMessages.value
        .slice(index + 1)
        .find((message) => !isUserMessage(message));
      if (nextBot) {
        await handleRegenerateMessage(nextBot);
      }
    }
  } catch (error) {
    console.error("Failed to edit message:", error);
  } finally {
    savingMessageEdit.value = false;
  }
}

async function handleRegenerateMessage(
  message: ChatRecord,
  selection?: RegenerateModelSelection,
) {
  if (
    !currSessionId.value ||
    isUserMessage(message) ||
    message.can_retry === false
  )
    return;
  message.threads = [];
  const effectiveSelection = selection ?? getSelectedProviderSelection();
  writeSessionProviderSelection(currSessionId.value, effectiveSelection);
  await regenerateMessage(
    currSessionId.value,
    message,
    effectiveSelection?.providerId || "",
    effectiveSelection?.modelName || "",
    enableStreaming.value,
    enableReasoning.value,
  );
}

function handleBotTextSelection(event: MouseEvent, message: ChatRecord) {
  if (message.id == null || String(message.id).startsWith("local-")) return;
  const container = event.currentTarget as HTMLElement | null;
  window.setTimeout(() => {
    const selection = window.getSelection();
    const selectedText = selection?.toString().trim() || "";
    if (!selection || !selectedText) {
      threadSelection.visible = false;
      return;
    }
    if (
      !container ||
      !container.contains(selection.anchorNode) ||
      !container.contains(selection.focusNode)
    ) {
      threadSelection.visible = false;
      return;
    }
    const range = selection.getRangeAt(0);
    const rect = range.getBoundingClientRect();
    threadSelection.message = message;
    threadSelection.selectedText = selectedText;
    threadSelection.left = Math.min(
      window.innerWidth - 180,
      Math.max(12, rect.left + rect.width / 2 - 70),
    );
    threadSelection.top = Math.max(12, rect.top - 42);
    threadSelection.visible = true;
  }, 0);
}

async function createThreadFromSelection() {
  const message = threadSelection.message;
  if (
    !currSessionId.value ||
    !message?.id ||
    !threadSelection.selectedText ||
    message.can_fork === false
  )
    return;
  try {
    const response = await chatApi.createThread({
      session_id: currSessionId.value,
      parent_message_id: message.id,
      selected_text: threadSelection.selectedText,
    });
    if (response.data?.status !== "ok") {
      toast.error(response.data?.message || tm("thread.createFailed"));
      return;
    }
    const thread = response.data?.data as ChatThread | undefined;
    if (!thread) {
      toast.error(tm("thread.createFailed"));
      return;
    }
    message.threads = message.threads || [];
    if (!message.threads.some((item) => item.thread_id === thread.thread_id)) {
      message.threads.push(thread);
    }
    openThreadPanel(thread);
    window.getSelection()?.removeAllRanges();
  } catch (error) {
    toast.error(
      isAxiosError(error)
        ? error.response?.data?.message || error.message
        : tm("thread.createFailed"),
    );
    console.error("Failed to create thread:", error);
  } finally {
    threadSelection.visible = false;
  }
}

function openThreadPanel(thread: ChatThread) {
  chatHeader.SET_WORKSPACE_FILES_OPEN(false);
  refsSidebarOpen.value = false;
  activeThread.value = thread;
  threadPanelOpen.value = true;
}

function openRefsSidebar(refs: unknown) {
  chatHeader.SET_WORKSPACE_FILES_OPEN(false);
  threadPanelOpen.value = false;
  activeThread.value = null;
  selectedRefs.value =
    refs && typeof refs === "object" ? (refs as Record<string, unknown>) : null;
  refsSidebarOpen.value = true;
}

async function loadEarlierWithAnchor() {
  const sessionId = currSessionId.value;
  if (!sessionId || activeSessionPagination.value?.loading) return;
  const container = messagesContainer.value;
  const firstMessage = activeMessages.value[0];
  const firstId = firstMessage?.id == null ? "" : String(firstMessage.id);
  const beforeScrollTop = Math.max(0, container?.scrollTop || 0);
  const beforeTop = firstId
    ? container
        ?.querySelector<HTMLElement>(
          `[data-message-id="${CSS.escape(firstId)}"]`,
        )
        ?.getBoundingClientRect().top
    : undefined;
  suppressAutoScroll.value = true;
  try {
    await loadEarlierMessages(sessionId);
    if (currSessionId.value !== sessionId) return;
    await nextTick();
    if (beforeTop == null || !container || !firstId) return;
    const row = container.querySelector<HTMLElement>(
      `[data-message-id="${CSS.escape(firstId)}"]`,
    );
    if (row) {
      const currentScrollTop = Math.max(0, container.scrollTop);
      const userScrollDelta = currentScrollTop - beforeScrollTop;
      container.scrollTop +=
        row.getBoundingClientRect().top - beforeTop + userScrollDelta;
      lastMessagesScrollTop = Math.max(0, container.scrollTop);
      lastMessagesScrollHeight = container.scrollHeight;
      lastMessagesClientHeight = container.clientHeight;
    }
  } finally {
    suppressAutoScroll.value = false;
  }
}

async function retryCurrentSessionLoad() {
  const sessionId = currSessionId.value;
  if (!sessionId || activeSessionPagination.value?.loading) return;
  if (activeMessages.value.length && activeSessionPagination.value?.has_more) {
    await loadEarlierWithAnchor();
    return;
  }
  await syncActiveSessionConfig(sessionId, { loadHistory: true });
}

async function deleteThread(thread: ChatThread) {
  if (deletingThread.value) return;
  if (!(await askForConfirmation(tm("thread.confirmDelete"), confirmDialog)))
    return;
  deletingThread.value = true;
  try {
    await chatApi.deleteThread(thread.thread_id);
    removeThreadFromMessages(thread.thread_id);
    if (activeThread.value?.thread_id === thread.thread_id) {
      threadPanelOpen.value = false;
      activeThread.value = null;
    }
  } catch (error) {
    console.error("Failed to delete thread:", error);
  } finally {
    deletingThread.value = false;
  }
}

function removeThreadFromMessages(threadId: string) {
  for (const message of activeMessages.value) {
    if (!message.threads?.length) continue;
    message.threads = message.threads.filter(
      (thread) => thread.thread_id !== threadId,
    );
  }
}

async function handleFilesSelected(files: FileList | File[]) {
  const selectedFiles = Array.from(files || []);
  for (const file of selectedFiles) {
    if (file.type.startsWith("image/")) {
      await processAndUploadImage(file);
    } else {
      await processAndUploadFile(file);
    }
  }
}

function handleMessagesInteraction(
  event: WheelEvent | TouchEvent | PointerEvent | KeyboardEvent,
) {
  if (event instanceof WheelEvent) {
    if (event.ctrlKey || event.deltaY === 0) return;
    autoScrollPaused.value = true;
    scrollIntent = Math.sign(event.deltaY);
  } else if (event.type === "touchstart" || event.type === "touchmove") {
    const touch = (event as TouchEvent).touches[0];
    if (!touch) return;
    if (event.type === "touchstart") {
      touchScrollY = touch.clientY;
      return;
    }
    autoScrollPaused.value = true;
    scrollIntent = Math.sign(touchScrollY - touch.clientY);
    touchScrollY = touch.clientY;
  } else if (event instanceof KeyboardEvent) {
    const target = event.target as HTMLElement;
    if (
      target.closest("input, textarea, select, [contenteditable], button, a")
    ) {
      return;
    }
    if (
      ["ArrowUp", "PageUp", "Home"].includes(event.key) ||
      (event.key === " " && event.shiftKey)
    ) {
      scrollIntent = -1;
    } else if (["ArrowDown", "PageDown", "End", " "].includes(event.key)) {
      scrollIntent = 1;
    } else {
      return;
    }
    autoScrollPaused.value = true;
  } else {
    autoScrollPaused.value = true;
    scrollIntent = 0;
    shouldStickToBottom.value = false;
  }
  if (scrollIntent < 0) shouldStickToBottom.value = false;
}

function handleMessagesScroll() {
  threadSelection.visible = false;
  const container = messagesContainer.value;
  if (!container) return;
  const maxScrollTop = Math.max(
    0,
    container.scrollHeight - container.clientHeight,
  );
  const scrollTop = Math.max(0, container.scrollTop);
  const previousTop = Math.min(lastMessagesScrollTop, maxScrollTop);
  const contentGrew = container.scrollHeight > lastMessagesScrollHeight + 1;
  const wasAtBottom =
    lastMessagesScrollHeight > 0 &&
    lastMessagesScrollHeight -
      lastMessagesScrollTop -
      lastMessagesClientHeight <=
      2;
  isAwayFromBottom.value = maxScrollTop - scrollTop > 2;

  // A growing message list can emit a scroll event before the browser has
  // adjusted scrollTop. Keep following when we were already at the bottom;
  // only explicit user interaction should pause auto-scroll.
  const causedByContentGrowth =
    contentGrew &&
    wasAtBottom &&
    !autoScrollPaused.value &&
    scrollIntent >= 0 &&
    scrollTop >= previousTop;

  if (causedByContentGrowth) {
    shouldStickToBottom.value = true;
    isAwayFromBottom.value = false;
    scrollToBottom();
  } else if (isAwayFromBottom.value || scrollTop < previousTop) {
    autoScrollPaused.value = true;
    shouldStickToBottom.value = false;
  } else if (
    scrollTop > previousTop &&
    !isAwayFromBottom.value &&
    scrollIntent >= 0
  ) {
    autoScrollPaused.value = false;
    shouldStickToBottom.value = true;
  }
  lastMessagesScrollTop = scrollTop;
  lastMessagesScrollHeight = container.scrollHeight;
  lastMessagesClientHeight = container.clientHeight;
  maybeLoadEarlierOnScroll(container);
}

function loadMoreSessions() {
  const container = sidebarContent.value;
  if (
    !sessionsExpanded.value ||
    !container ||
    container.clientHeight === 0 ||
    (isMobile.value && !mobileDrawer.open) ||
    !sessionsPagination.hasMore ||
    sessionsPagination.loading ||
    sessionsPagination.error
  )
    return;
  if (
    container.scrollHeight - container.scrollTop - container.clientHeight > 120
  )
    return;
  void getSessions(true);
}

function maybeLoadEarlierOnScroll(container: HTMLElement) {
  const sessionId = currSessionId.value;
  const pagination = activeSessionPagination.value;
  if (!sessionId || !pagination) return;
  if (!pagination.has_more || pagination.loading || pagination.error) return;
  if (container.scrollHeight <= container.clientHeight) return;
  if (container.scrollTop > LOAD_EARLIER_SCROLL_THRESHOLD) return;
  void loadEarlierWithAnchor();
}

function scrollToBottom(resumeFollowing = false) {
  if (resumeFollowing) {
    autoScrollPaused.value = false;
    shouldStickToBottom.value = true;
    scrollIntent = 0;
  }
  // Coalesce stream, mutation, and resize notifications into one scroll per frame.
  if (autoScrollFrame !== null) return;
  autoScrollFrame = window.requestAnimationFrame(() => {
    autoScrollFrame = null;
    const container = messagesContainer.value;
    // Recheck after rendering so queued stream updates cannot override user intent.
    if (
      !container ||
      suppressAutoScroll.value ||
      autoScrollPaused.value ||
      !shouldStickToBottom.value
    )
      return;
    container.scrollTop = container.scrollHeight;
    lastMessagesScrollTop = Math.max(0, container.scrollTop);
    lastMessagesScrollHeight = container.scrollHeight;
    lastMessagesClientHeight = container.clientHeight;
    isAwayFromBottom.value = false;
  });
}

async function focusChatInput() {
  await nextTick();
  window.requestAnimationFrame(() => {
    inputRef.value?.focusInput();
  });
}

async function stopCurrentSession() {
  if (!currSessionId.value) return;
  try {
    await stopSession(currSessionId.value);
  } catch (error) {
    console.error("Failed to stop session:", error);
  }
}
</script>

<style scoped>
.chat-ui {
  /* Side panels live inside .chat-main, which already starts below the 40px
     window toolbar. Keep them flush with the content area's top edge. */
  --chat-panel-top-offset: 0px;
  --chat-session-active-bg: rgba(var(--v-theme-on-surface), 0.05);
  --chat-page-bg: #fdfcfc;
  --chat-border: #f2f2f2;
  --chat-muted: rgba(var(--v-theme-on-surface), 0.62);
  --chat-section-label: rgba(var(--v-theme-on-surface), 0.48);
  --chat-content-width: 76%;
  --chat-content-max-width: 760px;
  /* Containing block for right panels positioned inside the chat area. */
  position: relative;
  display: flex;
  height: 100%;
  min-height: 0;
  overflow: hidden;
  background: var(--chat-page-bg);
  color: rgb(var(--v-theme-on-surface));
  font-family:
    system-ui,
    -apple-system,
    BlinkMacSystemFont,
    "Segoe UI",
    Roboto,
    Oxygen,
    Ubuntu,
    Cantarell,
    "Open Sans",
    "Helvetica Neue",
    sans-serif;
}

.chat-ui.is-dark {
  --chat-session-active-bg: rgba(255, 255, 255, 0.08);
  --chat-page-bg: rgb(var(--v-theme-background));
  --chat-border: rgba(255, 255, 255, 0.1);
  --chat-section-label: rgba(255, 255, 255, 0.5);
}

.chat-ui.is-dark .chat-sidebar {
  border-right-color: rgba(255, 255, 255, 0.06);
}

/* Match the shell's dynamic viewport sizing so the drawer's bottom (session list
   tail and the Settings footer) stays above the mobile browsers' toolbar area. */
.chat-sidebar {
  top: 0 !important;
  height: 100dvh !important;
  background: var(--astrbot-chrome-bg, rgb(var(--v-theme-surface)));
  border-right: 0;
  user-select: none;
}

.chat-sidebar--paired {
  border-radius: 16px 0 0 16px;
  animation: paired-sidebar-enter 360ms cubic-bezier(0.22, 1, 0.36, 1);
}
.chat-sidebar--paired .chat-sidebar-rail-icon-stack .sidebar-panel-toggle-icon {
  opacity: 1;
  visibility: visible;
}
@keyframes paired-sidebar-enter {
  from { opacity: 0; clip-path: inset(0 0 0 100%); }
  to { opacity: 1; clip-path: inset(0); }
}
@media (prefers-reduced-motion: reduce) {
  .chat-sidebar--paired { animation: none; }
}

.chat-sidebar.collapsed {
  background: var(--astrbot-chrome-bg, rgb(var(--v-theme-surface)));
  border-right: 0;
}

/* Starts below the toolbar band, which is the desktop window's drag region. */
.chat-sidebar-resize-handle {
  position: absolute;
  top: var(--astrbot-toolbar-height, 42px);
  bottom: 0;
  right: -3px;
  width: 7px;
  z-index: 2;
  cursor: col-resize;
  touch-action: none;
}
.chat-sidebar-resize-handle::after {
  content: "";
  position: absolute;
  inset: 0 3px;
  background: rgb(var(--v-theme-primary));
  opacity: 0;
  transition: opacity 150ms ease;
}
.chat-sidebar-resize-handle:focus-visible::after,
.chat-sidebar.resizing .chat-sidebar-resize-handle::after {
  opacity: 0.35;
}
/* Follow the pointer without the drawer and page width animations. */
.chat-sidebar.resizing,
:global(.v-application:has(.chat-sidebar.resizing) .v-main) {
  transition: none !important;
}
@media (prefers-reduced-motion: reduce) {
  .chat-sidebar-resize-handle::after {
    transition: none;
  }
}

.chat-sidebar :deep(.v-navigation-drawer__content) {
  display: flex;
  flex-direction: column;
  height: 100%;
}

/* The header draws across the whole width, above the full-height chat sidebar. */
:global(.chat-sidebar .v-navigation-drawer__content) {
  /* Seat the brand's top edge at the content area's top edge, fully below the toolbar. */
  padding-top: calc(var(--astrbot-toolbar-height, 42px) - 10px);
  box-sizing: border-box;
}

/* Off macOS the chat sidebar owns the top-left corner, so the brand sits in the
   toolbar band itself instead of clearing it. */
:global(html:not([data-astrbot-desktop-platform='macos']) .chat-sidebar .v-navigation-drawer__content) {
  padding-top: 4px;
}

:global(html:not([data-astrbot-desktop-platform='macos']) .chat-sidebar .chat-sidebar-brand) {
  min-height: var(--astrbot-toolbar-height, 42px);
}

/* On macOS the chat sidebar stays transparent; the shared tint is painted behind it. */
:global(html[data-astrbot-desktop-platform='macos'] .chat-sidebar) {
  background: transparent !important;
}

/* A temporary (mobile) drawer floats above the page, so the vibrancy
   transparency would let content bleed through; keep it opaque instead. */
:global(html[data-astrbot-desktop-platform='macos'] .chat-sidebar.v-navigation-drawer--temporary) {
  background: var(--astrbot-chrome-bg, rgb(var(--v-theme-surface))) !important;
  box-shadow: 0 8px 24px rgba(0, 0, 0, 0.16) !important;
  z-index: 1007 !important;
}

/* Off macOS the chat sidebar is opaque and owns the top-left corner: it must paint
   above the header's left zone so the brand stays visible in the toolbar band. */
:global(html:not([data-astrbot-desktop-platform='macos']) .chat-sidebar) {
  z-index: 1007 !important;
}

/* The dark chat sidebar uses its own palette; match the corner notch to it. */
:global(html:not([data-astrbot-desktop-platform='macos']) .v-application.v-theme--PurpleThemeDark .v-main.chat-main) {
  background-image: linear-gradient(
    to right,
    var(--astrbot-chrome-bg, #242424) 0 calc(var(--v-layout-left) + 12px),
    transparent calc(var(--v-layout-left) + 12px) 100%
  ) !important;
}

/* The chat header is in-flow, so the old absolute-header top offset is dead space;
   drop it so the sub-header sits directly under the toolbar band. */
:global(.chat-main) {
  padding-top: 0 !important;
}

.sidebar-page-navigation .sidebar-top > :not(.chat-sidebar-brand),
.sidebar-page-navigation .sidebar-content {
  animation: sidebar-page-forward 180ms ease-out;
}

@keyframes sidebar-page-forward {
  from { opacity: 0; transform: translateX(16px); }
  to { opacity: 1; transform: translateX(0); }
}

@media (prefers-reduced-motion: reduce) {
  .sidebar-page-navigation .sidebar-top > :not(.chat-sidebar-brand),
  .sidebar-page-navigation .sidebar-content {
    animation: none;
  }
}

.sidebar-top {
  padding: 0 16px 2px;
}

.chat-sidebar.collapsed .sidebar-top {
  width: 56px;
  box-sizing: border-box;
  display: flex;
  flex-direction: column;
  align-items: center;
  padding: 0 0 2px;
}

.chat-sidebar-brand {
  min-height: 50px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 0 10px 2px;
}

/* Force the brand onto its own compositing layer: on the macOS vibrancy window
   the inline SVG logo can fail to paint after a webview reload. */
.chat-sidebar-brand .chat-sidebar-brand-logo {
  transform: translateZ(0);
}

.chat-sidebar-brand.collapsed {
  width: 36px;
  justify-content: center;
  padding: 0 0 2px;
}

.chat-sidebar-brand-title {
  min-width: 0;
  display: flex;
  align-items: center;
  /* The ChatUI brand has a 2px logo optical correction below, so its layout
     gap is 6px to match the dashboard brand's resulting visual spacing. */
  gap: 6px;
  color: rgb(var(--v-theme-on-surface));
  line-height: 1.05;
}

.chat-sidebar-brand-logo {
  width: 22px;
  height: 22px;
  flex: 0 0 22px;
  display: block;
}

.chat-sidebar-brand-title .chat-sidebar-brand-logo {
  transform: translateX(-2px);
}

.chat-sidebar-brand-copy {
  min-width: 0;
  display: inline-flex;
  align-items: baseline;
  gap: 5px;
}

.chat-sidebar-brand-name {
  font-size: 18px;
  font-weight: 800;
}

.chat-sidebar-brand-mode {
  color: var(--chat-muted);
  font-size: 18px;
  font-weight: 500;
}

.chat-sidebar-brand-toggle {
  width: 36px;
  height: 36px;
  min-width: 36px;
  background: transparent !important;
  box-shadow: none !important;
  color: var(--chat-muted);
}

.chat-sidebar-brand-toggle :deep(.v-btn__overlay) {
  opacity: 0 !important;
}

.chat-sidebar-rail-btn {
  border: 0;
  border-radius: var(--astrbot-radius-navigation);
  background: transparent;
  color: rgb(var(--v-theme-on-surface));
  cursor: pointer;
  display: grid;
  place-items: center;
  padding: 0;
}

.chat-sidebar-brand-toggle:hover {
  background: transparent !important;
  color: rgba(var(--v-theme-on-surface), 0.9);
}

.chat-sidebar-rail-icon-stack {
  width: 24px;
  height: 24px;
  display: grid;
  place-items: center;
}

.chat-sidebar-rail-icon-stack > * {
  grid-area: 1 / 1;
}

.chat-sidebar-brand-logo--collapsed {
  width: 20px;
  height: 20px;
  transition:
    opacity 0.14s ease,
    visibility 0.14s ease;
  opacity: 1;
  visibility: visible;
}

.chat-sidebar-rail-icon-stack .sidebar-panel-toggle-icon {
  transition:
    opacity 0.14s ease,
    visibility 0.14s ease;
  opacity: 0;
  visibility: hidden;
}

.chat-sidebar-brand-toggle:hover .chat-sidebar-brand-logo--collapsed,
.chat-sidebar-brand-toggle:focus-visible .chat-sidebar-brand-logo--collapsed {
  opacity: 0;
  visibility: hidden;
}

.chat-sidebar-brand-toggle:hover .sidebar-panel-toggle-icon,
.chat-sidebar-brand-toggle:focus-visible .sidebar-panel-toggle-icon {
  opacity: 1;
  visibility: visible;
}

.sidebar-panel-toggle-icon {
  flex: 0 0 auto;
}

.new-chat-btn,
.settings-btn {
  color: rgb(var(--v-theme-on-surface));
  border-radius: var(--astrbot-radius-navigation);
}

.sidebar-action-icon {
  color: currentcolor;
  flex: 0 0 auto;
  stroke-width: 2;
}

.new-chat-btn:not(.icon-only) .sidebar-action-icon {
  margin-right: 12px !important;
}

.new-chat-btn,
.settings-btn {
  width: 100%;
  min-height: 36px;
  height: 36px;
  justify-content: flex-start;
  border-radius: var(--astrbot-radius-navigation);
  text-transform: none;
  letter-spacing: 0;
  font-size: 14px;
  font-weight: 500;
}

.sidebar-back-btn {
  margin-top: 8px;
  margin-bottom: 2px;
}

.sidebar-provider-btn {
  margin-bottom: 2px;
}

.new-chat-btn:not(.icon-only),
.settings-btn:not(.icon-only) {
  padding-inline: 10px;
}

.new-chat-btn.icon-only,
.settings-btn.icon-only {
  width: 36px !important;
  height: 36px !important;
  min-width: 36px !important;
  margin-inline: auto;
  padding: 0 !important;
  justify-content: center;
}

.chat-sidebar.collapsed .new-chat-btn.icon-only :deep(.v-btn__content),
.chat-sidebar.collapsed .settings-btn.icon-only :deep(.v-btn__content) {
  display: flex;
  align-items: center;
  justify-content: center;
}

.new-chat-btn :deep(.v-btn__content),
.settings-btn :deep(.v-btn__content) {
  min-width: 0;
  font-size: 14px;
  line-height: 20px;
}

.chat-sidebar.collapsed .sidebar-footer {
  display: flex;
  justify-content: center;
}

.new-chat-btn:hover,
.settings-btn:hover {
  background: var(--chat-session-active-bg);
}

.sidebar-workspace-btn--active {
  background: var(--chat-session-active-bg);
  color: rgb(var(--v-theme-on-surface));
}

.sidebar-content {
  flex: 1;
  overflow-y: auto;
  padding: 2px 16px 12px;
  display: flex;
  flex-direction: column;
  gap: 0;
}

.sidebar-section {
  flex: 0 0 auto;
}

.sidebar-section-header {
  min-height: 24px;
  display: flex;
  align-items: center;
  padding: 0 10px;
  color: var(--chat-section-label);
  font-size: 12px;
  font-weight: 500;
}

.session-section-toggle {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  min-height: 36px;
  color: inherit;
  font: inherit;
  cursor: pointer;
}

.session-section-toggle:hover {
  color: rgb(var(--v-theme-on-surface));
}

.session-section-toggle .expanded-chevron {
  opacity: 0;
}

.session-section-toggle:hover .expanded-chevron,
.session-section-toggle:focus-visible .expanded-chevron {
  opacity: 1;
}

.session-list {
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.session-item {
  width: 100%;
  min-height: 30px;
  border: 0;
  border-radius: var(--astrbot-radius-navigation);
  background: transparent;
  color: inherit;
  display: flex;
  align-items: center;
  gap: 7px;
  padding: 4px 10px;
  position: relative;
  box-sizing: border-box;
  cursor: pointer;
  text-align: left;
}

.session-item:hover {
  background: var(--chat-session-active-bg);
}

/* Active session stays clearly highlighted (subtle in light mode otherwise). */
.session-item.active {
  background: rgba(var(--v-theme-primary), 0.22);
}

.session-item.running {
  padding-right: 27px;
}

.session-item:hover,
.session-item:focus-within {
  padding-right: 56px;
}

.session-title {
  min-width: 0;
  flex: 1;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 14px;
  font-weight: 500;
}

.session-progress {
  position: absolute;
  right: 4px;
  top: 50%;
  transform: translateY(-50%);
  flex-shrink: 0;
  transition:
    opacity 0.14s ease,
    visibility 0.14s ease;
}

.session-actions {
  display: flex;
  align-items: center;
  gap: 2px;
  flex-shrink: 0;
  opacity: 0;
  pointer-events: none;
  position: absolute;
  right: 0;
  top: 50%;
  transform: translateY(-50%);
  visibility: hidden;
}

.session-item:hover .session-actions,
.session-item:focus-within .session-actions {
  opacity: 1;
  pointer-events: auto;
  visibility: visible;
}

.session-item:hover .session-progress,
.session-item:focus-within .session-progress {
  opacity: 0;
  visibility: hidden;
}

.session-action-btn {
  color: var(--chat-muted);
}

.session-action-btn:hover {
  color: rgb(var(--v-theme-on-surface));
}

.sidebar-footer {
  margin-top: auto;
  padding: 10px 16px 14px;
}

.chat-sidebar.collapsed .sidebar-footer {
  width: 56px;
  box-sizing: border-box;
  padding-inline: 10px;
}

.chat-main {
  flex: 1;
  min-width: 0;
  height: 100%;
  display: flex;
  flex-direction: column;
  position: relative;
  box-sizing: border-box;
  padding-top: 50px;
}

.provider-workspace-shell {
  flex: 1;
  min-height: 0;
  overflow: hidden;
}

.onboarding-workspace-shell {
  flex: 1;
  min-height: 0;
  display: flex;
  flex-direction: column;
  overflow: hidden;
}

.provider-workspace-page {
  height: 100%;
  min-height: 0;
}

.conversation-stack {
  flex: 1;
  min-height: 0;
  display: flex;
  flex-direction: column;
  position: relative;
}

/* 全区域拖拽上传遮罩 */
.chat-drop-overlay {
  position: absolute;
  top: 0;
  left: 0;
  right: 0;
  bottom: 0;
  z-index: 100;
  pointer-events: none;
  display: flex;
  align-items: center;
  justify-content: center;
  background-color: rgba(var(--v-theme-primary), 0.12);
  border: 2px dashed rgba(var(--v-theme-primary), 0.45);
  border-radius: 16px;
}

.chat-drop-overlay-content {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 8px;
}

.chat-drop-text {
  font-size: 16px;
  font-weight: 500;
  color: rgb(var(--v-theme-primary));
}

.drop-fade-enter-active,
.drop-fade-leave-active {
  transition: opacity 0.2s ease;
}

.drop-fade-enter-from,
.drop-fade-leave-to {
  opacity: 0;
}

.conversation-stack.is-empty {
  display: flex;
  flex-direction: column;
  justify-content: center;
  gap: 28px;
}
.workbench-launcher {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 30px;
  height: 30px;
  border-radius: var(--astrbot-radius-control);
  color: rgb(var(--v-theme-on-surface));
  cursor: pointer;
  -webkit-app-region: no-drag;
}
.workbench-launcher:hover {
  background: rgba(var(--v-theme-on-surface), 0.08);
}

.messages-panel {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  overscroll-behavior-y: contain;
  overflow-anchor: auto;
  padding: 24px 0 calc(var(--chat-composer-height, 82px) + 34px);
  scroll-padding-bottom: calc(var(--chat-composer-height, 82px) + 34px);
}

.messages-panel.history-anchor-locked {
  overflow-anchor: none;
}

.history-loading {
  z-index: 2;
  pointer-events: none;
}

.conversation-stack.is-empty .messages-panel {
  flex: none;
  min-height: auto;
  overflow: visible;
  padding: 0;
  scroll-padding-bottom: 0;
}

.messages-list-shell {
  width: var(--chat-content-width);
  max-width: var(--chat-content-max-width);
  margin: 0 auto;
}

.center-state,
.welcome-state {
  height: 100%;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  text-align: center;
}

.history-load-error {
  margin: 0 auto 12px;
}

.conversation-stack.is-empty .welcome-state {
  height: auto;
}

.welcome-title {
  font-family: "Outfit", "Noto Sans", sans-serif;
  font-size: 28px;
  font-weight: 800;
}

.welcome-subtitle {
  margin-top: 8px;
  color: var(--chat-muted);
  font-size: 16px;
}

.thread-selection-action {
  position: fixed;
  z-index: 1200;
  pointer-events: auto;
}

.thread-selection-button {
  min-height: 34px;
  padding: 0 14px;
  border: 1px solid rgba(var(--v-theme-on-surface), 0.14);
  border-radius: 999px;
  background: rgb(var(--v-theme-surface));
  color: rgb(var(--v-theme-on-surface));
  box-shadow: 0 10px 28px rgba(0, 0, 0, 0.14);
  font-size: 13px;
  font-weight: 500;
  cursor: pointer;
}

.composer-shell {
  position: relative;
  z-index: 3;
  isolation: isolate;
  background: transparent;
  padding: 0 0 18px;
}

.scroll-to-bottom {
  position: absolute;
  top: -48px;
  left: 50%;
  transform: translateX(-50%);
  z-index: 2;
  width: 36px;
  height: 36px;
  display: flex;
  align-items: center;
  justify-content: center;
  border: 1px solid rgba(var(--v-theme-on-surface), 0.12);
  border-radius: 50%;
  background: rgb(var(--v-theme-surface));
  color: rgb(var(--v-theme-on-surface));
  cursor: pointer;
  pointer-events: auto;
}

.scroll-to-bottom:hover {
  background: rgb(var(--v-theme-surface-variant));
}

.scroll-running-dots {
  display: flex;
  gap: 3px;
}

.scroll-running-dots span {
  width: 3px;
  height: 3px;
  border-radius: 50%;
  background: currentColor;
  animation: scroll-dot-pulse 1.2s ease-in-out infinite;
}

.scroll-running-dots span:nth-child(2) {
  animation-delay: 0.15s;
}

.scroll-running-dots span:nth-child(3) {
  animation-delay: 0.3s;
}

@keyframes scroll-dot-pulse {
  0%,
  80%,
  100% {
    opacity: 0.3;
  }
  40% {
    opacity: 1;
  }
}

@media (prefers-reduced-motion: reduce) {
  .scroll-running-dots span {
    animation: none;
  }
}

.conversation-stack:not(.is-empty) .composer-shell {
  position: absolute;
  right: 0;
  bottom: 0;
  left: 0;
  pointer-events: none;
}

.conversation-stack:not(.is-empty) .composer-shell::before {
  content: "";
  position: absolute;
  z-index: 0;
  top: 32px;
  right: 0;
  bottom: 0;
  left: 0;
  pointer-events: none;
  background: var(--chat-page-bg);
}

.composer-shell :deep(.input-area),
.project-composer-shell :deep(.input-area) {
  padding-top: 0;
  padding-inline: 0;
  border-top: 0;
}

.conversation-stack:not(.is-empty) .composer-shell :deep(.input-area) {
  position: relative;
  z-index: 1;
  pointer-events: none;
  background: transparent;
}

.conversation-stack:not(.is-empty) .composer-shell :deep(.input-container) {
  pointer-events: auto;
}

.conversation-stack.is-empty .composer-shell {
  padding-bottom: 0;
}

kbd {
  padding: 1px 5px;
  border-radius: 4px;
  background: rgba(var(--v-theme-on-surface), 0.08);
  font: inherit;
}

:deep(.paragraph-node) {
  margin: 0.5rem 0;
}

:deep(.list-node) {
  margin-top: 0.5rem;
  margin-bottom: 0.5rem;
}

@media (min-width: 761px) {
  .chat-main.has-side-panel {
    --chat-content-width: calc(100% - 40px);
  }

  .messages-list-shell,
  .composer-shell :deep(.input-container) {
    transition:
      width 320ms cubic-bezier(0.22, 1, 0.36, 1),
      max-width 320ms cubic-bezier(0.22, 1, 0.36, 1);
  }
}

@media (prefers-reduced-motion: reduce) {
  .messages-list-shell,
  .composer-shell :deep(.input-container) {
    transition: none;
  }
}

@media (max-width: 760px) {
  .messages-panel {
    padding: 18px 0 calc(var(--chat-composer-height, 72px) + 20px);
    scroll-padding-bottom: calc(var(--chat-composer-height, 72px) + 20px);
  }

  .conversation-stack.is-empty .messages-panel {
    padding: 0;
    scroll-padding-bottom: 0;
  }

  .messages-list-shell {
    width: calc(100% - 20px);
    max-width: 100%;
  }

  .composer-shell,
  .project-composer-shell {
    padding: 0;
  }
}
</style>
