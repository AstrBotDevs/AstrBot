<script setup>
import LoadingState from "@/components/shared/LoadingState.vue";
import { ref, watch } from "vue";
import MarkdownContent from "@/components/shared/MarkdownContent.vue";
import { useModuleI18n } from "@/i18n/composables";

const props = defineProps({
  url: { type: String, required: true },
});
const emit = defineEmits(["missing"]);

const { tm } = useModuleI18n("features/extension");
const attempt = ref(0);
const status = ref("idle");
const content = ref("");
const baseUrl = ref(null);

watch(
  attempt,
  async (_, __, onCleanup) => {
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), 10000);
    let active = true;
    onCleanup(() => {
      active = false;
      clearTimeout(timeout);
      controller.abort();
    });
    status.value = "loading";

    try {
      const response = await fetch(props.url, {
        credentials: "omit",
        signal: controller.signal,
      });
      if (!active) return;
      if ([204, 404, 410].includes(response.status)) {
        emit("missing");
        return;
      }
      const type = response.headers
        .get("content-type")
        ?.split(";")[0]
        .trim()
        .toLowerCase();
      if (!response.ok || !["text/markdown", "text/plain"].includes(type)) {
        throw new Error("Unexpected changelog response");
      }
      const text = await response.text();
      if (!active) return;

      if (!text.trim()) {
        emit("missing");
        return;
      }
      // Relative links and images resolve against the fetched changelog itself.
      baseUrl.value = response.url || props.url;
      content.value = text;
      status.value = "ready";
    } catch {
      if (active) status.value = "error";
    } finally {
      clearTimeout(timeout);
    }
  },
  { immediate: true },
);
</script>

<template>
  <div class="update-changelog" aria-live="polite">
    <LoadingState v-if="status === 'loading'" />
    <v-alert
      v-else-if="status === 'error'"
      type="warning"
      variant="tonal"
      density="compact"
    >
      {{ tm("dialogs.update.changelogUnavailable") }}
      <v-btn variant="text" size="small" @click="attempt++">
        {{ tm("dialogs.update.retryChangelog") }}
      </v-btn>
    </v-alert>
    <div v-else-if="status === 'ready'" class="update-changelog__body">
      <MarkdownContent
        :content="content"
        :base-url="baseUrl"
        base-kind="document"
        :https-only="true"
      />
    </div>
  </div>
</template>

<style lang="scss" scoped>
.update-changelog {
  max-height: min(50dvh, 30rem);
  overflow: auto;
  overflow-wrap: anywhere;
  overscroll-behavior: contain;
}
</style>
