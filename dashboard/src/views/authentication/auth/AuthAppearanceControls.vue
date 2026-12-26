<script setup lang="ts">
import { computed } from 'vue';
import { useTheme } from 'vuetify';
import LanguageSwitcher from '@/components/shared/LanguageSwitcher.vue';
import StyledMenuContent from '@/components/shared/StyledMenuContent.vue';
import { useModuleI18n } from '@/i18n/composables';
import { useCustomizerStore } from '@/stores/customizer';

const { tm: t } = useModuleI18n('features/auth');
const customizer = useCustomizerStore();
const theme = useTheme();

const themeOptions = [
  { mode: 'light'  as const, icon: 'mdi-white-balance-sunny', labelKey: 'theme.light'  },
  { mode: 'dark'   as const, icon: 'mdi-weather-night',       labelKey: 'theme.dark'   },
  { mode: 'system' as const, icon: 'mdi-sync',                labelKey: 'theme.system' },
] as const;

function setThemeMode(mode: 'light' | 'dark' | 'system') {
  customizer.SET_THEME_MODE(mode);
  theme.global.name.value = customizer.uiTheme;
}

const currentThemeIcon = computed(() => {
  if (customizer.themeMode === 'dark') return 'mdi-weather-night';
  if (customizer.themeMode === 'system') return 'mdi-sync';
  return 'mdi-white-balance-sunny';
});
</script>

<template>
  <div class="d-flex align-center ga-1">
    <LanguageSwitcher />
    <v-divider vertical class="appearance-divider mx-1 align-self-center" />
    <v-menu open-on-click location="bottom center" offset="6">
      <template #activator="{ props }">
        <v-btn v-bind="props" icon variant="text" size="small">
          <v-icon size="18" color="primary">{{ currentThemeIcon }}</v-icon>
          <v-tooltip activator="parent" location="top">
            {{ t('theme.title') }}
          </v-tooltip>
        </v-btn>
      </template>
      <StyledMenuContent min-width="150" elevation="8">
        <v-list-item
          v-for="option in themeOptions"
          :key="option.mode"
          class="styled-menu-item"
          :class="{ 'styled-menu-item-active': customizer.themeMode === option.mode }"
          rounded="md"
          @click="setThemeMode(option.mode)"
        >
          <template #prepend>
            <v-icon size="16" class="theme-option-icon mr-2">{{ option.icon }}</v-icon>
          </template>
          <v-list-item-title>{{ t(option.labelKey) }}</v-list-item-title>
        </v-list-item>
      </StyledMenuContent>
    </v-menu>
  </div>
</template>

<style lang="scss" scoped>
.appearance-divider {
  height: 24px;
  opacity: 0.9;
  border-color: rgba(var(--v-theme-primary), 0.45);
}

.theme-option-icon {
  opacity: 0.85 !important;
}
</style>
