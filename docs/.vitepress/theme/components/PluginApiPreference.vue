<script setup>
import { computed, ref, watch } from 'vue'
import { useData } from 'vitepress'

defineProps({ api: { type: String, required: true } })
const emit = defineEmits(['select'])
const { lang, page } = useData()
const zh = computed(() => lang.value.startsWith('zh'))
const expanded = ref(true)
const help = ref(false)

watch(page, () => {
  help.value = false
})
</script>

<template>
  <section class="api-preference" :aria-label="zh ? '插件 API 偏好' : 'Plugin API preference'">
    <button type="button" class="heading" :aria-expanded="expanded" @click="expanded = !expanded">
      {{ zh ? 'API 偏好' : 'API Preference' }}
      <span v-if="!expanded" class="current">{{ api === 'sdk' ? 'SDK' : 'In-Process' }}</span>
      <svg aria-hidden="true" width="14" height="14" viewBox="0 0 16 16">
        <path d="m4 10 4-4 4 4" />
      </svg>
    </button>
    <div v-show="expanded" class="panel">
      <div class="controls">
        <button type="button" :aria-pressed="api === 'star'" @click="emit('select', 'star')">
          In-Process
        </button>
        <button
          type="button"
          class="switch"
          role="switch"
          :aria-label="zh ? '使用 SDK 指南' : 'Use the SDK guide'"
          :aria-checked="api === 'sdk'"
          @click="emit('select', api === 'sdk' ? 'star' : 'sdk')"
        >
          <span class="thumb" />
        </button>
        <button type="button" :aria-pressed="api === 'sdk'" @click="emit('select', 'sdk')">
          SDK
        </button>
        <button
          type="button"
          class="help"
          :aria-label="zh ? '如何选择插件 API' : 'Which plugin API should I use?'"
          :aria-expanded="help"
          @click="help = !help"
        >
          <svg aria-hidden="true" width="17" height="17" viewBox="0 0 20 20">
            <circle cx="10" cy="10" r="8" />
            <path d="M7.8 7.5a2.25 2.25 0 1 1 3.5 1.9q-1.3.8-1.3 2M10 14h.01" />
          </svg>
        </button>
      </div>
      <div v-if="help" class="explanation">
        <template v-if="zh">
          <p><b>SDK</b>（预览）使用 <code>astrbot_plugin</code>，需要支持 SDK Bridge 的 AstrBot。</p>
          <p><b>In-Process</b> 使用 <code>astrbot.api</code>，插件在 Core 进程内运行。</p>
          <p>切换只影响文档，不会更改插件的运行方式。</p>
        </template>
        <template v-else>
          <p><b>SDK</b> (preview) uses <code>astrbot_plugin</code> and requires an AstrBot build with the SDK Bridge.</p>
          <p><b>In-Process</b> uses <code>astrbot.api</code> inside the Core process.</p>
          <p>This changes the guide only. Your plugin keeps its runtime.</p>
        </template>
      </div>
    </div>
  </section>
</template>

<style scoped>
.api-preference {
  padding: 16px 0;
  border-bottom: 1px solid var(--vp-c-divider);
  margin-bottom: 12px;
  font-size: 13px;
  line-height: 1.55;
  font-weight: 600;
}

button {
  border-radius: 5px;
}

button:focus-visible {
  outline: 2px solid var(--vp-c-brand-1);
  outline-offset: 2px;
}

.heading, .controls, .help {
  display: flex;
  align-items: center;
  justify-content: space-between;
}

.heading {
  width: 100%;
  gap: 8px;
  min-height: 26px;
  color: var(--vp-c-text-2);
  font-size: 14px;
}

.current {
  margin-left: auto;
  color: var(--vp-c-brand-1);
  font-size: 12px;
}

svg {
  stroke: currentColor;
  stroke-width: 1.7;
  stroke-linecap: round;
  stroke-linejoin: round;
  fill: none;
}

.heading[aria-expanded="false"] svg {
  transform: rotate(180deg);
}

.panel {
  margin-top: 8px;
  border-radius: 10px;
  background: var(--vp-c-bg-soft);
}

.controls {
  padding: 4px 8px 4px 10px;
  gap: 4px;
  min-height: 44px;
}

.controls button {
  height: 36px;
  white-space: nowrap;
  font-weight: inherit;
}

.controls [aria-pressed="false"] {
  color: var(--vp-c-text-2);
  font-weight: 500;
}

.help, .controls button:hover {
  color: var(--vp-c-brand-1);
}

.help {
  justify-content: center;
  min-width: 24px;
}

.switch {
  display: grid;
  align-items: center;
  width: 36px;
  flex-shrink: 0;
}

.thumb {
  display: flex;
  width: 36px;
  height: 20px;
  padding: 2px;
  border-radius: 12px;
  background: var(--vp-c-text-3);
}

.thumb::before {
  content: '';
  width: 16px;
  height: 16px;
  border-radius: 100%;
  background: white;
  box-shadow: 0 1px 3px #0003;
}

[aria-checked="true"] .thumb {
  background: var(--vp-c-brand-2);
}

[aria-checked="true"] .thumb::before {
  transform: translateX(16px);
}

.explanation {
  padding: 0 12px 12px;
  color: var(--vp-c-text-2);
  overflow-wrap: anywhere;
  font-weight: 400;
}

.explanation p + p {
  margin-top: 8px;
}

@media (prefers-reduced-motion: no-preference) {
  .thumb::before { transition: transform .18s; }
}

@media (max-width: 959px) {
  .api-preference {
    padding-top: 0;
    margin-bottom: 24px;
  }

  .controls {
    justify-content: center;
    gap: 16px;
    font-size: 14px;
  }
}
</style>
