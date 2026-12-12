<template>
  <div
    class="session-item"
    :class="{ active, running }"
    role="button"
    tabindex="0"
    @click="emit('select')"
    @keydown.enter.self="emit('select')"
    @keydown.space.self.prevent="emit('select')"
    @contextmenu.prevent="emit('menu', $event)"
  >
    <span class="session-text">
      <span class="session-title">{{ title }}</span>
      <span v-if="note" class="session-note">{{ note }}</span>
    </span>
    <div class="session-actions" @click.stop>
      <v-btn
        icon
        size="x-small"
        variant="text"
        class="session-action-btn"
        :title="tm(pinned ? 'actions.unpin' : 'actions.pin')"
        @click="emit('togglePin')"
      >
        <PinOff v-if="pinned" :size="15" />
        <Pin v-else :size="15" />
      </v-btn>
      <v-btn
        icon
        size="x-small"
        variant="text"
        class="session-action-btn"
        :title="tm('actions.deleteChat')"
        @click="emit('delete')"
      >
        <Trash2 :size="15" />
      </v-btn>
    </div>
    <v-progress-circular
      v-if="running"
      class="session-progress"
      indeterminate
      size="16"
      width="2"
    />
  </div>
</template>

<script setup lang="ts">
import { Pin, PinOff, Trash2 } from "@lucide/vue";
import { useModuleI18n } from "@/i18n/composables";

// One conversation in the chat sidebar's pinned group or conversation list.
// The right-click menu holds the same actions plus renaming.
withDefaults(
  defineProps<{
    title: string;
    active?: boolean;
    running?: boolean;
    // Muted text after the title: the project of a pinned conversation.
    note?: string;
    pinned?: boolean;
  }>(),
  { active: false, running: false, note: "", pinned: false },
);

const emit = defineEmits<{
  select: [];
  togglePin: [];
  delete: [];
  menu: [event: MouseEvent];
}>();

const { tm } = useModuleI18n("features/chat");
</script>

<style scoped>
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

/* On hover the actions cover the row end and the text fades out under them,
   instead of the row shrinking the title. A mask rather than an overlay, because
   the sidebar can be translucent (macOS desktop). */
.session-text {
  min-width: 0;
  flex: 1;
  display: flex;
  align-items: center;
  gap: 7px;
  -webkit-mask: linear-gradient(to left, transparent 46px, #000 70px) left / calc(100% + 70px) 100% no-repeat;
  mask: linear-gradient(to left, transparent 46px, #000 70px) left / calc(100% + 70px) 100% no-repeat;
  transition:
    -webkit-mask-position 0.14s ease,
    mask-position 0.14s ease;
}

/* Room for the spinner, inside the masked box so every row fades at the same place. */
.session-item.running .session-text {
  padding-right: 17px;
}

.session-item:hover .session-text,
.session-item:focus-within .session-text {
  -webkit-mask-position: right;
  mask-position: right;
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

.session-note {
  flex: 0 1 auto;
  max-width: 45%;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--chat-muted);
  font-size: 12px;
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
  transition:
    opacity 0.14s ease,
    visibility 0.14s ease;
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

@media (prefers-reduced-motion: reduce) {
  .session-text,
  .session-actions,
  .session-progress {
    transition: none;
  }
}
</style>
