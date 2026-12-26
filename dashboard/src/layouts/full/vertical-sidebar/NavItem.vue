<script setup>
import { useI18n } from '@/i18n/composables';
import { refreshSidebarLogos } from '@/composables/usePluginSidebarItems';
import { computed, ref } from 'vue';
import { useRoute } from 'vue-router';
import { AppWindow, CircleHelp, Pin, PinOff, Puzzle, User, X } from '@lucide/vue';
import { useDisplay } from 'vuetify';

const props = defineProps({ item: Object, level: Number, rail: Boolean, pinnable: Boolean, pinnedTos: Array });
const emit = defineEmits(['togglePin']);
const { t } = useI18n();
const route = useRoute();
const { smAndDown: isMobile } = useDisplay();
const pluginInfoMenuOpen = ref(false);
const failedIconUrls = ref(new Set());

const itemStyle = computed(() => {
  const lvl = props.level ?? 0;
  const indent = props.rail ? '0px' : `${lvl * 24}px`;
  return { '--indent-padding': indent };
});

const isItemActive = computed(() => {
  if (!props.item || props.item.type === 'external' || !props.item.to) return false;
  if (typeof props.item.to !== 'string') return false;
  if (props.item.to.includes('#')) {
    const [path, hash] = props.item.to.split('#');
    return route.path === path && route.hash === `#${hash}`;
  }
  const targetPath = props.item.to.replace(/\/$/, '') || '/';
  if (targetPath === '/') {
    return route.path === targetPath;
  }
  return route.path === targetPath || route.path.startsWith(`${targetPath}/`);
});

const itemTitle = computed(() => {
  if (!props.item?.title) return '';
  return props.item.isRawTitle ? props.item.title : t(props.item.title);
});

// Plugin page hover card: display name shown in dark text with the plugin id
// in parentheses; plugins without a display name show only the id.
const pluginDisplayName = computed(() => {
  const info = props.item?.pluginInfo;
  if (!info) return '';
  if (info.displayName) return info.displayName;
  if (!props.item.isRawTitle) return '';
  return props.item.title !== info.id ? props.item.title : '';
});

const isPinned = computed(() => Boolean(props.pinnedTos?.includes(props.item?.to)));

const isVuetifyIcon = computed(() => typeof props.item?.icon === 'string');
const iconUrl = computed(() => [props.item?.iconUrl, props.item?.logoUrl].find(
  (url) => url && !failedIconUrls.value.has(url),
));

const markIconFailed = (event) => {
  const url = event.currentTarget.getAttribute('src');
  failedIconUrls.value.add(url);
  if (url === props.item.logoUrl) refreshSidebarLogos(url);
};

</script>

