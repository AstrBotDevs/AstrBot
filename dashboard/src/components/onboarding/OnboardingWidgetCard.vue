<template>
  <div
    class="widget-card"
    :class="variant === 'welcome' ? 'widget-card--welcome' : `widget-card--${status}`"
  >
    <template v-if="variant === 'welcome'">
      <slot />
    </template>

    <Transition v-else name="widget-fold" mode="out-in">
      <div v-if="status === 'active'" key="active" class="widget-card__pane">
        <div class="widget-card__header d-flex align-center ga-2">
          <v-icon :icon="icon" size="18" color="primary" />
          <h2>{{ title }}</h2>
        </div>

        <div
          class="widget-card__body"
          :class="bodyVariant !== 'default' ? `widget-card__body--${bodyVariant}` : undefined"
        >
          <slot />
        </div>

        <div
          v-if="$slots.footer"
          class="widget-card__footer"
          :class="footerLayout !== 'end' ? `widget-card__footer--${footerLayout}` : undefined"
        >
          <slot name="footer" />
        </div>
      </div>

      <div v-else key="receipt" class="widget-card__pane">
        <div class="widget-receipt d-flex align-center justify-space-between ga-3">
          <div class="widget-receipt__info d-flex align-center ga-2">
            <v-icon
              class="widget-receipt__icon"
              :icon="status === 'done' ? 'mdi-check-circle' : 'mdi-arrow-right-circle-outline'"
              size="18"
              :color="status === 'done' ? 'success' : undefined"
            />
            <span>{{ summary }}</span>
          </div>
          <v-btn
            v-if="actionLabel"
            size="small"
            variant="text"
            :disabled="actionDisabled"
            @click="emit('action')"
          >
            {{ actionLabel }}
          </v-btn>
        </div>
        <slot name="after-receipt" />
      </div>
    </Transition>
  </div>
</template>

<script setup lang="ts">
withDefaults(
  defineProps<{
    variant?: 'standard' | 'welcome';
    status?: 'active' | 'done' | 'skipped';
    icon?: string;
    title?: string;
    summary?: string;
    actionLabel?: string;
    actionDisabled?: boolean;
    bodyVariant?: 'default' | 'notice' | 'trial';
    footerLayout?: 'end' | 'split' | 'platform';
  }>(),
  {
    variant: 'standard',
    status: 'active',
    icon: '',
    title: '',
    summary: '',
    actionLabel: '',
    actionDisabled: false,
    bodyVariant: 'default',
    footerLayout: 'end',
  },
);

const emit = defineEmits<{ action: [] }>();
</script>

<style lang="scss" scoped>
.widget-card {
  width: 100%;
  max-width: 100%;
  min-width: 0;
  margin-top: var(--astrbot-space-1);
  border-radius: var(--astrbot-radius-card);
  background: var(--astrbot-color-surface);
  overflow: hidden;
  transform-origin: center top;
  animation: widget-spring-up 380ms cubic-bezier(0.22, 1, 0.36, 1) both;
  transition: background-color 0.2s ease;
}

.v-theme--PurpleTheme .widget-card {
  border: 1px solid rgba(var(--v-theme-borderLight), 0.42);
}

.widget-card__pane {
  width: 100%;
  min-width: 0;
}

.widget-card--done,
.widget-card--skipped {
  background: rgba(var(--v-theme-on-surface), 0.025);
}

.widget-card--welcome {
  background: linear-gradient(
    180deg,
    rgba(var(--v-theme-primary), 0.04) 0%,
    var(--astrbot-color-surface) 56%
  );
}

.widget-card__header {
  padding: var(--astrbot-space-3-5) var(--astrbot-space-5);
  border-bottom: 1px solid rgba(var(--v-theme-borderLight), 0.32);
}

.widget-card__header h2 {
  margin: 0;
  font-size: 15px;
  font-weight: var(--astrbot-weight-semibold);
  line-height: 1.4;
}

.widget-card__body {
  padding: var(--astrbot-space-4-5) var(--astrbot-space-5);
  min-width: 0;
}

.widget-card__body :deep(.property-hint) {
  overflow-wrap: anywhere;
}

.widget-card__body :deep(.v-field) {
  border-radius: var(--astrbot-radius-control);
  background: rgba(var(--v-theme-on-surface), 0.025);
  --v-field-border-opacity: 0.2;
}

.widget-card__body--notice {
  max-height: 360px;
  overflow-y: auto;
  overscroll-behavior: contain;
  padding-block: var(--astrbot-space-3-5);
}

.widget-card__body--notice :deep(.astrbot-markdown),
.widget-card :deep(.widget-card__body--reopened .astrbot-markdown) {
  padding: 0;
}

.widget-card__body--notice
  :deep(.astrbot-markdown > .node-slot:first-child > .node-content > *),
.widget-card
  :deep(
    .widget-card__body--reopened
      .astrbot-markdown
      > .node-slot:first-child
      > .node-content
      > *
  ) {
  margin-top: 0;
}

.widget-card__body--notice
  :deep(.astrbot-markdown > .node-slot:last-child > .node-content > *),
