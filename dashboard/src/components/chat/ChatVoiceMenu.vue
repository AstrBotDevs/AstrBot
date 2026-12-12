<template>
  <!-- While recording in either mode, the same spot cancels. -->
  <v-btn
    v-if="recordingMode"
    icon
    variant="text"
    class="voice-btn"
    :aria-label="tm('voice.cancel')"
    @click="emit('cancel')"
  >
    <X :size="18" :stroke-width="1.75" />
    <v-tooltip activator="parent" location="top"
      >{{ tm("voice.cancel") }} (Esc)</v-tooltip
    >
  </v-btn>
  <!-- The mic dictates; the caret offers both ways. Without a speech-to-text
       model the mic opens the menu instead. -->
  <span v-else class="voice-split">
    <v-btn
      icon
      variant="text"
      class="voice-btn voice-main"
      :disabled="disabled"
      :aria-label="tm('voice.transcribe')"
      @click="sttAvailable ? emit('start', 'transcribe') : (menuOpen = true)"
    >
      <Mic :size="18" :stroke-width="1.75" />
      <v-tooltip activator="parent" location="top" :disabled="menuOpen">{{
        tm(sttAvailable ? "voice.transcribe" : "voice.noSttModel")
      }}</v-tooltip>
    </v-btn>
    <StyledMenu v-model="menuOpen" offset="8" location="top end">
      <template #activator="{ props: menuProps }">
        <v-btn
          v-bind="menuProps"
          icon
          variant="text"
          class="voice-btn voice-caret"
          :disabled="disabled"
          :aria-label="tm('voice.menuHint')"
        >
          <ChevronUp :size="14" :stroke-width="2" />
          <v-tooltip activator="parent" location="top" :disabled="menuOpen">{{
            holdKey
              ? `${tm("voice.menuHint")} · ${tm("voice.holdHint", { key: holdKey })}`
              : tm("voice.menuHint")
          }}</v-tooltip>
        </v-btn>
      </template>
      <!-- Close first: recording replaces the menu before it closes itself,
           and it would open again when recording ends. -->
      <v-list-item
        v-for="option in VOICE_OPTIONS"
        :key="option.mode"
        class="styled-menu-item voice-option"
        rounded="md"
        @click="
          menuOpen = false;
          option.mode === 'transcribe' && !sttAvailable
            ? emit('configureStt')
            : emit('start', option.mode);
        "
      >
        <template #prepend>
          <component
            :is="option.icon"
            class="voice-option-icon"
            :size="18"
            :stroke-width="1.75"
          />
        </template>
        <v-list-item-title>{{ tm(option.label) }}</v-list-item-title>
        <v-list-item-subtitle
          v-if="option.mode === 'transcribe' && !sttAvailable"
        >
          {{ tm("voice.noSttModel") }} ·
          <span class="voice-option-action">{{ tm("voice.configure") }}</span>
        </v-list-item-subtitle>
        <v-list-item-subtitle v-else>{{ tm(option.hint) }}</v-list-item-subtitle>
      </v-list-item>
    </StyledMenu>
  </span>
</template>

<script setup lang="ts">
// The input box's voice control: one click dictates, the caret menu also
// offers sending the recording itself.
import { ref } from "vue";
import { AudioLines, ChevronUp, Mic, X } from "@lucide/vue";
import StyledMenu from "@/components/shared/StyledMenu.vue";
import { useModuleI18n } from "@/i18n/composables";

withDefaults(
  defineProps<{
    recordingMode?: "transcribe" | "audio" | null;
    disabled?: boolean;
    sttAvailable?: boolean;
  }>(),
  { recordingMode: null, sttAvailable: true },
);
const emit = defineEmits<{
  start: [mode: "transcribe" | "audio"];
  cancel: [];
  configureStt: [];
}>();

const { tm } = useModuleI18n("features/chat");
const menuOpen = ref(false);
// Holding the key records and sends audio (ChatInput listens for ctrlKey, which
// is Control on macOS). Touch screens have no keyboard, so no hint there.
const holdKey = globalThis.matchMedia?.("(hover: hover)").matches
  ? /Mac/.test(navigator.platform) ? "Control+B" : "Ctrl+B"
  : "";
// Dictation first: the text can be checked before sending.
const VOICE_OPTIONS = [
  {
    mode: "transcribe",
    icon: Mic,
    label: "voice.transcribe",
    hint: "voice.transcribeHint",
  },
  {
    mode: "audio",
    icon: AudioLines,
    label: "voice.sendAudio",
    hint: "voice.sendAudioHint",
  },
] as const;
</script>

<style scoped>
.voice-split {
  display: inline-flex;
}

/* Same size and look as the input box's other icon buttons (.input-icon-btn). */
.voice-btn {
  width: 28px !important;
  height: 28px !important;
  min-width: 28px !important;
  background: transparent !important;
  color: rgb(var(--v-theme-on-surface)) !important;
}

.voice-btn:hover {
  background: rgba(var(--v-theme-on-surface), 0.04) !important;
}

.voice-main {
  border-radius: 14px 0 0 14px !important;
}

/* 24px is the smallest target WCAG 2.2 allows. */
.voice-caret {
  width: 24px !important;
  min-width: 24px !important;
  border-radius: 0 14px 14px 0 !important;
}

.voice-option-icon {
  margin-inline-end: 12px;
  opacity: 0.72;
}

/* Block instead of Vuetify's one-line clamp, so a long hint wraps. */
.voice-option :deep(.v-list-item-subtitle) {
  display: block;
  max-width: 240px;
  white-space: normal;
}

.voice-option-action {
  color: rgb(var(--v-theme-primary));
}
</style>
