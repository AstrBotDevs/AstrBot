<script setup lang="ts">
import { computed, ref } from "vue";
import defaultPluginIcon from "/favicon.svg";

const props = defineProps<{
  plugin: {
    name?: string;
    logo?: string;
    author?: string | string[] | { name?: string };
    author_name?: string;
  };
  name: string;
  description: string;
  authorLink?: string;
}>();

const failedLogo = ref("");
const logo = computed(() => {
  const src = props.plugin.logo;
  return typeof src === "string" && src.trim() && src !== failedLogo.value
    ? src
    : defaultPluginIcon;
});

const author = computed(() => {
  const value = props.plugin.author || props.plugin.author_name;
  if (Array.isArray(value)) return value.join(", ");
  return typeof value === "string" ? value.trim() : value?.name;
});
</script>

<template>
  <v-card class="plugin-card" variant="flat" :ripple="false">
    <div class="plugin-layout">
      <img class="logo" :src="logo" alt="" @error="failedLogo = logo" />
      <div class="summary">
        <div class="heading">
          <div class="identity">
            <span
              class="name"
              :title="
                plugin.name && name !== plugin.name
                  ? `${name} (${plugin.name})`
                  : name
              "
              >{{ name }}</span
            >
            <span v-if="author" class="author" :title="author">
              by
              <a
                v-if="authorLink"
                :href="authorLink"
                target="_blank"
                rel="noopener noreferrer"
                @click.stop
                >{{ author }}</a
              >
              <template v-else>{{ author }}</template>
            </span>
          </div>
          <slot name="badge" />
          <div v-if="$slots.controls" class="controls" @click.stop>
            <slot name="controls" />
          </div>
        </div>
        <p class="description">
          {{ description }}
        </p>
        <slot name="message" />
      </div>
      <div v-if="$slots.platforms" class="platforms">
        <slot name="platforms" />
      </div>
      <div class="footer">
        <div class="metadata">
          <slot name="metadata" />
        </div>
        <div class="actions" @click.stop>
          <slot name="actions" />
        </div>
      </div>
    </div>
  </v-card>
</template>

<style lang="scss" scoped>
.plugin-card {
  container-type: inline-size;
  height: 100%;
  border-radius: var(--astrbot-radius-card);
  --plugin-bg: #f5f6f8;
  background-color: var(--plugin-bg);
  color: var(--astrbot-color-text);
  transition: background-color 0.16s ease;
}

.v-theme--PurpleThemeDark .plugin-card {
  --plugin-bg: rgb(var(--v-theme-mcpCardBg));
}

.plugin-card:is(:hover, :focus-visible) {
  background-color: color-mix(in srgb, var(--plugin-bg), black 4%);
}

.plugin-card :deep(.v-card__overlay) {
  display: none;
}

.plugin-layout {
  display: grid;
  grid-template-columns: 60px minmax(0, 1fr);
  grid-template-rows: 1fr auto;
  gap: var(--astrbot-space-3-5);
  padding: var(--astrbot-space-4);
  height: 100%;
}

.logo {
  grid-area: 1 / 1;
  align-self: start;
  width: 100%;
  aspect-ratio: 1;
  object-fit: cover;
  border-radius: var(--astrbot-radius-menu);
}

.summary {
  grid-area: 1 / 2;
}

.heading,
.identity,
.controls,
.footer,
.metadata,
.actions,
.platforms {
  display: flex;
  align-items: center;
  gap: var(--astrbot-space-2);
}

.heading,
.footer {
  justify-content: space-between;
}

.identity {
  min-width: 0;
  flex: 1;
}

.name,
.author {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.name {
  font-weight: var(--astrbot-weight-bold);
  font-size: 1.0625rem;
  line-height: 24px;
  flex-shrink: 0;
  max-width: 100%;
}

.name:has(+ .author) {
  max-width: 70%;
}

.author,
.metadata {
  font-size: 0.875rem;
  font-weight: var(--astrbot-weight-medium);
  line-height: 20px;
  color: rgba(var(--v-theme-on-surface), 0.64);
}

.author a {
  color: inherit;
  text-decoration: none;
}

.author a:hover {
  text-decoration: underline;
}

.description {
  display: -webkit-box;
  -webkit-box-orient: vertical;
  -webkit-line-clamp: 2;
  line-clamp: 2;
  overflow: hidden;
  overflow-wrap: anywhere;
  margin-top: var(--astrbot-space-1-5);
  min-height: 42px;
  font-size: 0.875rem;
  line-height: 21px;
  color: rgba(var(--v-theme-on-surface), 0.74);
}

.description:not(:last-child) {
  min-height: 0;
  line-clamp: 1;
  -webkit-line-clamp: 1;
}

.platforms {
  grid-column: 1;
  grid-row: 2;
  justify-content: center;
}

.footer {
  grid-column: 2;
  grid-row: 2;
  flex-wrap: wrap;
}

.metadata {
  flex-wrap: wrap;
  min-width: 0;
  gap: var(--astrbot-space-1-5) var(--astrbot-space-3);
}

.actions {
  gap: var(--astrbot-space-1);
  margin-inline-start: auto;
}

.actions :deep(.v-btn--icon),
.controls :deep(.v-btn--icon) {
  width: 32px;
  height: 32px;
  color: rgba(var(--v-theme-on-surface), 0.7);
  font-size: 0.8125rem;
  border-radius: var(--astrbot-radius-control);
}

.actions :deep(.primary-action) {
  height: 32px;
  font-size: 0.8125rem;
  color: var(--astrbot-color-primary);
  background: rgba(var(--v-theme-primary), 0.13);
  border-radius: var(--astrbot-radius-control);
}

@media (prefers-reduced-motion: reduce) {
  .plugin-card {
    transition: none;
  }
}

.installed .plugin-layout {
  row-gap: var(--astrbot-space-2);
}

.installed .footer,
.installed .metadata {
  flex-wrap: nowrap;
}

.installed .actions {
  flex-shrink: 0;
}

.controls {
  margin-block: -4px;
}

@container (max-width: 420px) {
  .plugin-card.installed .footer {
    grid-column: 1 / -1;
  }
}

@container (max-width: 340px) {
  .plugin-layout {
    grid-template-columns: 48px minmax(0, 1fr);
    padding: var(--astrbot-space-3);
    gap: var(--astrbot-space-2-5);
  }

  .footer {
    grid-column: 1 / -1;
  }

  .platforms {
    grid-row: 1;
    align-self: end;
  }

  .plugin-layout:has(.platforms) .summary {
    min-height: 78px;
  }

  .heading {
    flex-wrap: wrap;
    row-gap: var(--astrbot-space-1-5);
  }

  .identity {
    flex-basis: 88px;
    flex-wrap: wrap;
    gap: 0 var(--astrbot-space-1-5);
  }

  .name:has(+ .author) {
    max-width: 100%;
  }

  .actions {
    flex-wrap: wrap;
    justify-content: flex-end;
  }

  .controls {
    margin-inline-start: auto;
    gap: var(--astrbot-space-0-5);
  }
}
</style>
