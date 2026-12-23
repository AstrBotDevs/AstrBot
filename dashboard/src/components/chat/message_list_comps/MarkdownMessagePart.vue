<template>
  <MarkdownContent
    class="chat-markdown markdown-content"
    custom-id="chat-message"
    :content="content"
    :custom-html-tags="customHtmlTags"
    :is-dark="isDark"
    :streaming="isStreaming"
  />
</template>

<script setup lang="ts">
import { computed, provide } from "vue";
import MarkdownContent from "@/components/shared/MarkdownContent.vue";

const props = withDefaults(
  defineProps<{
    content: string;
    refs?: { used?: Array<Record<string, unknown>> } | null;
    isDark?: boolean;
    customHtmlTags?: string[];
    isStreaming?: boolean;
  }>(),
  { isDark: undefined },
);

const refsByIndex = computed(() => {
  const messageRefs = props.refs;
  const refs =
    messageRefs && Array.isArray(messageRefs.used) ? messageRefs.used : [];
  return refs.reduce<Record<string, Record<string, unknown>>>((acc, item) => {
    if (item.index != null) {
      acc[String(item.index)] = item;
    }
    return acc;
  }, {});
});

provide("webSearchResults", () => refsByIndex.value);
</script>

<style lang="scss" scoped src="./chatMarkdown.scss"></style>
