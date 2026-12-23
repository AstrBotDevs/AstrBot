<template>
  <section class="sidebar-section project-list-shell">
    <div class="sidebar-section-header d-flex align-center justify-space-between">
      <button
        type="button"
        class="project-section-toggle d-inline-flex align-center ga-1 cursor-pointer"
        :aria-expanded="projectsExpanded"
        @click="projectsExpanded = !projectsExpanded"
      >
        <span>{{ tm("project.title") }}</span>
        <ChevronDown
          v-if="projectsExpanded"
          class="expanded-chevron"
          :size="16"
          aria-hidden="true"
        />
        <ChevronRight v-else :size="16" aria-hidden="true" />
      </button>
      <v-btn
        icon
        size="x-small"
        variant="text"
        class="section-action-btn"
        :title="tm('project.create')"
        @click="$emit('createProject')"
      >
        <Plus :size="18" />
      </v-btn>
    </div>

    <div v-show="projectsExpanded" class="project-list-wrap flex-column">
      <div v-if="!projects.length" class="project-list-empty">
        {{ tm("project.noProjects") }}
      </div>
      <div v-for="project in projects" :key="project.project_id">
        <div
          class="project-row project-item align-center text-left cursor-pointer"
          :class="{ active: selectedProjectId === project.project_id }"
          role="button"
          tabindex="0"
          @click="handleProjectClick(project)"
          @keydown.enter="handleProjectClick(project)"
          @keydown.space.prevent="handleProjectClick(project)"
        >
          <span class="project-emoji d-inline-flex align-center justify-center" aria-hidden="true">{{ project.emoji || "📁" }}</span>
          <span class="project-title-wrap d-inline-flex align-center">
            <span class="project-title flex-0-1">{{ project.title }}</span>
            <ChevronDown
              v-if="isProjectExpanded(project.project_id)"
              :size="16"
              class="project-chevron flex-0-0"
            />
            <ChevronRight v-else :size="16" class="project-chevron flex-0-0" />
          </span>
          <span class="project-actions flex-shrink-0 align-center" @click.stop>
            <v-btn
              icon
              size="x-small"
              variant="text"
              class="project-action-btn"
              :title="tm('project.edit')"
              @click="$emit('editProject', project)"
            >
              <Pencil :size="15" />
            </v-btn>
            <v-btn
              icon
              size="x-small"
              variant="text"
              class="project-action-btn"
              :title="tm('actions.deleteChat')"
              @click="handleDeleteProject(project)"
            >
              <Trash2 :size="15" />
            </v-btn>
          </span>
        </div>

        <Transition name="project-session-fade">
          <div
            v-if="isProjectExpanded(project.project_id)"
            class="project-session-list flex-column"
          >
            <div
              v-if="loadingProjectIds.includes(project.project_id)"
              class="project-session-empty"
            >
              <LoadingState variant="inline" class="mr-1" />
              {{ tm("project.loadingSessions") }}
            </div>
            <template v-else-if="projectSessionList(project.project_id).length">
              <div
                v-for="session in projectSessionList(project.project_id)"
                :key="session.session_id"
                class="project-session-row align-center text-left cursor-pointer"
                :class="{ active: activeSessionId === session.session_id }"
                role="button"
                tabindex="0"
                @click="$emit('selectSession', session.session_id)"
                @keydown.enter="$emit('selectSession', session.session_id)"
                @keydown.space.prevent="$emit('selectSession', session.session_id)"
              >
                <span class="project-session-title">
                  {{ sessionTitle(session) }}
                </span>
                <span class="project-session-actions flex-shrink-0 align-center" @click.stop>
                  <v-btn
                    icon
                    size="x-small"
                    variant="text"
                    class="project-action-btn"
                    :title="tm('conversation.editDisplayName')"
                    @click="
                      $emit(
                        'editSessionTitle',
                        session.session_id,
                        session.display_name || '',
                      )
                    "
                  >
                    <Pencil :size="15" />
                  </v-btn>
                  <v-btn
                    icon
                    size="x-small"
                    variant="text"
                    class="project-action-btn"
                    :title="tm('actions.deleteChat')"
                    @click="handleDeleteSession(project.project_id, session)"
                  >
                    <Trash2 :size="15" />
                  </v-btn>
                </span>
                <v-progress-circular
                  v-if="sessionRunning(session.session_id)"
                  class="project-session-progress"
                  indeterminate
                  size="14"
                  width="2"
                />
              </div>
            </template>
            <div v-else class="project-session-empty">
              {{ tm("project.noSessions") }}
            </div>
          </div>
        </Transition>
      </div>
    </div>
  </section>
