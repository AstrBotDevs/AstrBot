<script setup lang="ts">
import { RouterView, useRoute } from "vue-router";
import { ref, onMounted, onBeforeUnmount, computed, defineAsyncComponent, watch } from "vue";
import VerticalSidebarVue from "./vertical-sidebar/VerticalSidebar.vue";
import VerticalHeaderVue from "./vertical-header/VerticalHeader.vue";
import { useCustomizerStore } from "@/stores/customizer";
import { useRouterLoadingStore } from "@/stores/routerLoading";
import { useCommonStore } from "@/stores/common";
import { useMobileDrawerStore } from "@/stores/mobileDrawer";
import { statsApi } from "@/api/v1";
import {
  ensurePlatformLogosLoaded,
  PLATFORM_LOGO_CHECK_INTERVAL_MS,
  refreshPlatformLogosOnError,
} from "@/utils/platformUtils";
import { useDisplay } from "vuetify";
import { useI18n } from "@/i18n/composables";

const Chat = defineAsyncComponent(() => import("@/components/chat/Chat.vue"));
const ReadmeDialog = defineAsyncComponent(() => import("@/components/shared/ReadmeDialog.vue"));

const FIRST_NOTICE_SEEN_KEY = "astrbot:first_notice_seen:v1";

const customizer = useCustomizerStore();
const commonStore = useCommonStore();
const mobileDrawer = useMobileDrawerStore();
const { locale } = useI18n();
const route = useRoute();
const routerLoadingStore = useRouterLoadingStore();
const isCurrentChatRoute = computed(() => Boolean(route.meta.chatWorkspace));
const isOnboardingRoute = computed(() => route.meta.chatWorkspace === "onboarding");
const isPluginViewRoute = computed(
  () => route.path.startsWith("/plugin-view/") || route.path.startsWith("/plugin-page/"),
);
const isProviderPageRoute = computed(() => route.path === "/providers");
const isPlatformPageRoute = computed(() => route.path === "/platforms");
const isViewportLockedRoute = computed(
  () =>
    isCurrentChatRoute.value ||
    isProviderPageRoute.value ||
    isPlatformPageRoute.value ||
    route.path === "/config" ||
    route.path === "/settings",
);
const isFullScreenRoute = computed(
  () => isCurrentChatRoute.value || isPluginViewRoute.value,
);
const shouldMountChat = ref(isCurrentChatRoute.value);

const { smAndDown } = useDisplay();
const showSidebar = computed(
  () =>
    !isCurrentChatRoute.value ||
    (!isOnboardingRoute.value && customizer.chatNavigationInSidebar && !smAndDown.value),
);

const hasFirstNotice = ref(false);
const showFirstNoticeDialog = ref(false);
let platformLogoTimer: number | undefined;

watch(isCurrentChatRoute, (isChatRoute) => {
  if (isChatRoute) {
    shouldMountChat.value = true;
  }
});

// Temporary mobile drawers must never survive a route transition. Chat stays
// mounted with v-show, so resetting the shared store here also covers Chat/Bot
// switches and navigation initiated from inside ChatUI.
watch(
  () => route.fullPath,
  () => mobileDrawer.SET(false),
  { immediate: true },
);

const maybeShowFirstNotice = async () => {
  if (isOnboardingRoute.value || localStorage.getItem(FIRST_NOTICE_SEEN_KEY) === "1") {
    return;
  }

  try {
    const response = await statsApi.firstNotice(locale.value);
    if (response.data.status !== "ok") {
      return;
    }

    const content = response.data?.data?.content;
    if (typeof content === "string" && content.trim().length > 0) {
      hasFirstNotice.value = true;
      showFirstNoticeDialog.value = true;
      return;
    }

    localStorage.setItem(FIRST_NOTICE_SEEN_KEY, "1");
  } catch (error) {
    console.error("Failed to load first notice:", error);
  }
};

const onFirstNoticeDialogUpdate = (visible: boolean) => {
  showFirstNoticeDialog.value = visible;
  if (!visible) {
    localStorage.setItem(FIRST_NOTICE_SEEN_KEY, "1");
  }
};

