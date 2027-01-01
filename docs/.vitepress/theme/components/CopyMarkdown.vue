<script setup lang="ts">
import { computed } from 'vue'
import { useData } from 'vitepress'
import { useCopyOrDownloadAsMarkdownButtons } from 'vitepress-plugin-llms/vitepress-components'

defineOptions({ name: 'CopyMarkdown' })

const { lang } = useData()
const { copied, copyAsMarkdown } = useCopyOrDownloadAsMarkdownButtons()

const isZh = computed(() => (lang.value || '').toLowerCase().startsWith('zh'))
const copyText = computed(() => (isZh.value ? '复制 Markdown' : 'Copy Markdown'))
const copiedText = computed(() => (isZh.value ? '已复制!' : 'Copied!'))

async function handleCopy() {
  if (copied.value) return
  await copyAsMarkdown()
}
</script>

<template>
  <div class="copy-markdown">
    <button
      type="button"
      :class="['copy-markdown__button', { copied }]"
      :aria-label="copied ? copiedText : copyText"
      aria-live="polite"
      @click="handleCopy"
    >
      <div class="content-wrapper">
        <span class="icon" aria-hidden="true">
          <svg
            v-if="!copied"
            xmlns="http://www.w3.org/2000/svg"
            width="16"
            height="16"
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            stroke-width="2"
            stroke-linecap="round"
            stroke-linejoin="round"
          >
            <rect width="14" height="14" x="8" y="8" rx="2" ry="2" />
            <path d="M4 16c-1.1 0-2-.9-2-2V4c0-1.1.9-2 2-2h10c1.1 0 2 .9 2 2" />
          </svg>
          <svg
            v-else
            xmlns="http://www.w3.org/2000/svg"
            width="16"
            height="16"
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            stroke-width="2"
            stroke-linecap="round"
            stroke-linejoin="round"
          >
            <path d="M20 6 9 17l-5-5" />
          </svg>
        </span>
        {{ copied ? copiedText : copyText }}
      </div>
    </button>
  </div>
</template>

<style scoped>
.copy-markdown {
  padding-top: 14px;
  margin-bottom: -6px;
  width: 100%;
}

.copy-markdown__button {
  display: flex;
  justify-content: center;
  align-items: center;
  font-weight: 500;
  font-size: 14px;
  position: relative;
  z-index: 1;
  transition: all 0.4s var(--ease-out-cubic, cubic-bezier(0.33, 1, 0.68, 1));
  cursor: pointer;
  border: 1px solid transparent;
  border-radius: 14px;
  padding: 7px 14px;
  width: 100%;
  overflow: hidden;
  color: var(--vp-c-text-1, #333);
  background-color: var(--vp-c-bg-alt, #f6f6f7);
  box-shadow: 0 2px 5px rgba(0, 0, 0, 0.02);
  will-change: transform, box-shadow;
}

.copy-markdown__button::before {
  content: "";
  position: absolute;
  top: 0;
  left: -100%;
  z-index: -1;
  transition: left 0.6s ease;
  background-color: var(--vp-c-brand-soft, #ddf4ff);
  width: 100%;
  height: 100%;
}

.copy-markdown__button:hover {
  transform: translateY(-1px);
  border-color: var(--vp-c-brand-soft, #ddf4ff);
  background-color: var(--vp-c-brand-soft, #ddf4ff);
}

.copy-markdown__button:active {
  transform: scale(0.9);
}

.copy-markdown__button.copied {
  color: var(--vp-c-brand-1, #007acc);
  background-color: var(--vp-c-brand-soft, #ddf4ff);
}

.copy-markdown__button.copied::before {
  left: 0;
  background-color: var(--vp-c-brand-soft, #ddf4ff);
}

.content-wrapper {
  display: flex;
  align-items: center;
  justify-content: center;
}

.icon {
  display: inline-flex;
  align-items: center;
  margin-right: 6px;
}
</style>