.widget-card
  :deep(
    .widget-card__body--reopened
      .astrbot-markdown
      > .node-slot:last-child
      > .node-content
      > *
  ) {
  margin-bottom: 0;
}

.widget-card__body--notice :deep(.astrbot-markdown h1),
.widget-card__body--notice :deep(.astrbot-markdown h2),
.widget-card :deep(.widget-card__body--reopened .astrbot-markdown h1),
.widget-card :deep(.widget-card__body--reopened .astrbot-markdown h2) {
  font-size: 1.25rem;
  margin-top: var(--astrbot-space-3-5);
  margin-bottom: var(--astrbot-space-2-5);
  padding-bottom: 0;
  border-bottom: 0;
}

.widget-card__body--notice :deep(.astrbot-markdown p),
.widget-card :deep(.widget-card__body--reopened .astrbot-markdown p) {
  margin-bottom: var(--astrbot-space-2-5);
}

.widget-card__body--trial {
  display: flex;
  flex-direction: column;
  gap: var(--astrbot-space-3);
}

.widget-card__footer {
  display: flex;
  align-items: center;
  justify-content: flex-end;
  gap: var(--astrbot-space-2);
  flex-wrap: wrap;
  padding: var(--astrbot-space-3) var(--astrbot-space-5) var(--astrbot-space-3-5);
  border-top: 1px solid rgba(var(--v-theme-borderLight), 0.32);
}

.widget-card__footer--split,
.widget-card__footer--platform {
  justify-content: space-between;
}

.widget-card__footer :deep(.v-btn),
.widget-receipt :deep(.v-btn),
.widget-card--welcome :deep(.widget-welcome-actions .v-btn) {
  text-transform: none;
  letter-spacing: 0;
  border-radius: var(--astrbot-radius-pill);
}

.widget-card__footer :deep(.widget-card__actions) {
  display: flex;
  align-items: center;
  gap: var(--astrbot-space-2);
  margin-inline-start: auto;
}

.widget-card__footer :deep(.widget-card__hint) {
  font-size: var(--astrbot-font-size-sm);
  color: var(--astrbot-color-muted);
}

.widget-receipt {
  padding: var(--astrbot-space-2-5) var(--astrbot-space-4);
}

.widget-receipt__info {
  min-width: 0;
  font-size: var(--astrbot-font-size-body);
  color: rgba(var(--v-theme-on-surface), 0.82);
  overflow-wrap: anywhere;
}

.widget-receipt__icon {
  animation: check-pop 340ms cubic-bezier(0.22, 1, 0.36, 1) both;
}

.widget-fold-leave-active {
  transition:
    opacity 180ms ease,
    transform 200ms cubic-bezier(0.4, 0, 1, 1);
  transform-origin: top center;
}

.widget-fold-leave-to {
  opacity: 0;
  transform: translateY(-8px) scaleY(0.92);
}

.widget-fold-enter-active {
  transition:
    opacity 240ms ease,
    transform 300ms cubic-bezier(0.22, 1, 0.36, 1);
  transform-origin: top center;
}

.widget-fold-enter-from {
  opacity: 0;
  transform: translateY(10px) scale(0.97);
}

@keyframes widget-spring-up {
  0% {
    opacity: 0;
    transform: translateY(20px) scale(0.98);
  }
  100% {
    opacity: 1;
    transform: translateY(0) scale(1);
  }
}

@keyframes check-pop {
  0% {
    opacity: 0;
    transform: scale(0.5);
  }
  70% {
    opacity: 1;
    transform: scale(1.16);
  }
  100% {
    opacity: 1;
    transform: scale(1);
  }
}

@media (prefers-reduced-motion: reduce) {
  .widget-card,
  .widget-receipt__icon {
    animation: none !important;
  }

  .widget-fold-enter-active,
  .widget-fold-leave-active {
    transition: none !important;
  }
}

@media (max-width: 760px) {
  .widget-card__header,
  .widget-card__body,
  .widget-card__footer {
    padding-inline: var(--astrbot-space-3-5);
  }

  .widget-card__body--notice {
    max-height: min(360px, 46dvh);
  }

  .widget-card__body--notice :deep(.astrbot-markdown) {
    font-size: var(--astrbot-font-size-body);
  }

  .widget-card__body--notice :deep(.astrbot-markdown h1),
  .widget-card__body--notice :deep(.astrbot-markdown h2) {
    font-size: 1.125rem;
  }
}

@media (max-width: 600px) {
  .widget-card__footer--split {
    flex-direction: column-reverse;
    align-items: stretch;
    gap: var(--astrbot-space-2);
  }

  .widget-card__footer--split :deep(.widget-card__actions) {
    display: grid;
    grid-template-columns: repeat(2, minmax(0, 1fr));
    width: 100%;
    margin-inline-start: 0;
  }

  .widget-card__footer--platform {
    flex-direction: column;
    align-items: stretch;
    gap: var(--astrbot-space-2-5);
  }

  .widget-card__footer--platform :deep(.widget-card__actions) {
    width: 100%;
    justify-content: flex-end;
    flex-wrap: wrap;
    margin-inline-start: 0;
  }
}
</style>
