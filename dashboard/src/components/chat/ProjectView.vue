<template>
  <div class="project-sessions-container fade-in">
    <section class="project-header">
      <div class="project-title-row d-flex align-center">
        <span class="project-header-emoji" aria-hidden="true">
          {{ project?.emoji || "📁" }}
        </span>
        <div class="project-title-copy">
          <h2 class="project-header-title text-truncate">{{ project?.title }}</h2>
          <p class="project-header-description" v-if="project?.description">
            {{ project.description }}
          </p>
        </div>
      </div>
      <div
        v-if="workspaceSummary"
        class="project-workspace-summary d-flex align-center ga-2"
        :title="workspaceSummary"
      >
        <FolderCog :size="15" />
        <span>{{ workspaceSummary }}</span>
      </div>
    </section>

    <section class="project-sessions-list">
      <div v-if="sessions.length > 0" class="project-session-list">
        <button
          v-for="session in sessions"
          :key="session.session_id"
          type="button"
          @click="$emit('selectSession', session.session_id)"
          class="project-session-item"
        >
          <span class="project-session-copy d-flex flex-column">
            <span class="project-session-title">
              {{ session.display_name || tm("conversation.newConversation") }}
            </span>
            <span class="project-session-time">
              {{ formatDate(session.updated_at) }}
            </span>
          </span>
          <span class="session-actions">
            <button
              type="button"
              class="project-session-action"
              :title="tm('conversation.editDisplayName')"
              @click.stop="
                $emit(
                  'editSessionTitle',
                  session.session_id,
                  session.display_name ?? '',
                )
              "
            >
              <Pencil :size="17" />
            </button>
            <button
              type="button"
              class="project-session-action delete-session-btn"
              :title="tm('actions.deleteChat')"
              @click.stop="handleDeleteSession(session)"
            >
              <Trash2 :size="17" />
            </button>
          </span>
        </button>
      </div>
      <div v-else class="no-sessions-in-project d-flex flex-column align-center justify-center">
        <MessageSquare :size="22" />
        <p>{{ tm("project.noSessions") }}</p>
      </div>
    </section>

    <div class="project-input-slot">
      <slot></slot>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed } from "vue";
import { FolderCog, MessageSquare, Pencil, Trash2 } from "@lucide/vue";
import { useModuleI18n } from "@/i18n/composables";
import type { Project } from "@/components/chat/ProjectList.vue";
import { askForConfirmation, useConfirmDialog } from "@/utils/confirmDialog";

interface Session {
  session_id: string;
  display_name?: string | null;
  updated_at: string;
}

interface Props {
  project?: Project | null;
  sessions: Session[];
}

const props = defineProps<Props>();

const emit = defineEmits<{
  selectSession: [sessionId: string];
  editSessionTitle: [sessionId: string, title: string];
  deleteSession: [sessionId: string];
}>();

const { tm } = useModuleI18n("features/chat");

const confirmDialog = useConfirmDialog();

const workspaceSummary = computed(() => {
  const project = props.project;
  if (!project) return "";
  const workspaceType = project.workspace_type || "session";
  if (workspaceType === "session") {
    return tm("project.workspace.session");
  }
  const path = project.resolved_workspace_path || project.workspace_path || "";
  if (workspaceType === "project") {
    return path
      ? `${tm("project.workspace.project")} · ${path}`
      : tm("project.workspace.project");
  }
  return path
    ? `${tm("project.workspace.custom")} · ${path}`
    : tm("project.workspace.custom");
});

function formatDate(dateString: string): string {
  return new Date(dateString).toLocaleString();
}

async function handleDeleteSession(session: Session) {
  const sessionTitle =
    session.display_name || tm("conversation.newConversation");
  const message = tm("conversation.confirmDelete", { name: sessionTitle });
  if (await askForConfirmation(message, confirmDialog)) {
    emit("deleteSession", session.session_id);
  }
}
</script>

<style lang="scss" scoped>
.project-sessions-container {
  height: 100%;
  box-sizing: border-box;
  display: flex;
  flex-direction: column;
  align-items: center;
  padding: clamp(44px, 8vh, 88px) 32px 24px;
  overflow: hidden;
}