</template>

<script setup lang="ts">
import LoadingState from "@/components/shared/LoadingState.vue";
import { chatPreferences } from "@/utils/chatPreferences";
import { ref, watch } from "vue";
import {
  ChevronDown,
  ChevronRight,
  Pencil,
  Plus,
  Trash2,
} from "@lucide/vue";
import { useModuleI18n } from "@/i18n/composables";
import { askForConfirmation, useConfirmDialog } from "@/utils/confirmDialog";

export interface Project {
  project_id: string;
  title: string;
  emoji?: string;
  description?: string;
  workspace_type?: "session" | "project" | "custom";
  workspace_path?: string | null;
  resolved_workspace_path?: string | null;
  created_at: string;
  updated_at: string;
}

export interface ProjectSession {
  session_id: string;
  display_name?: string | null;
  updated_at: string;
}

interface Props {
  projects: Project[];
  projectSessions: Record<string, ProjectSession[]>;
  loadingProjectIds: string[];
  selectedProjectId?: string | null;
  activeSessionId?: string | null;
  isSessionRunning?: (sessionId: string) => boolean;
}

const props = withDefaults(defineProps<Props>(), {
  selectedProjectId: null,
  activeSessionId: null,
});

const emit = defineEmits<{
  selectProject: [projectId: string];
  createProject: [];
  editProject: [project: Project];
  deleteProject: [projectId: string];
  toggleProject: [projectId: string, expanded: boolean];
  selectSession: [sessionId: string];
  editSessionTitle: [sessionId: string, title: string];
  deleteSession: [sessionId: string, projectId: string];
}>();

const { tm } = useModuleI18n("features/chat");
const confirmDialog = useConfirmDialog();

const projectsExpanded = ref(chatPreferences().global.projectsExpanded === true);

watch(projectsExpanded, (expanded) => {
  chatPreferences((preferences) => {
    preferences.global.projectsExpanded = expanded;
  });
});

const expandedProjectIds = ref<Set<string>>(readExpandedProjectIds());

watch(
  () => props.selectedProjectId,
  (projectId) => {
    if (projectId) {
      setProjectExpanded(projectId, true);
    }
  },
);

watch(
  () => props.projects.map((project) => project.project_id).join(","),
  () => {
    const validProjectIds = new Set(
      props.projects.map((project) => project.project_id),
    );
    expandedProjectIds.value.forEach((projectId) => {
      if (validProjectIds.has(projectId)) {
        emit("toggleProject", projectId, true);
      }
    });
  },
  { immediate: true },
);

function readExpandedProjectIds() {
  const ids = chatPreferences().global.expandedProjectIds;
  return new Set<string>(Array.isArray(ids) ? ids.filter((id) => typeof id === "string") : []);
}

function persistExpandedProjectIds() {
  chatPreferences((preferences) => {
    preferences.global.expandedProjectIds = [...expandedProjectIds.value];
  });
}

function isProjectExpanded(projectId: string) {
  return expandedProjectIds.value.has(projectId);
}

function setProjectExpanded(projectId: string, expanded: boolean) {
  const next = new Set(expandedProjectIds.value);
  if (expanded) {
    next.add(projectId);
  } else {
    next.delete(projectId);
  }
  expandedProjectIds.value = next;
  persistExpandedProjectIds();
  emit("toggleProject", projectId, expanded);
}

function handleProjectClick(project: Project) {
  const nextExpanded = !isProjectExpanded(project.project_id);
  setProjectExpanded(project.project_id, nextExpanded);
  emit("selectProject", project.project_id);
}

function projectSessionList(projectId: string) {
  return props.projectSessions[projectId] || [];
}

function sessionRunning(sessionId: string) {
  return props.isSessionRunning?.(sessionId) || false;
}

function sessionTitle(session: ProjectSession) {
  return session.display_name?.trim() || tm("conversation.newConversation");
}

