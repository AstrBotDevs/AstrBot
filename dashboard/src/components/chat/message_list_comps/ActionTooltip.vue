<template>
  <!-- Hover hint for a message action: a short name and what it does. -->
  <v-tooltip
    v-model="open"
    activator="parent"
    location="top"
    :open-on-hover="false"
    :max-width="240"
    transition="action-tooltip-rise"
    content-class="action-tooltip"
  >
    <div class="action-tooltip-title">{{ title }}</div>
    <div v-if="description" class="action-tooltip-description">
      {{ description }}
    </div>
  </v-tooltip>
</template>

<script lang="ts">
// When any action hint last closed. Moving on to the next action within
// 500 ms shows its hint at once instead of waiting again.
let lastHintClosedAt = 0;
</script>

<script setup lang="ts">
import { getCurrentInstance, onBeforeUnmount, onMounted, ref, watch } from "vue";

defineProps<{ title: string; description?: string }>();

// Hover and keyboard focus open the hint here instead of in Vuetify: the
// hover delay depends on whether a hint was just shown, and edit and
// regenerate wrap their (possibly disabled) button in a span so a disabled
// button still explains itself, so keyboard focus counts anywhere inside the
// activator.
const open = ref(false);
const instance = getCurrentInstance();
let activator: HTMLElement | null = null;
let openTimer: ReturnType<typeof setTimeout> | undefined;
const onMouseEnter = () => {
  if (Date.now() - lastHintClosedAt < 500) open.value = true;
  else openTimer = setTimeout(() => (open.value = true), 300);
};
const onClose = () => {
  clearTimeout(openTimer);
  open.value = false;
};
const onFocusIn = (event: FocusEvent) => {
  if ((event.target as HTMLElement).matches(":focus-visible")) open.value = true;
};
watch(open, (isOpen, wasOpen) => {
  if (wasOpen && !isOpen) lastHintClosedAt = Date.now();
});
onMounted(() => {
  // The same element as Vuetify's "parent" activator: inside a button that is
  // the button, not its content span.
  activator = (instance?.proxy?.$el as Node | null)?.parentElement ?? null;
  while (activator?.hasAttribute("data-no-activator")) {
    activator = activator.parentElement;
  }
  activator?.addEventListener("mouseenter", onMouseEnter);
  activator?.addEventListener("mouseleave", onClose);
  activator?.addEventListener("focusin", onFocusIn);
  activator?.addEventListener("focusout", onClose);
});
onBeforeUnmount(() => {
  clearTimeout(openTimer);
  activator?.removeEventListener("mouseenter", onMouseEnter);
  activator?.removeEventListener("mouseleave", onClose);
  activator?.removeEventListener("focusin", onFocusIn);
  activator?.removeEventListener("focusout", onClose);
});
</script>

<!-- Not scoped: the tooltip renders in an overlay outside this component.
     It is drawn like the menu cards (the stats card that opens from the same
     row is one): theme surface colors, the menu radius and shadow, no border,
     instead of Vuetify's translucent grey. The width cap is the max-width prop:
     Vuetify writes max-width inline, over any CSS. -->
<style>
.v-tooltip > .v-overlay__content.action-tooltip {
  padding: 6px 10px;
  border-radius: var(--astrbot-radius-menu);
  background: rgb(var(--v-theme-surface));
  box-shadow: var(--astrbot-menu-shadow);
  color: rgb(var(--v-theme-on-surface));
  line-height: 1.4;
  opacity: 1;
}

.action-tooltip-title {
  font-size: 0.78rem;
  font-weight: 600;
}

.action-tooltip-description {
  margin-top: 1px;
  font-size: 0.72rem;
  color: rgba(var(--v-theme-on-surface), 0.62);
}

/* Rises 3px as it fades in, and fades out faster. As specific as the rule
   above, which sets the opacity, and after it. */
.v-tooltip > .v-overlay__content.action-tooltip-rise-enter-active {
  transition:
    opacity 160ms ease,
    transform 160ms cubic-bezier(0.22, 1, 0.36, 1);
}

.v-tooltip > .v-overlay__content.action-tooltip-rise-leave-active {
  transition: opacity 100ms ease;
}

.v-tooltip > .v-overlay__content.action-tooltip-rise-enter-from {
  opacity: 0;
  transform: translateY(3px);
}

.v-tooltip > .v-overlay__content.action-tooltip-rise-leave-to {
  opacity: 0;
}

@media (prefers-reduced-motion: reduce) {
  .v-tooltip > .v-overlay__content.action-tooltip-rise-enter-from {
    transform: none;
  }
}
</style>
