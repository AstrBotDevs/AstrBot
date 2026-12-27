<template>
    <div class="ipython-tool-block" :class="{ compact: !showHeader }">
        <div v-if="displayExpanded" class="py-3 animate-fade-in">
            <!-- Code Section -->
            <div class="mb-3">
                <div v-if="shikiReady && code" class="code-highlighted"
                    v-html="highlightedCode"></div>
                <pre v-else class="code-fallback overflow-x-auto ma-0"
                    :class="{ 'dark-theme': isDark }">{{ code || 'No code available' }}</pre>
            </div>

            <!-- Result Section -->
            <div v-if="result" class="mt-3">
                <div class="result-label">
                    {{ tm('ipython.output') }}:
                </div>
                <pre class="result-content overflow-x-auto overflow-y-auto ma-0"
                    :class="{ 'dark-theme': isDark }">{{ formattedResult }}</pre>
            </div>
        </div>
    </div>
</template>

<script setup>
import { ref, computed, onMounted } from 'vue';
import { useModuleI18n } from '@/i18n/composables';

const props = defineProps({
    toolCall: {
        type: Object,
        required: true
    },
    isDark: {
        type: Boolean,
        default: false
    },
    initialExpanded: {
        type: Boolean,
        default: false
    },
    showHeader: {
        type: Boolean,
        default: true
    },
    forceExpanded: {
        type: Boolean,
        default: null
    }
});

const { tm } = useModuleI18n('features/chat');
const isExpanded = ref(props.initialExpanded);
const shikiHighlighter = ref(null);
const shikiReady = ref(false);
let shiki;

const code = computed(() => {
    try {
        if (props.toolCall.args && props.toolCall.args.code) {
            return props.toolCall.args.code;
        }
    } catch (err) {
        console.error('Failed to get iPython code:', err);
    }
    return null;
});

const result = computed(() => props.toolCall.result);

const formattedResult = computed(() => {
    if (!result.value) return '';
    try {
        const parsed = JSON.parse(result.value);
        return JSON.stringify(parsed, null, 2);
    } catch {
        return result.value;
    }
});

const highlightedCode = computed(() => {
    if (!shikiReady.value || !shikiHighlighter.value || !code.value) {
        return '';
    }
    try {
        return shiki.renderShikiCode(
            shikiHighlighter.value,
            code.value,
            'python',
            props.isDark ? 'dark' : 'light'
        );
    } catch (err) {
        console.error('Failed to highlight code:', err);
        return `<pre><code>${shiki.escapeHtml(code.value)}</code></pre>`;
    }
});

const displayExpanded = computed(() => {
    if (props.forceExpanded === null) {
        return isExpanded.value;
    }
    return props.forceExpanded;
});

onMounted(async () => {
    try {
        shiki = await import('@/utils/shiki');
        shikiHighlighter.value = await shiki.ensureShikiLanguages(['python']);
        shikiReady.value = true;
    } catch (err) {
        console.error('Failed to initialize Shiki:', err);
    }
});
</script>

<style lang="scss" scoped>
.ipython-tool-block {
    margin-bottom: var(--astrbot-space-3);
    margin-top: var(--astrbot-space-1-5);
    font-size: inherit;
    line-height: inherit;
}

.ipython-tool-block.compact {
    margin: 0;
}

.code-highlighted {
    border-radius: var(--astrbot-radius-sm);
    overflow: hidden;
    font-size: var(--tool-detail-font-size, var(--astrbot-font-size-sm));
    line-height: 1.5;
    overflow-x: auto;
}

.code-highlighted :deep(pre.shiki) {
    margin: 0;
    padding: var(--astrbot-space-4);
    border-radius: var(--astrbot-radius-sm);
    overflow: auto;
}

.code-highlighted :deep(pre.shiki code) {
    display: block;
    padding: 0;
    background: transparent;
    border-radius: 0;
}

.code-fallback {
    padding: var(--astrbot-space-3);
    border-radius: var(--astrbot-radius-sm);
    font-size: var(--tool-detail-font-size, var(--astrbot-font-size-sm));
    line-height: 1.5;
    background-color: #f5f5f5;
}

.code-fallback.dark-theme {
    background-color: rgb(var(--v-theme-codeBg));
}

.result-label {
    font-size: var(--tool-detail-font-size, var(--astrbot-font-size-sm));
    font-weight: var(--astrbot-weight-semibold);
    color: var(--astrbot-color-text-secondary);
    margin-bottom: var(--astrbot-space-1-5);
    opacity: 0.8;
}

.result-content {
    padding: var(--astrbot-space-3);
    border-radius: var(--astrbot-radius-sm);
    font-size: var(--tool-detail-font-size, var(--astrbot-font-size-sm));
    line-height: 1.5;
    background-color: #f5f5f5;
    max-height: 300px;
}

.result-content.dark-theme {
    background-color: rgb(var(--v-theme-codeBg));
}

.animate-fade-in {
    animation: fadeIn 0.2s ease-in-out;
}

.code-highlighted :deep(pre) {
    background-color: transparent !important;
}

@keyframes fadeIn {
    from {
        opacity: 0;
    }

    to {
        opacity: 1;
    }
}
</style>