async function handleDeleteProject(project: Project) {
  const message = tm("project.confirmDelete", { title: project.title });
  if (await askForConfirmation(message, confirmDialog)) {
    emit("deleteProject", project.project_id);
  }
}

async function handleDeleteSession(projectId: string, session: ProjectSession) {
  const message = tm("conversation.confirmDelete", {
    name: sessionTitle(session),
  });
  if (await askForConfirmation(message, confirmDialog)) {
    emit("deleteSession", session.session_id, projectId);
  }
}

</script>

<style lang="scss" scoped>
.project-list-shell {
  margin-top: var(--astrbot-space-0-5);
}

.sidebar-section-header {
  min-height: 24px;
  padding: 0 var(--astrbot-space-2-5);
  color: var(--chat-section-label);
  font-size: var(--astrbot-font-size-sm);
  font-weight: var(--astrbot-weight-medium);
}

.project-section-toggle {
  min-height: 36px;
  color: inherit;
  font: inherit;
}

.project-section-toggle:hover {
  color: var(--astrbot-color-on-surface);
}

.project-section-toggle .expanded-chevron {
  opacity: 0;
}

.project-section-toggle:hover .expanded-chevron,
.project-section-toggle:focus-visible .expanded-chevron {
  opacity: 1;
}

.section-action-btn,
.project-action-btn {
  color: var(--astrbot-color-muted);
}

.section-action-btn :deep(svg),
.project-action-btn :deep(svg),
.project-chevron {
  flex: 0 0 auto;
  stroke-width: 2;
}

.section-action-btn {
  width: 36px;
  height: 36px;
  min-width: 36px;
}

.section-action-btn:hover,
.project-action-btn:hover {
  color: var(--astrbot-color-on-surface);
}

.project-list-wrap,
.project-session-list {
  display: flex;
  gap: var(--astrbot-space-0-5);
}

.project-row,
.project-session-row {
  width: 100%;
  min-height: 30px;
  border: 0;
  border-radius: var(--astrbot-radius-navigation);
  background: transparent;
  color: inherit;
  display: flex;
  gap: var(--astrbot-space-2);
  padding: 4px 56px 4px 10px;
  position: relative;
  box-sizing: border-box;
}

.project-row:hover,
.project-session-row:hover {
  background: var(--chat-session-active-bg);
}

/* Active session stays clearly highlighted (subtle in light mode otherwise). */
.project-row.active,
.project-session-row.active {
  background: rgba(var(--v-theme-primary), 0.22);
}

.project-emoji {
  width: 18px;
  flex: 0 0 18px;
  font-size: 15px;
}

.project-title-wrap {
  min-width: 0;
  flex: 1;
  gap: 3px;
}

.project-title,
.project-session-title {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: var(--astrbot-font-size-body);
  font-weight: var(--astrbot-weight-medium);
}

.project-session-title {
  flex: 1;
}

.project-chevron {
  color: var(--astrbot-color-muted);
}

.project-actions,
.project-session-actions {
  display: flex;
  gap: var(--astrbot-space-0-5);
  opacity: 0;
  pointer-events: none;
  position: absolute;
  right: 0;
  top: 50%;
  transform: translateY(-50%);
  visibility: hidden;
}

.project-row:hover .project-actions,
.project-row:focus-within .project-actions,
.project-session-row:hover .project-session-actions,
.project-session-row:focus-within .project-session-actions {
  opacity: 1;
  pointer-events: auto;
  visibility: visible;
}

.project-session-list {
  padding: 2px 0 4px 26px;
}

.project-session-fade-enter-active {
  transition: opacity 0.1s ease-out;
}

.project-session-fade-leave-active {
  transition: opacity 0.08s ease-in;
}

.project-session-fade-enter-from,
.project-session-fade-leave-to {
  opacity: 0;
}

.project-session-progress {
  position: absolute;
  right: 4px;
  top: 50%;
  transform: translateY(-50%);
  flex-shrink: 0;
  transition:
    opacity 0.14s ease,
    visibility 0.14s ease;
}

.project-session-row:hover .project-session-progress,
.project-session-row:focus-within .project-session-progress {
  opacity: 0;
  visibility: hidden;
}

.project-list-empty,
.project-session-empty {
  padding: 5px 10px;
  color: var(--astrbot-color-muted);
  font-size: var(--astrbot-font-size-md);
}
</style>
