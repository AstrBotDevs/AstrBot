<template>
  <StyledMenu
    v-model="open"
    location="end"
    offset="8"
    submenu
    transition="none"
    no-border
  >
    <template #activator="{ props: menuProps }">
      <v-list-item
        v-bind="menuProps"
        class="styled-menu-item"
        rounded="md"
        :disabled="!umo || !loaded || saving"
      >
        <template #prepend>
          <v-icon icon="mdi-account-outline" size="small" />
        </template>
        <v-list-item-title>{{ tm("persona.title") }}</v-list-item-title>
        <v-list-item-subtitle class="text-caption">
          {{ umo ? currentLabel : tm("persona.newChat") }}
        </v-list-item-subtitle>
        <template #append>
          <v-progress-circular
            v-if="saving"
            indeterminate
            size="16"
            width="2"
          />
          <v-icon
            v-else
            icon="mdi-chevron-right"
            size="small"
            class="text-medium-emphasis"
          />
        </template>
      </v-list-item>
    </template>

    <div class="persona-options">
      <v-list-item
        v-for="option in options"
        :key="option.value ?? ''"
        class="styled-menu-item"
        rounded="md"
        :active="option.value === current"
        @click="select(option.value)"
      >
        <v-list-item-title>{{ option.title }}</v-list-item-title>
      </v-list-item>
    </div>
  </StyledMenu>
</template>

<script setup lang="ts">
// Chooses the persona of one ChatUI conversation. The choice is the
// conversation's persona session override, the same setting as
// Config -> Manage session mappings -> Overrides -> Persona.
import { computed, ref, watch } from "vue";
import { personaApi, sessionApi } from "@/api/v1";
import StyledMenu from "@/components/shared/StyledMenu.vue";
import { useModuleI18n } from "@/i18n/composables";
import { buildWebchatUmoDetails } from "@/utils/chatConfigBinding";
import { useToast } from "@/utils/toast";

const props = withDefaults(
  defineProps<{ sessionId?: string | null; isGroup?: boolean }>(),
  { sessionId: null, isGroup: false },
);

const { tm } = useModuleI18n("features/chat");
const { tm: tmShared } = useModuleI18n("core/shared");
const toast = useToast();

const open = ref(false);
const loaded = ref(false);
const saving = ref(false);
const runtime = ref("astrbot");
const inherited = ref<Record<string, unknown>>({});
const overrides = ref<Record<string, unknown>>({});
const personaIds = ref<string[]>([]);

const umo = computed(() =>
  props.sessionId
    ? buildWebchatUmoDetails(props.sessionId, props.isGroup).umo
    : "",
);
// The override path follows the runtime of the conversation's profile.
const personaPath = computed(() =>
  runtime.value === "astrbot"
    ? "agent.config.persona.persona_id"
    : "agent.config.persona_id",
);
const current = computed(
  () => (overrides.value[personaPath.value] as string | undefined) ?? null,
);
const displayName = (id: string) =>
  id === "default" ? tmShared("personaSelector.defaultPersona") : id;
// null removes the override so the profile's persona applies again.
const options = computed(() => [
  {
    title: tm("persona.followDefault", {
      name: displayName(
        String(inherited.value[personaPath.value] || "default"),
      ),
    }),
    value: null as string | null,
  },
  ...personaIds.value.map((id) => ({ title: displayName(id), value: id })),
  { title: tm("persona.none"), value: "[%None]" },
]);
const currentLabel = computed(() => {
  if (!loaded.value) return "-";
  return (
    options.value.find((option) => option.value === current.value)?.title ??
    current.value
  );
});

async function load() {
  const target = umo.value;
  if (!target) {
    loaded.value = false;
    return;
  }
  try {
    const [settings, personas] = await Promise.all([
      sessionApi.overrides(target),
      personaApi.list(),
    ]);
    if (target !== umo.value) return;
    if (settings.data.status !== "ok")
      throw new Error(settings.data.message ?? "");
    runtime.value = settings.data.data.runtime;
    inherited.value = settings.data.data.inherited || {};
    overrides.value = settings.data.data.overrides || {};
    personaIds.value = (personas.data.data || []).map(
      (persona: { persona_id: string }) => persona.persona_id,
    );
    loaded.value = true;
  } catch (error) {
    if (target !== umo.value) return;
    console.error("Failed to load the conversation persona", error);
    loaded.value = false;
  }
}

async function select(value: string | null) {
  const target = umo.value;
  if (!target || saving.value || value === current.value) return;
  saving.value = true;
  try {
    const response = await sessionApi.upsertRule({
      umo: target,
      rule_key: "config_overrides",
      rule_value: { [personaPath.value]: value },
    });
    if (response.data.status !== "ok")
      throw new Error(response.data.message ?? "");
    if (target === umo.value) {
      overrides.value = response.data.data.overrides || {};
    }
  } catch (error: any) {
    toast.error(
      tm("persona.saveFailed", {
        error: error?.response?.data?.message || error?.message || "",
      }),
    );
  } finally {
    saving.value = false;
  }
}

watch(umo, load, { immediate: true });
// Reload on open: the profile, and so its runtime and persona, may have changed.
watch(open, (value) => {
  if (value) load();
});
</script>

<style scoped>
.persona-options {
  max-height: 320px;
  overflow-y: auto;
}
</style>