<template>
  <v-list-group
    v-if="item.children"
    :value="item.value || item.title"
    :class="{ 'rail-group': rail }"
  >
    <template v-slot:activator="{ props: groupProps }">
      <v-list-item v-bind="groupProps" rounded class="dashboard-nav-item" color="secondary"
        :style="{ '--indent-padding': '0px' }" :aria-label="itemTitle">
        <template #prepend>
          <img v-if="iconUrl" :key="iconUrl" :src="iconUrl" alt="" width="18" height="18"
            class="sidebar-image-icon flex-0-0" @error="markIconFailed" />
          <v-icon v-else-if="isVuetifyIcon" :icon="item.icon" size="18" />
          <component :is="item.icon" v-else-if="item.icon" :size="18" class="sidebar-lucide-icon" />
        </template>
        <v-list-item-title class="dashboard-nav-item__title">{{ itemTitle }}</v-list-item-title>
        <v-tooltip :disabled="!rail" activator="parent" location="right" :text="itemTitle"
          :open-delay="0" content-class="sidebar-rail-tooltip" />
      </v-list-item>
    </template>

    <!-- children -->
    <template
      v-for="(child, index) in item.children"
      :key="child.to || child.value || child.title || `child-${index}`"
    >
      <NavItem
        :item="child"
        :level="(level || 0) + 1"
        :rail="rail"
        :pinnable="pinnable"
        :pinned-tos="pinnedTos"
        @toggle-pin="(i) => emit('togglePin', i)"
      />
    </template>
  </v-list-group>

  <v-tooltip
    v-else
    :disabled="!rail && (!item.pluginInfo || isMobile)"
    location="right"
    :open-delay="0"
    :content-class="rail ? 'sidebar-rail-tooltip' : 'plugin-page-hover-card'"
  >
    <template v-slot:activator="{ props: tooltipProps }">
      <v-list-item v-bind="tooltipProps" :to="item.type === 'external' ? '' : item.to" :href="item.type === 'external' ? item.to : ''"
        :active="isItemActive" rounded class="dashboard-nav-item" color="secondary" :disabled="item.disabled"
        :target="item.type === 'external' ? '_blank' : ''" :style="itemStyle" :aria-label="itemTitle">
        <template v-slot:prepend>
          <img v-if="iconUrl" :key="iconUrl" :src="iconUrl" alt="" width="18" height="18"
            class="sidebar-image-icon hide-menu flex-0-0" @error="markIconFailed" />
          <v-icon v-else-if="item.icon && isVuetifyIcon" size="18" class="hide-menu" :icon="item.icon" />
          <component :is="item.icon" v-else-if="item.icon" :size="18" class="sidebar-lucide-icon hide-menu" />
        </template>
        <v-list-item-title class="dashboard-nav-item__title">{{ itemTitle }}</v-list-item-title>
        <v-list-item-subtitle v-if="item.subCaption" class="text-caption mt-n1 hide-menu">
          {{ item.subCaption }}
        </v-list-item-subtitle>
        <template v-slot:append v-if="item.chip || (pinnable && !rail) || (item.pluginInfo && isMobile)">
          <v-menu
            v-if="item.pluginInfo && isMobile"
            v-model="pluginInfoMenuOpen"
            location="bottom"
            :offset="6"
            :close-on-content-click="false"
            content-class="plugin-page-mobile-menu"
          >
            <template #activator="{ props: menuProps }">
              <button
                v-bind="menuProps"
                type="button"
                class="nav-item-plugin-info"
                :aria-label="t('core.navigation.pluginViewType')"
                @click.stop.prevent
              >
                <CircleHelp :size="18" />
              </button>
            </template>
            <div class="plugin-hover-card plugin-hover-card--mobile position-relative text-wrap">
              <button
                type="button"
                class="plugin-hover-card__close rounded-circle cursor-pointer"
                :aria-label="t('core.actions.close')"
                @click="pluginInfoMenuOpen = false"
              >
                <X :size="18" />
              </button>
              <div class="plugin-hover-card__title">{{ itemTitle }}</div>
              <div class="plugin-hover-card__row d-flex align-center">
                <Puzzle :size="13" class="plugin-hover-card__icon flex-0-0" />
                <template v-if="pluginDisplayName">
                  <span class="plugin-hover-card__name">{{ pluginDisplayName }}</span>
                  <span class="plugin-hover-card__id text-mono">({{ item.pluginInfo.id }})</span>
                </template>
                <span v-else class="plugin-hover-card__id text-mono">{{ item.pluginInfo.id }}</span>
              </div>
              <div v-if="item.pluginInfo.author" class="plugin-hover-card__row d-flex align-center">
                <User :size="13" class="plugin-hover-card__icon flex-0-0" />
                <span>{{ item.pluginInfo.author }}</span>
              </div>
              <div class="plugin-hover-card__row d-flex align-center">
                <AppWindow :size="13" class="plugin-hover-card__icon flex-0-0" />
                <span>{{ t('core.navigation.pluginViewType') }}</span>
              </div>
            </div>
          </v-menu>
          <v-chip :color="item.chipColor" class="sidebarchip hide-menu" :size="item.chipIcon ? 'small' : 'default'"
            :variant="item.chipVariant" :prepend-icon="item.chipIcon" v-if="item.chip">
            {{ item.chip }}
          </v-chip>
          <button
            v-if="pinnable && !rail"
            type="button"
            class="nav-item-pin rounded-sm cursor-pointer"
            :class="{ 'nav-item-pin--active': isPinned }"
            :aria-label="isPinned ? t('core.navigation.unpin') : t('core.navigation.pin')"
            @click.prevent.stop="emit('togglePin', item)"
          >
            <PinOff v-if="isPinned" :size="14" />
            <Pin v-else :size="14" />
          </button>
        </template>
      </v-list-item>
    </template>
    <span v-if="rail">{{ itemTitle }}</span>
    <div v-else-if="item.pluginInfo" class="plugin-hover-card">
      <div class="plugin-hover-card__title">{{ itemTitle }}</div>
      <div class="plugin-hover-card__row d-flex align-center">
        <Puzzle :size="13" class="plugin-hover-card__icon flex-0-0" />
        <template v-if="pluginDisplayName">
          <span class="plugin-hover-card__name">{{ pluginDisplayName }}</span>
          <span class="plugin-hover-card__id text-mono">({{ item.pluginInfo.id }})</span>
        </template>
        <span v-else class="plugin-hover-card__id text-mono">{{ item.pluginInfo.id }}</span>
      </div>
      <div v-if="item.pluginInfo.author" class="plugin-hover-card__row d-flex align-center">
        <User :size="13" class="plugin-hover-card__icon flex-0-0" />
        <span>{{ item.pluginInfo.author }}</span>
      </div>
      <div class="plugin-hover-card__row d-flex align-center">
        <AppWindow :size="13" class="plugin-hover-card__icon flex-0-0" />
        <span>{{ t('core.navigation.pluginViewType') }}</span>
      </div>
    </div>
  </v-tooltip>
