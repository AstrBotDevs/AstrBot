<template>
  <div class="gfm-code-block">
    <div
      v-if="highlightedHtml"
      class="gfm-code-block__body"
      v-html="highlightedHtml"
    ></div>
    <pre v-else class="gfm-code-block__body gfm-code-block__fallback"><code>{{ code }}</code></pre>
    <button
      type="button"
      class="gfm-code-block__copy"
      :title="copyLabel"
      :aria-label="copyLabel"
      @click="copyCode"
    >
      <svg
        v-if="copied"
        width="16"
        height="16"
        viewBox="0 0 24 24"
        fill="none"
        stroke="currentColor"
        stroke-width="2"
        aria-hidden="true"
      >
        <polyline points="20,6 9,17 4,12"></polyline>
      </svg>
      <svg
        v-else
        width="16"
        height="16"
        viewBox="0 0 24 24"
        fill="none"
        stroke="currentColor"
        stroke-width="2"
        aria-hidden="true"
      >
        <rect x="9" y="9" width="13" height="13" rx="2" ry="2"></rect>
        <path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"></path>
      </svg>
    </button>
  </div>
</template>

<script setup lang="ts">
import { computed, inject, onUnmounted, ref, watch } from "vue";
import type { Ref } from "vue";
import { useI18n } from "@/i18n/composables";
import { copyToClipboard } from "@/utils/clipboard";

/**
 * Documents render fenced code the way GitHub does: a plain highlighted block
 * with one copy button that shows up on hover. Syntax highlighting is loaded
 * lazily so routes that never show document code (for example chat) do not pay
 * for the Shiki bundle.
 */

const props = defineProps<{
  node: {
    code?: string;
    language?: string;
    raw?: string;
  };
  isDark?: boolean;
}>();

const { t } = useI18n();
const injectedIsDark = inject<Ref<boolean> | boolean>("isDark", false);

const code = computed(() => String(props.node.code ?? ""));
const isDark = computed(() => {
  if (typeof props.isDark === "boolean") return props.isDark;
  return injectedIsDark instanceof Object && "value" in injectedIsDark
    ? Boolean(injectedIsDark.value)
    : Boolean(injectedIsDark);
});
const copyLabel = computed(() =>
  t(copied.value ? "core.common.copied" : "core.common.copy"),
);

const highlightedHtml = ref("");
const copied = ref(false);
let highlightRun = 0;
let copyTimer: ReturnType<typeof setTimeout> | null = null;

async function highlightCode() {
  const run = ++highlightRun;
  const source = code.value;
  // Show the plain fallback while the new code is highlighted, so the block
  // never displays the previous code with the current content.
  highlightedHtml.value = "";
  if (!source) return;

  try {
    const { ensureShikiLanguages, normalizeShikiLanguage, renderShikiCode } =
      await import("@/utils/shiki");
    const language = normalizeShikiLanguage(props.node.language ?? "");
    const highlighter = await ensureShikiLanguages([language]);
    if (run !== highlightRun) return;
    highlightedHtml.value = renderShikiCode(
      highlighter,
      source,
      language,
      isDark.value ? "dark" : "light",
    );
  } catch (err) {
    // Keep the plain block usable when highlighting is unavailable.
    console.warn("Failed to highlight document code block:", err);
    if (run === highlightRun) highlightedHtml.value = "";
  }
}

async function copyCode() {
  const success = await copyToClipboard(code.value);
  copied.value = success;
  if (copyTimer) clearTimeout(copyTimer);
  copyTimer = setTimeout(() => {
    copied.value = false;
    copyTimer = null;
  }, 2000);
}

watch(
  [code, () => props.node.language, isDark],
  () => {
    void highlightCode();
  },
  { immediate: true },
);

onUnmounted(() => {
  if (copyTimer) clearTimeout(copyTimer);
});
</script>
