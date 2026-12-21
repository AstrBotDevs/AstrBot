<template>
  <v-card
    class="persona-card"
    :class="{ dragging: isDragging }"
    variant="flat"
    @click="$emit('view')"
    draggable="true"
    @dragstart="handleDragStart"
    @dragend="handleDragEnd"
  >
    <div class="persona-card-content d-flex align-start ga-3">
      <div class="persona-main">
        <div class="persona-name text-truncate">
          {{ personaDisplayName(persona) }}
        </div>
        <div class="system-prompt-preview">
          {{ truncateText(persona.system_prompt, 160) }}
        </div>
      </div>

      <v-menu offset-y>
        <template v-slot:activator="{ props }">
          <v-btn
            icon="mdi-dots-vertical"
            variant="text"
            size="small"
            v-bind="props"
            @click.stop
          />
        </template>
        <v-list density="compact">
          <v-list-item @click.stop="$emit('edit')">
            <template v-slot:prepend>
              <v-icon size="small">mdi-pencil</v-icon>
            </template>
            <v-list-item-title>{{ tm("buttons.edit") }}</v-list-item-title>
          </v-list-item>
          <v-list-item @click.stop="$emit('move')">
            <template v-slot:prepend>
              <v-icon size="small">mdi-folder-move</v-icon>
            </template>
            <v-list-item-title>{{
              tm("persona.contextMenu.moveTo")
            }}</v-list-item-title>
          </v-list-item>
          <v-list-item @click.stop="exportPersona">
            <template v-slot:prepend>
              <v-icon size="small">mdi-download</v-icon>
            </template>
            <v-list-item-title>{{ tm("buttons.export") }}</v-list-item-title>
          </v-list-item>
          <v-divider class="my-1" />
          <v-list-item
            v-if="persona.persona_id !== 'default'"
            @click.stop="$emit('delete')"
            class="text-error"
          >
            <template v-slot:prepend>
              <v-icon size="small" color="error">mdi-delete</v-icon>
            </template>
            <v-list-item-title>{{ tm("buttons.delete") }}</v-list-item-title>
          </v-list-item>
        </v-list>
      </v-menu>
    </div>

    <div class="persona-meta d-flex align-start flex-column">
      <div class="d-flex flex-wrap ga-1">
        <v-chip
          v-if="persona.begin_dialogs && persona.begin_dialogs.length > 0"
          size="small"
          variant="tonal"
          prepend-icon="mdi-chat-outline"
          class="persona-chip"
        >
          {{
            tm("labels.presetDialogs", {
              count: persona.begin_dialogs.length / 2,
            })
          }}
        </v-chip>
        <v-chip
          v-if="persona.tools === null"
          size="small"
          variant="tonal"
          prepend-icon="mdi-tools"
          class="persona-chip"
        >
          {{ tm("form.allToolsAvailable") }}
        </v-chip>
        <v-chip
          v-else-if="persona.tools && persona.tools.length > 0"
          size="small"
          variant="tonal"
          prepend-icon="mdi-tools"
          class="persona-chip"
        >
          {{ persona.tools.length }} {{ tm("persona.toolsCount") }}
        </v-chip>
        <v-chip
          v-if="persona.skills === null"
          size="small"
          variant="tonal"
          prepend-icon="mdi-lightning-bolt"
          class="persona-chip"
        >
          {{ tm("form.allSkillsAvailable") }}
        </v-chip>
        <v-chip
          v-else-if="persona.skills && persona.skills.length > 0"
          size="small"
          variant="tonal"
          prepend-icon="mdi-lightning-bolt"
          class="persona-chip"
        >
          {{ persona.skills.length }} {{ tm("persona.skillsCount") }}
        </v-chip>
      </div>

      <div class="persona-created-at text-caption text-medium-emphasis">
        {{ tm("labels.createdAt") }}: {{ formatDate(persona.created_at) }}
      </div>
    </div>
  </v-card>

  <!-- Custom Drag Preview -->
  <div ref="dragPreview" class="drag-preview d-flex align-center">
    <v-icon size="small" class="mr-2">mdi-account</v-icon>
    <span class="text-subtitle-2">{{ personaDisplayName(persona) }}</span>
  </div>
</template>

<script lang="ts">
import { defineComponent, type PropType } from "vue";
import { useModuleI18n } from "@/i18n/composables";
import {
  askForConfirmation as askForConfirmationDialog,
  useConfirmDialog,
} from "@/utils/confirmDialog";

interface Persona {
  persona_id: string;
  system_prompt: string;
  custom_error_message?: string | null;
  begin_dialogs?: string[] | null;
  tools?: string[] | null;
  skills?: string[] | null;
  created_at?: string;
  updated_at?: string;
  folder_id?: string | null;
  [key: string]: any;
}