</template>

<style lang="scss" scoped>
.dashboard-nav-item__title {
  font-size: var(--astrbot-font-size-body);
  font-weight: var(--astrbot-weight-medium);
  line-height: 20px;
  word-break: break-word;
}

.sidebar-lucide-icon {
  flex: 0 0 auto;
  color: currentcolor;
  stroke-width: 2;
}

.sidebar-image-icon {
  object-fit: contain;
  border-radius: 10px;
}

:global(.v-tooltip .v-overlay__content.plugin-page-hover-card) {
  padding: var(--astrbot-space-2-5) var(--astrbot-space-3-5);
  border: 1px solid rgba(var(--v-theme-on-surface), 0.08);
  border-radius: var(--astrbot-radius-lg);
  background: var(--astrbot-color-surface);
  box-shadow: var(--astrbot-popover-shadow);
  color: var(--astrbot-color-on-surface);
  opacity: 1 !important;
  transition: none !important;
}

.plugin-hover-card__title {
  font-size: var(--astrbot-font-size-body);
  font-weight: var(--astrbot-weight-semibold);
  line-height: 20px;
}

.plugin-hover-card--mobile {
  width: min(360px, calc(100vw - 32px));
  padding: 12px 38px 12px 14px;
  border: 1px solid rgba(var(--v-theme-on-surface), 0.08);
  border-radius: var(--astrbot-radius-lg);
  background: var(--astrbot-color-surface);
  box-shadow: var(--astrbot-popover-shadow);
  color: var(--astrbot-color-on-surface);
}

:global(.v-overlay__content.plugin-page-mobile-menu) {
  max-width: calc(100vw - 32px);
}

.plugin-hover-card__close {
  position: absolute;
  top: 7px;
  right: 7px;
  display: grid;
  place-items: center;
  width: 28px;
  height: 28px;
  border: 0;
  background: transparent;
  color: rgba(var(--v-theme-on-surface), 0.55);
}

.plugin-hover-card__close:hover {
  background: var(--astrbot-color-active);
  color: var(--astrbot-color-on-surface);
}

.nav-item-plugin-info {
  display: grid;
  place-items: center;
  width: 36px;
  height: 36px;
  border: 0;
  border-radius: 50%;
  background: transparent;
  color: rgba(var(--v-theme-on-surface), 0.55);
  cursor: pointer;
}

.plugin-hover-card__row {
  gap: var(--astrbot-space-1-5);
  margin-top: var(--astrbot-space-1);
  color: rgba(var(--v-theme-on-surface), 0.65);
  font-size: var(--astrbot-font-size-sm);
  line-height: 16px;
}

.plugin-hover-card__icon {
  color: rgba(var(--v-theme-on-surface), 0.45);
}

.plugin-hover-card__name {
  color: var(--astrbot-color-on-surface);
  font-weight: var(--astrbot-weight-medium);
}

.plugin-hover-card__id {
  color: rgba(var(--v-theme-on-surface), 0.55);
  overflow-wrap: anywhere;
}

.nav-item-pin {
  display: grid;
  place-items: center;
  padding: var(--astrbot-space-0-5);
  border: 0;
  background: transparent;
  color: rgba(var(--v-theme-on-surface), 0.45);
  opacity: 0;
  transition: opacity 0.15s ease;
}

.dashboard-nav-item:hover .nav-item-pin,
.nav-item-pin:focus-visible {
  opacity: 1;
}

.nav-item-pin:hover {
  color: rgba(var(--v-theme-on-surface), 0.85);
}

.nav-item-pin--active {
  color: var(--astrbot-color-primary);
  opacity: 1;
}

.rail-group {
  border-radius: var(--astrbot-radius-lg);
  transition: background-color 0.18s ease;
}

.rail-group.v-list-group--open {
  background: rgba(var(--v-theme-primary), 0.06);
}

.rail-group.v-list-group--open > :deep(.v-list-group__items) {
  padding-bottom: var(--astrbot-space-0-5);
}
</style>
