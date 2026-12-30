<script setup lang="ts">
import { computed, ref } from "vue";
import type { PluginPermissionReview } from "@/api/generated/openapi-v1";
import { useModuleI18n } from "@/i18n/composables";

const props = defineProps<{
  review: PluginPermissionReview;
  submitting?: boolean;
  installStep?: boolean;
  remote?: boolean;
}>();
const emit = defineEmits<{ decide: [approved: boolean]; back: [] }>();
const { tm, getRaw } = useModuleI18n("features/extension");
const showIds = ref(false);
const inProcess = computed(() => props.review.runtime_kind === "in_process");
const updating = computed(() => props.review.previous_version != null);
const blocked = computed(() =>
  props.review.capabilities.some((cap) => cap.required && !cap.granted),
);
const icons: Record<string, string> = {
  agent: "mdi-robot-outline",
  assets: "mdi-paperclip",
  conversation: "mdi-chat-outline",
  llm: "mdi-creation",
  message: "mdi-message-outline",
  models: "mdi-creation",
  "models.decision": "mdi-auto-fix",
  "models.inspect": "mdi-magnify",
  "models.synthesize": "mdi-volume-high",
  "models.transcribe": "mdi-microphone",
  plugin: "mdi-puzzle-outline",
  render: "mdi-image-outline",
  service: "mdi-server-network",
  session: "mdi-translate",
  storage: "mdi-database-outline",
  web: "mdi-web",
};

const groups = computed(() => {
  const labels = getRaw("dialogs.permissions.items") ?? {};
  const items = props.review.capabilities.map((cap) => ({
    ...cap,
    title: labels[cap.id]?.title ?? cap.id,
    description:
      labels[cap.id]?.description ?? tm("dialogs.permissions.unknown"),
    icon:
      cap.type === "special"
        ? "mdi-shield-key"
        : icons[cap.id] ??
          icons[cap.id.split(".")[0]] ??
          "mdi-shield-check-outline",
  }));
  // Keep any unresolved request visible, even if the manifest is unchanged.
  return [false, true].map((retained) => {
    const permissions = items.filter(
      (cap) => retained === (updating.value && !cap.added && cap.granted),
    );
    return {
      retained,
      count: permissions.length,
      sections: ["special", "basic"]
        .map((type) => ({
          type,
          items: permissions.filter((cap) => cap.type === type),
        }))
        .filter((section) => section.items.length),
    };
  });
});
</script>

