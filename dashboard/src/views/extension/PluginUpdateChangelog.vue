<script setup>
import { computed, ref, watch } from "vue";
import DOMPurify from "dompurify";
import MarkdownIt from "markdown-it-ts";
import { useModuleI18n } from "@/i18n/composables";

const props = defineProps({
  url: String,
  version: { type: String, required: true },
  expanded: Boolean,
});
const emit = defineEmits(["update:expanded"]);

const { tm } = useModuleI18n("features/extension");
const markdown = new MarkdownIt({ linkify: true });
const documentUrl = computed(() => {
  try {
    const url = new URL(props.url);
    if (url.protocol === "https:" && !url.username && !url.password) {
      return url.href;
    }
  } catch {
    return "";
  }
  return "";
});

const attempt = ref(0);
const status = ref("idle");
const content = ref("");

watch([() => props.expanded, attempt], async ([isExpanded], _, onCleanup) => {
  if (!isExpanded || !documentUrl.value || status.value === "ready") return;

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
    const response = await fetch(documentUrl.value, {
      credentials: "omit",
      signal: controller.signal,
    });
    const type = response.headers.get("content-type")?.split(";")[0].trim().toLowerCase();
    if (!response.ok || !["text/markdown", "text/plain"].includes(type)) {
      throw new Error("Unexpected changelog response");
    }
    const text = await response.text();
    if (!active) return;

    const container = document.createElement("div");
    container.append(DOMPurify.sanitize(markdown.render(text), { RETURN_DOM_FRAGMENT: true }));
    for (const element of container.querySelectorAll("a[href], img[src]")) {
      const isLink = element.tagName === "A";
      const attribute = isLink ? "href" : "src";
      let url;
      try {
        url = new URL(element.getAttribute(attribute), response.url || documentUrl.value);
      } catch {
        element.removeAttribute(attribute);
        continue;
      }
      if (url.protocol === "https:") {
        element.setAttribute(attribute, url.href);
        if (isLink) {
          element.target = "_blank";
          element.rel = "noopener noreferrer";
        }
      } else {
        element.removeAttribute(attribute);
      }
    }
    content.value = container.innerHTML;
    status.value = "ready";
  } catch {
    if (active) status.value = "error";
  } finally {
    clearTimeout(timeout);
  }
});
</script>

<template>
  <div v-if="documentUrl">
    <v-btn variant="text" size="small" color="primary" class="mt-2"
      :aria-expanded="expanded" @click="emit('update:expanded', !expanded)">
      {{ tm(expanded ? "dialogs.update.hideChangelog" : "dialogs.update.viewChangelog", { version }) }}
    </v-btn>
    <div v-if="expanded" class="update-changelog mt-2" aria-live="polite">
      <v-progress-linear v-if="status === 'loading'" indeterminate />
      <v-alert v-else-if="status === 'error'" type="warning" variant="tonal" density="compact">
        {{ tm("dialogs.update.changelogUnavailable") }}
        <v-btn variant="text" size="small" @click="attempt++">
          {{ tm("dialogs.update.retryChangelog") }}
        </v-btn>
      </v-alert>
      <div v-else-if="content" class="update-changelog__body" v-html="content"></div>
      <div v-else-if="status === 'ready'" class="text-medium-emphasis">
        {{ tm("detail.changelogEmpty") }}
      </div>
    </div>
  </div>
</template>

<style scoped>
.update-changelog {
  max-height: min(50dvh, 30rem);
  overflow: auto;
  overflow-wrap: anywhere;
  overscroll-behavior: contain;
}

.update-changelog__body :deep(:is(p, h1, h2, h3, h4, h5, h6, ul, ol, pre)) {
  margin-block: 0.5rem;
}

.update-changelog__body :deep(:is(ul, ol)) {
  padding-inline-start: 1.5rem;
}

.update-changelog__body :deep(img) {
  max-width: 100%;
}
</style>
