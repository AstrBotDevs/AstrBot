<template>
  <v-card
    class="outlined-action-list-item rounded-lg"
    :class="{ 'outlined-action-list-item--clickable': clickable }"
    variant="outlined"
    :ripple="false"
    @click="handleClick"
  >
    <div class="outlined-action-list-item__main d-flex justify-space-between">
      <div class="outlined-action-list-item__content">
        <div class="outlined-action-list-item__header align-center d-flex flex-wrap ga-2">
          <slot name="title-prepend"></slot>
          <div class="outlined-action-list-item__title text-truncate">
            {{ title }}
          </div>
          <slot name="title-extra"></slot>
        </div>

        <slot></slot>
      </div>

      <div
        v-if="$slots.actions || $slots.control"
        class="outlined-action-list-item__actions align-center d-flex"
      >
        <div
          v-if="$slots.actions"
          class="outlined-action-list-item__hover-actions align-center d-flex ga-1"
        >
          <slot name="actions"></slot>
        </div>

        <slot name="control"></slot>
      </div>
    </div>
  </v-card>
</template>

<script setup>
const props = defineProps({
  title: {
    type: String,
    required: true,
  },
  clickable: {
    type: Boolean,
    default: false,
  },
});

const emit = defineEmits(["click"]);

const handleClick = (event) => {
  if (!props.clickable) return;
  emit("click", event);
};
</script>

<style lang="scss" scoped>
.outlined-action-list-item {
  background: var(--astrbot-color-surface);
  transition: background-color 0.16s ease;
}

.outlined-action-list-item:hover,
.outlined-action-list-item:focus-within {
  background: rgba(var(--v-theme-on-surface), 0.04);
}

.outlined-action-list-item--clickable {
  cursor: pointer;
}

.outlined-action-list-item :deep(.v-card__overlay),
.outlined-action-list-item :deep(.v-ripple__container) {
  display: none;
}

.outlined-action-list-item__main {
  align-items: center;
  gap: var(--astrbot-space-4);
  min-height: 104px;
  padding: var(--astrbot-space-4);
}

.outlined-action-list-item__content {
  min-width: 0;
}

.outlined-action-list-item__header {
  margin-bottom: var(--astrbot-space-1-5);
}

.outlined-action-list-item__title {
  font-size: 1rem;
  font-weight: var(--astrbot-weight-bold);
  line-height: 1.35;
}

.outlined-action-list-item__actions {
  flex-shrink: 0;
  gap: var(--astrbot-space-2);
  margin-left: auto;
}

.outlined-action-list-item__hover-actions {
  pointer-events: none;
  transition: opacity 0.16s ease;
}

.outlined-action-list-item:hover .outlined-action-list-item__hover-actions,
.outlined-action-list-item:focus-within .outlined-action-list-item__hover-actions {
  opacity: 1;
  pointer-events: auto;
}

@media (max-width: 860px) {
  .outlined-action-list-item__main {
    align-items: stretch;
    flex-direction: column;
  }

  .outlined-action-list-item__actions {
    flex-wrap: wrap;
    justify-content: flex-end;
    margin-left: 0;
  }

  .outlined-action-list-item__hover-actions {
    opacity: 1;
    pointer-events: auto;
  }
}
</style>