const refreshVisiblePlatformLogos = () => {
  if (!document.hidden) {
    void ensurePlatformLogosLoaded();
  }
};

onMounted(() => {
  document.addEventListener("error", refreshPlatformLogosOnError, true);
  document.addEventListener("visibilitychange", refreshVisiblePlatformLogos);
  refreshVisiblePlatformLogos();
  platformLogoTimer = window.setInterval(
    refreshVisiblePlatformLogos,
    PLATFORM_LOGO_CHECK_INTERVAL_MS,
  );
  setTimeout(async () => {
    try {
      const response = await statsApi.version();
      if (response.data.status === "ok") {
        commonStore.setAstrBotVersion(
          response.data.data?.version,
          response.data.data?.dashboard_version,
        );
      }
    } catch (error) {
      console.error("Failed to load version info:", error);
    }
    await maybeShowFirstNotice();
  }, 1000);
});

onBeforeUnmount(() => {
  window.clearInterval(platformLogoTimer);
  document.removeEventListener("error", refreshPlatformLogosOnError, true);
  document.removeEventListener("visibilitychange", refreshVisiblePlatformLogos);
});
</script>

<template>
  <v-locale-provider>
    <v-app
      class="dashboard-layout"
      :theme="useCustomizerStore().uiTheme"
      :class="[
        customizer.fontTheme,
        { 'sidebar-navigation-shell': customizer.chatNavigationInSidebar },
        customizer.mini_sidebar ? 'mini-sidebar' : '',
        customizer.inputBg ? 'inputWithbg' : '',
      ]"
    >
      <v-progress-linear
        v-if="routerLoadingStore.isLoading"
        :model-value="routerLoadingStore.progress"
        color="primary"
        height="2"
        fixed
        top
        style="z-index: 9999; position: absolute; opacity: 0.3"
      />
      <VerticalSidebarVue v-if="showSidebar" />
      <VerticalHeaderVue />
      <v-main :class="{ 'chat-main': isCurrentChatRoute }">
        <v-container
          fluid
          class="page-wrapper"
          :class="{
            'chat-mode-container': isCurrentChatRoute,
            'onboarding-mode-container': isOnboardingRoute,
            'viewport-locked-container':
              isProviderPageRoute || isPlatformPageRoute,
            'fullscreen-container': isFullScreenRoute,
          }"
        >
          <div
            class="page-content h-100 w-100"
            :class="{
              'page-content--locked': isViewportLockedRoute || isPluginViewRoute,
            }"
            :style="{
              padding: isFullScreenRoute ? '0' : undefined,
              position: isPluginViewRoute ? 'relative' : undefined,
            }"
          >
            <div
              v-if="shouldMountChat"
              v-show="isCurrentChatRoute"
              class="h-100 w-100 overflow-hidden"
            >
              <Chat :active="isCurrentChatRoute" />
            </div>
            <RouterView v-if="!isCurrentChatRoute" />
          </div>
        </v-container>
      </v-main>

      <ReadmeDialog
        v-if="hasFirstNotice"
        :show="showFirstNoticeDialog"
        mode="first-notice"
        @update:show="onFirstNoticeDialogUpdate"
      />
    </v-app>
  </v-locale-provider>
</template>

<style lang="scss" scoped>
/* Keep the content offset and both drawers on the same motion curve. */
.sidebar-navigation-shell .v-main,
.sidebar-navigation-shell :deep(.v-navigation-drawer),
.sidebar-navigation-shell :deep(.app-header-context) {
  transition: width 360ms cubic-bezier(0.22, 1, 0.36, 1),
    left 360ms cubic-bezier(0.22, 1, 0.36, 1),
    padding-left 360ms cubic-bezier(0.22, 1, 0.36, 1),
    margin-left 360ms cubic-bezier(0.22, 1, 0.36, 1),
    transform 360ms cubic-bezier(0.22, 1, 0.36, 1);
}
@media (prefers-reduced-motion: reduce) {
  .sidebar-navigation-shell .v-main,
  .sidebar-navigation-shell :deep(.v-navigation-drawer),
  .sidebar-navigation-shell :deep(.app-header-context) { transition: none; }
}