export default defineComponent({
  name: "PersonaCard",
  props: {
    persona: {
      type: Object as PropType<Persona>,
      required: true,
    },
  },
  emits: ["view", "edit", "move", "delete", "export"],
  setup() {
    const { tm } = useModuleI18n("features/persona");
    const { tm: sharedTm } = useModuleI18n("core.shared");
    const confirmDialog = useConfirmDialog();
    return { tm, sharedTm, confirmDialog };
  },
  data() {
    return {
      isDragging: false,
    };
  },
  methods: {
    personaDisplayName(persona: Persona): string {
      return persona.persona_id === "default"
        ? this.sharedTm("personaSelector.defaultPersona")
        : persona.persona_id;
    },
    handleDragStart(event: DragEvent) {
      this.isDragging = true;
      if (event.dataTransfer) {
        event.dataTransfer.effectAllowed = "move";
        event.dataTransfer.setData(
          "application/json",
          JSON.stringify({
            type: "persona",
            persona_id: this.persona.persona_id,
            persona: this.persona,
          }),
        );

        // Set custom drag image
        const dragPreview = this.$refs.dragPreview as HTMLElement;
        if (dragPreview) {
          event.dataTransfer.setDragImage(dragPreview, 15, 15);
        }
      }
    },
    handleDragEnd() {
      this.isDragging = false;
    },
    truncateText(text: string | undefined | null, maxLength: number): string {
      if (!text) return "";
      return text.length > maxLength
        ? text.substring(0, maxLength) + "..."
        : text;
    },
    formatDate(dateString: string | undefined | null): string {
      if (!dateString) return "";
      return new Date(dateString).toLocaleString();
    },
    async exportPersona() {
      // 确认提示：告知用户导出仅包含系统提示词和预设对话
      const confirmed = await askForConfirmationDialog(
        this.tm("messages.exportConfirm"),
        this.confirmDialog,
      );
      if (!confirmed) return;

      try {
        // 仅导出 persona_id, system_prompt, begin_dialogs
        const exportData = {
          persona_id: this.persona.persona_id,
          system_prompt: this.persona.system_prompt,
          begin_dialogs: this.persona.begin_dialogs || [],
        };

        const jsonStr = JSON.stringify(exportData, null, 2);
        const blob = new Blob([jsonStr], { type: "application/json" });
        const url = URL.createObjectURL(blob);
        const link = document.createElement("a");
        link.href = url;
        link.download = `persona_${this.persona.persona_id}.json`;
        document.body.appendChild(link);
        link.click();
        document.body.removeChild(link);
        URL.revokeObjectURL(url);

        // 通过事件通知父组件显示成功消息
        this.$emit("export", this.tm("messages.exportSuccess"));
      } catch (error: any) {
        console.error("导出人格失败:", error);
        // 通过事件通知父组件显示错误消息
        this.$emit(
          "export",
          this.tm("messages.exportError", {
            error: error.message || String(error),
          }),
        );
      }
    },
  },
});
</script>

<style lang="scss" scoped>
.persona-card {
  background: var(--astrbot-color-surface);
  height: 100%;
  cursor: grab;
  border: 1px solid rgba(var(--v-theme-on-surface), 0.11);
  border-radius: var(--astrbot-radius-lg);
  transition:
    background-color 0.12s ease,
    opacity 0.2s ease;
}

.persona-card:hover,
.persona-card:focus-within {
  background: rgba(var(--v-theme-on-surface), 0.018);
}

.persona-card:active {
  cursor: grabbing;
}

.persona-card.dragging {
  opacity: 0.5;
}

.persona-card-content {
  padding: var(--astrbot-space-4) var(--astrbot-space-3) var(--astrbot-space-1-5) var(--astrbot-space-4-5);
}

.persona-main {
  min-width: 0;
  flex: 1;
}

.persona-name {
  margin-bottom: 3px;
  font-size: 0.95rem;
  font-weight: var(--astrbot-weight-semibold);
}

.system-prompt-preview {
  font-size: 0.82rem;
  line-height: 1.45;
  color: var(--astrbot-color-subtle);
  overflow: hidden;
  display: -webkit-box;
  -webkit-line-clamp: 2;
  line-clamp: 2;
  -webkit-box-orient: vertical;
}

.persona-meta {
  gap: 9px;
  padding: var(--astrbot-space-1) var(--astrbot-space-4-5) var(--astrbot-space-4);
}

.persona-chip {
  background: rgba(var(--v-theme-on-surface), 0.045);
  color: rgba(var(--v-theme-on-surface), 0.6);
}

.persona-created-at {
  color: rgba(var(--v-theme-on-surface), 0.46) !important;
}

.drag-preview {
  position: fixed;
  top: -1000px;
  left: -1000px;
  background: var(--astrbot-color-surface);
  padding: var(--astrbot-space-3) var(--astrbot-space-5);
  border-radius: var(--astrbot-radius-md);
  box-shadow: 0 4px 12px rgba(0, 0, 0, 0.15);
  border: 1px solid rgba(var(--v-border-color), var(--v-border-opacity));
  z-index: 9999;
  pointer-events: none;
}
</style>
