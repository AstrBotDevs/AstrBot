<template>
  <div ref="root" class="astrbot-markdown-shell" @click="handleAnchorClick">
    <MarkdownRender
      class="astrbot-markdown"
      :content="preparedContent"
      :custom-id="customId"
      :custom-html-tags="customHtmlTags"
      :is-dark="resolvedIsDark"
      :final="!streaming"
      :smooth-streaming="streaming ? 'auto' : false"
      :fade="false"
      :typewriter="false"
      :node-virtual="false"
      :max-live-nodes="streaming ? MARKDOWN_MAX_LIVE_NODES : 0"
      :html-policy="MARKDOWN_HTML_POLICY"
      :parse-options="parseOptions"
      :style="rendererStyle"
    />
  </div>
</template>

<script setup lang="ts">
import { computed, provide, ref, useAttrs, type StyleValue } from "vue";
import { useTheme } from "vuetify";
import {
  MarkdownRender,
  enableKatex,
  enableMermaid,
  setCustomComponents,
} from "markstream-vue";
import "markstream-vue/index.css";
import "katex/dist/katex.min.css";
import GfmCodeBlock from "@/components/shared/GfmCodeBlock.vue";
import {
  MARKDOWN_HEADING_STYLE,
  MARKDOWN_HTML_POLICY,
  MARKDOWN_MAX_LIVE_NODES,
  createMarkdownTokenTransformer,
  prepareMarkdownSource,
} from "@/utils/markdown";

/** Custom id used by document surfaces; chat surfaces register their own. */
const DOCUMENT_CUSTOM_ID = "astrbot-markdown";

setCustomComponents(DOCUMENT_CUSTOM_ID, {
  code_block: GfmCodeBlock,
});

const props = withDefaults(
  defineProps<{
    content: string;
    /** Keeps streaming pacing and incremental rendering enabled. */
    streaming?: boolean;
    /** Overrides the Vuetify theme; surfaces that already know it can pass it. */
    isDark?: boolean;
    /** Scopes custom Markdown components registered through the same id. */
    customId?: string;
    customHtmlTags?: string[];
    /** Repository URL used to resolve relative links and images. */
    baseUrl?: string | null;
    /** Whether `baseUrl` is a repository or a fetched document. */
    baseKind?: "repo" | "document";
    /** Rejects external targets that do not resolve to HTTPS. */
    httpsOnly?: boolean;
  }>(),
  {
    streaming: false,
    isDark: undefined,
    customId: DOCUMENT_CUSTOM_ID,
    customHtmlTags: () => [],
    baseUrl: null,
    baseKind: "repo",
    httpsOnly: false,
  },
);

enableKatex();
enableMermaid();

const attrs = useAttrs();
const root = ref<HTMLElement | null>(null);
const theme = useTheme();
// Caller style overrides (chat metrics) must land on the renderer root, where
// markstream defines its own defaults.
const rendererStyle = computed<StyleValue>(() => [
  MARKDOWN_HEADING_STYLE,
  (attrs.style as StyleValue) ?? undefined,
]);
const resolvedIsDark = computed(
  () => props.isDark ?? theme.global.current.value.dark,
);
const preparedContent = computed(() =>
  prepareMarkdownSource(props.content, {
    baseUrl: props.baseUrl,
    baseKind: props.baseKind,
    httpsOnly: props.httpsOnly,
  }),
);
const parseOptions = computed(() => ({
  preTransformTokens: createMarkdownTokenTransformer({
    baseUrl: props.baseUrl,
    baseKind: props.baseKind,
    httpsOnly: props.httpsOnly,
  }),
}));

provide("isDark", resolvedIsDark);

/**
 * Scrolls in-document anchor links instead of letting them reach the router.
 *
 * Args:
 *   event: Click event bubbled up from the rendered Markdown.
 */
function handleAnchorClick(event: MouseEvent) {
  const target = event.target instanceof Element ? event.target : null;
  const anchor = target?.closest("a[href^='#']");
  if (!anchor) return;

  event.preventDefault();

  let anchorId = "";
  try {
    anchorId = decodeURIComponent(anchor.getAttribute("href")?.slice(1) ?? "");
  } catch {
    return;
  }
  if (!anchorId) return;

  root.value
    ?.querySelector(`#${CSS.escape(anchorId)}`)
    ?.scrollIntoView({ behavior: "smooth", block: "start" });
}
</script>

<style lang="scss" scoped>
@use "./markdownContent";
@use "../chat/chatMarkdown";
</style>