/* The header takes its own row in the flow, so the content area owns the remaining
   height and scrolls on its own instead of sliding under the header. */
:global(html:has(.dashboard-layout)),
:global(body:has(.dashboard-layout)) {
  height: 100%;
  overflow: hidden;
}

/* The shell is sized with dynamic viewport units: the mobile browsers' URL/toolbar
   area is excluded, so the bottom of the shell is never painted underneath it. */
.dashboard-layout,
.dashboard-layout :deep(.v-application__wrap) {
  height: 100dvh;
  min-height: 0;
  overflow: hidden;
}

.v-main {
  margin: 0;
  height: calc(100dvh - var(--astrbot-toolbar-height, 42px)) !important;
  padding-top: 0 !important;
  overflow: hidden !important;
  /* The document no longer scrolls; the content area does. Sticky offsets that were
     written for the document layout must be measured from the content area's own top. */
  --v-layout-top: 0px !important;
}

/* Keep the card frame fixed while its content scrolls inside the rounded edges. */
.page-wrapper {
  --astrbot-content-gap: var(--astrbot-space-1-5);
  background: rgb(var(--v-theme-containerBg));
  height: calc(100dvh - var(--astrbot-toolbar-height, 42px) - var(--astrbot-content-gap)) !important;
  width: calc(100% - var(--astrbot-content-gap));
  min-height: 0;
  margin: 0;
  padding: 0 !important;
  overflow: hidden;
  border: 0;
  border-radius: var(--astrbot-radius-xl);
}

.page-wrapper.onboarding-mode-container {
  width: calc(100% - 2 * var(--astrbot-content-gap));
  margin: 0 auto;
}

/* Let the content fill the available width on small screens. */
@media (max-width: 959.98px) {
  .page-wrapper {
    --astrbot-content-gap: 0px;
    border-radius: 0;
  }
}

.page-content {
  padding: var(--astrbot-space-2);
  overflow-x: hidden;
  overflow-y: auto;
  scrollbar-width: none;
}

.page-content::-webkit-scrollbar {
  width: 0;
  background: transparent;
}

/* Chat, workspace and plugin pages manage their own internal scrolling. */
.page-content--locked {
  overflow: hidden;
}

/* Extend the sidebar surface behind every corner and the right/bottom gaps. */
html:not([data-astrbot-desktop-platform='macos']) .v-main {
  background: var(--astrbot-chrome-bg) !important;
}

:global(html[data-astrbot-desktop-platform='macos']:has(.dashboard-layout)),
:global(html[data-astrbot-desktop-platform='macos'] body:has(.dashboard-layout)),
html[data-astrbot-desktop-platform='macos'] .dashboard-layout,
html[data-astrbot-desktop-platform='macos'] .dashboard-layout :deep(.v-application__wrap) {
  background: transparent !important;
}

/* Keep the macOS tint continuous behind the sidebar and the card gaps. */
html[data-astrbot-desktop-platform='macos'] .v-main {
  background: var(--astrbot-vibrancy-tint, transparent) !important;
}

/* The dark chat sidebar uses its own palette; match the corner notch to it. */
html:not([data-astrbot-desktop-platform='macos']) .v-application.v-theme--PurpleThemeDark .v-main.chat-main {
  background-image: linear-gradient(
    to right,
    var(--astrbot-chrome-bg, #242424) 0 calc(var(--v-layout-left) + 12px),
    transparent calc(var(--v-layout-left) + 12px) 100%
  ) !important;
}

/* The content offset must follow the pointer while resizing the chat drawer. */
.dashboard-layout:has(.chat-sidebar.resizing) .v-main {
  transition: none !important;
}

/* Navigation lists inherit the shared shell background. */
.dashboard-layout :deep(.leftSidebar .v-list),
.dashboard-layout :deep(.chat-sidebar .v-list) {
  background: transparent !important;
}
</style>