.project-header {
  flex: 0 0 auto;
  width: var(--chat-content-width, 76%);
  max-width: var(--chat-content-max-width, 760px);
  margin: 0 auto var(--astrbot-space-4-5);
}

.project-title-row {
  gap: var(--astrbot-space-2-5);
  min-width: 0;
}

.project-header-emoji {
  flex: 0 0 auto;
  font-size: 28px;
  line-height: 1;
}

.project-title-copy {
  min-width: 0;
}

.project-header-title {
  margin: 0;
  color: var(--astrbot-color-on-surface);
  font-size: 28px;
  font-weight: 750;
  line-height: 1.12;
}

.project-header-description {
  margin: 5px 0 0;
  color: rgba(var(--v-theme-on-surface), 0.56);
  font-size: var(--astrbot-font-size-body);
  line-height: 1.45;
}

.project-workspace-summary {
  max-width: 100%;
  margin-top: var(--astrbot-space-3);
  color: rgba(var(--v-theme-on-surface), 0.52);
  font-size: var(--astrbot-font-size-sm);
  line-height: 18px;
}

.project-workspace-summary svg {
  flex: 0 0 auto;
  stroke-width: 2;
}

.project-workspace-summary span {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.project-input-slot {
  flex: 0 0 auto;
  width: 100%;
  padding-top: var(--astrbot-space-4-5);
}

.project-sessions-list {
  flex: 1;
  min-height: 0;
  width: var(--chat-content-width, 76%);
  max-width: var(--chat-content-max-width, 760px);
  overflow-y: auto;
  background-color: transparent !important;
}

.project-session-list {
  display: flex;
  flex-direction: column;
  gap: var(--astrbot-space-0-5);
}

.project-session-item {
  width: 100%;
  min-height: 54px;
  border: 0;
  border-radius: var(--astrbot-radius-navigation);
  background: transparent !important;
  color: var(--astrbot-color-on-surface);
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--astrbot-space-4);
  padding: var(--astrbot-space-2) var(--astrbot-space-2-5);
  cursor: pointer;
  text-align: left;
}

.project-session-item:hover {
  background-color: rgba(var(--v-theme-on-surface), 0.04) !important;
}

.project-session-item:hover .session-actions {
  opacity: 1;
  visibility: visible;
}

.project-session-copy {
  min-width: 0;
  flex: 1;
  gap: var(--astrbot-space-0-5);
}

.project-session-title {
  overflow: hidden;
  font-size: 15px;
  font-weight: 520;
  line-height: 20px;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.project-session-time {
  color: rgba(var(--v-theme-on-surface), 0.52);
  font-size: var(--astrbot-font-size-md);
  line-height: 18px;
}

.session-actions {
  display: flex;
  align-items: center;
  gap: var(--astrbot-space-1);
  flex: 0 0 auto;
  opacity: 0;
  transition: opacity 0.14s ease;
  visibility: hidden;
}

.project-session-action {
  width: 32px;
  height: 32px;
  border: 0;
  border-radius: var(--astrbot-radius-md);
  background: transparent;
  color: rgba(var(--v-theme-on-surface), 0.72);
  display: inline-flex;
  align-items: center;
  justify-content: center;
  cursor: pointer;
}

.project-session-action:hover {
  background: var(--astrbot-color-hover);
  color: var(--astrbot-color-on-surface);
}

.delete-session-btn {
  color: rgb(var(--v-theme-error));
}

.no-sessions-in-project {
  padding: var(--astrbot-space-6) 0;
  color: rgba(var(--v-theme-on-surface), 0.52);
}

.no-sessions-in-project p {
  margin: var(--astrbot-space-2) 0 0;
  font-size: var(--astrbot-font-size-body);
}

@media (max-width: 768px) {
  .project-sessions-container {
    padding: 28px 14px 16px;
  }

  .project-header,
  .project-sessions-list {
    width: calc(100% - 20px);
    max-width: 100%;
  }

  .project-header-title {
    font-size: 24px;
  }

  .session-actions {
    opacity: 1;
    visibility: visible;
  }
}

.fade-in {
  animation: fadeIn 0.3s ease-in-out;
}

@keyframes fadeIn {
  from {
    opacity: 0;
    transform: translateY(10px);
  }

  to {
    opacity: 1;
    transform: translateY(0);
  }
}
</style>
