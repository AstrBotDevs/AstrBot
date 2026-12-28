import { defineStore } from 'pinia';
import { chatPreferences } from '@/utils/chatPreferences';
import config, { type ThemeMode, resolveUiTheme } from '@/config';

const DARK_THEMES: ReadonlySet<string> = new Set(['PurpleThemeDark']);

// Desktop chat sidebar width, dragged at its right edge.
export const CHAT_SIDEBAR_WIDTH = { default: 245, min: 200, max: 480 };

/** Width shown in a viewport: leave 646 px for the chat (320) and the
 * workbench (320 plus its 6 px gap), plus the navigation rail when it sits
 * beside the sidebar. */
export function chatSidebarWidthFor(saved: number, viewportWidth: number, railWidth = 0): number {
  return Math.max(CHAT_SIDEBAR_WIDTH.min, Math.min(saved, viewportWidth - 646 - railWidth));
}

/** Clamp a sidebar width; anything unusable becomes the default. */
export function clampChatSidebarWidth(width: unknown): number {
  return typeof width === 'number' && Number.isFinite(width)
    ? Math.round(Math.min(CHAT_SIDEBAR_WIDTH.max, Math.max(CHAT_SIDEBAR_WIDTH.min, width)))
    : CHAT_SIDEBAR_WIDTH.default;
}


export const useCustomizerStore = defineStore('customizer', {
  state: () => ({
    Sidebar_drawer: config.Sidebar_drawer,
    Customizer_drawer: config.Customizer_drawer,
    mini_sidebar: config.mini_sidebar,
    fontTheme: 'Noto Sans SC',
    uiTheme: config.uiTheme,
    themeMode: config.themeMode as ThemeMode,
    inputBg: config.inputBg,
    chatNavigationInSidebar: chatPreferences().global.navigationInSidebar === true,
    chatSidebarOpen: false, // chat mode mobile sidebar state
    chatSidebarCollapsed: false, // chat mode desktop sidebar state
    chatSidebarWidth: clampChatSidebarWidth(chatPreferences().global.sidebarWidth),
  }),

  getters: {
    isDark: (state) => state.uiTheme ? DARK_THEMES.has(state.uiTheme) : false,
  },

  actions: {
    SET_SIDEBAR_DRAWER() {
      this.Sidebar_drawer = !this.Sidebar_drawer;
    },
    SET_MINI_SIDEBAR(payload: boolean) {
      this.mini_sidebar = payload;
    },
    SET_FONT(payload: string) {
      this.fontTheme = payload;
    },

    SET_UI_THEME(payload: string) {
      this.uiTheme = payload;
      localStorage.setItem('uiTheme', payload);
      const mode: ThemeMode = payload === 'PurpleThemeDark' ? 'dark' : 'light';
      this.themeMode = mode;
      localStorage.setItem('themeMode', mode);
    },

    SET_THEME_MODE(mode: ThemeMode) {
      this.themeMode = mode;
      localStorage.setItem('themeMode', mode);
      const uiTheme = resolveUiTheme(mode);
      this.uiTheme = uiTheme;
      localStorage.setItem('uiTheme', uiTheme);
    },

    SET_CHAT_NAVIGATION_IN_SIDEBAR(payload: boolean) {
      this.chatNavigationInSidebar = payload;
      chatPreferences((preferences) => { preferences.global.navigationInSidebar = payload; });
    },

    TOGGLE_CHAT_SIDEBAR() {
      this.chatSidebarOpen = !this.chatSidebarOpen;
    },
    SET_CHAT_SIDEBAR(payload: boolean) {
      this.chatSidebarOpen = payload;
    },
    SET_CHAT_SIDEBAR_COLLAPSED(payload: boolean) {
      this.chatSidebarCollapsed = payload;
    },
    SET_CHAT_SIDEBAR_WIDTH(payload: number) {
      const width = clampChatSidebarWidth(payload);
      this.chatSidebarWidth = width;
      chatPreferences((preferences) => { preferences.global.sidebarWidth = width; });
    },
  },
});