<template>
  <v-card class="permissions">
    <v-card-title
      class="text-h3 pa-4 pb-0 pl-6 font-weight-bold d-flex align-center flex-wrap ga-2"
    >
      <span id="install-title">
        {{
          updating && !installStep
            ? tm("dialogs.update.title")
            : tm("dialogs.install.title")
        }}
      </span>
      <v-btn
        v-if="review.capabilities.length"
        size="small"
        variant="text"
        color="primary"
        class="ms-auto"
        :aria-pressed="showIds"
        @click="showIds = !showIds"
      >
        {{
          showIds
            ? tm("dialogs.permissions.hideIds")
            : tm("dialogs.permissions.showIds")
        }}
      </v-btn>
    </v-card-title>
    <v-card-text class="pt-4 pb-2">
      <div class="d-flex align-center flex-wrap ga-3 mb-4">
        <v-avatar color="primary" variant="tonal" rounded="lg" size="36">
          <v-icon icon="mdi-puzzle-outline" size="20" />
        </v-avatar>
        <div class="identity">
          <h3 class="identity-name font-weight-bold">{{ review.name }}</h3>
          <span class="text-medium-emphasis"
            ><template v-if="review.author">{{ review.author }} · </template>
            <template v-if="updating"
              >{{ review.previous_version }} →
            </template>
            {{ review.version }}
          </span>
        </div>
        <span
          v-if="inProcess"
          class="runtime-label d-flex align-center ga-1 text-medium-emphasis"
        >
          <v-icon icon="mdi-monitor-dashboard" size="17" />
          {{ tm("dialogs.permissions.inProcess") }}
        </span>
      </div>
      <template v-for="group in groups" :key="String(group.retained)">
        <component v-if="group.count" :is="group.retained ? 'details' : 'div'">
          <summary v-if="group.retained" class="py-3 font-weight-medium">
            {{ tm("dialogs.permissions.retained", { count: group.count }) }}
          </summary>
          <p v-else-if="updating" class="group-label text-medium-emphasis mb-2">
            {{ tm("dialogs.permissions.changes") }}
          </p>
          <section v-for="section in group.sections" :key="section.type">
            <h3 class="group-label text-medium-emphasis">
              {{ tm(`dialogs.permissions.${section.type}`) }}
            </h3>
            <div v-for="cap in section.items" :key="cap.id" class="permission">
              <v-icon
                class="mt-1"
                :class="{ 'text-medium-emphasis': section.type !== 'special' }"
                :color="section.type === 'special' ? 'warning' : undefined"
                :icon="cap.icon"
                size="18"
              />
              <div>
                <strong>{{ cap.title }}</strong>
                <code v-if="showIds && cap.title !== cap.id">{{ cap.id }}</code>
                <p class="text-medium-emphasis">{{ cap.description }}</p>
                <p v-if="cap.targets.length" class="mt-1">
                  {{
                    tm("dialogs.permissions.targets", {
                      targets: cap.targets.join(", "),
                    })
                  }}
                </p>
                <p
                  v-else-if="!cap.granted"
                  class="mt-1"
                  :class="cap.required ? 'text-error' : 'font-weight-medium'"
                >
                  {{
                    cap.required
                      ? tm("dialogs.permissions.requiredDenied")
                      : tm("dialogs.permissions.denied")
                  }}
                </p>
              </div>
            </div>
          </section>
        </component>
      </template>
      <div class="notice d-flex ga-2 pa-3 mt-3 rounded-lg">
        <v-icon icon="mdi-information-outline" size="18" />
        {{
          tm(
            remote
              ? "dialogs.remote.notice"
              : inProcess
                ? "dialogs.permissions.inProcessNotice"
                : "dialogs.permissions.notice",
          )
        }}
      </div>
    </v-card-text>
    <v-card-actions class="pa-4 pt-2 flex-wrap justify-end">
      <v-btn
        v-if="installStep"
        variant="text"
        class="me-auto"
        :disabled="submitting"
        @click="emit('back')"
      >
        {{ tm("buttons.back") }}
      </v-btn>
      <v-btn
        variant="text"
        :disabled="submitting"
        @click="emit('decide', false)"
      >
        {{ blocked ? tm("buttons.close") : tm("buttons.cancel") }}
      </v-btn>
      <v-btn
        v-if="!blocked"
        variant="tonal"
        color="primary"
        :loading="submitting"
        @click="emit('decide', true)"
      >
        {{
          updating && !installStep
            ? tm("buttons.update")
            : tm("buttons.install")
        }}
      </v-btn>
    </v-card-actions>
  </v-card>
</template>

<style scoped>
.permissions {
  overflow-wrap: anywhere;
}
#install-title {
  font-size: 1.0625rem;
}
.identity,
.permission,
.notice,
summary {
  font-size: 0.78125rem;
  line-height: 1.5;
}
.permissions .v-btn {
  text-transform: none;
  letter-spacing: normal;
}
.identity-name {
  font-size: 0.9375rem;
}
.identity {
  flex: 1 1 145px;
  min-width: 0;
}
.runtime-label,
.group-label {
  font-size: 0.75rem;
  font-weight: 400;
  line-height: 1.5;
}
.permission {
  display: grid;
  grid-template-columns: 18px minmax(0, 1fr);
  gap: 12px;
  padding-block: 9px;
}
.permission strong {
  font-size: 0.84375rem;
  font-weight: 550;
}
.permission p {
  margin-top: 2px;
}
.permission + .permission,
details {
  border-top: 1px solid rgba(var(--v-theme-on-surface), 0.07);
}
summary {
  cursor: pointer;
}
section + section {
  margin-top: 12px;
}
.permission code {
  display: block;
  width: fit-content;
  margin-top: 4px;
}
.notice {
  background: rgba(var(--v-theme-on-surface), 0.045);
  color: rgba(var(--v-theme-on-surface), 0.78);
}
</style>
