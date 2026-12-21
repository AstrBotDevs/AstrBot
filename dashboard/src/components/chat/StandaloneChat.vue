<template>
  <div class="standalone-chat d-flex flex-column" v-on="dragEvents">
    <transition name="drop-fade">
      <div v-if="isDragging" class="chat-drop-overlay">
        <div class="chat-drop-overlay-content">
          <v-icon size="48" color="primary">mdi-cloud-upload</v-icon>
          <span class="chat-drop-text">{{ tm("input.dropToUpload") }}</span>
        </div>
      </div>
    </transition>
    <section ref="messagesContainer" class="standalone-messages">
      <div v-if="initializing" class="standalone-state">
        <v-progress-circular indeterminate size="28" width="3" />
      </div>

      <div v-else-if="!activeMessages.length" class="standalone-state">
        <div class="welcome-title">{{ tm("welcome.title") }}</div>
      </div>

      <div v-else class="message-list d-flex flex-column">
        <div
          v-for="(msg, msgIndex) in activeMessages"
          :key="msg.id || `${msgIndex}-${msg.created_at || ''}`"
          class="message-row"
          :class="isUserMessage(msg) ? 'from-user' : 'from-bot'"
        >
          <div class="message-stack">
            <div
              class="message-bubble"
              :class="{ user: isUserMessage(msg), bot: !isUserMessage(msg) }"
            >
              <MessageContentTransition
                :loading="messageContent(msg).isLoading"
              >
                <template
                  v-for="(block, blockIndex) in renderBlocks(msg)"
                  :key="`${msgIndex}-block-${blockIndex}-${block.kind}`"
                >
                  <ReasoningBlock
                    v-if="block.kind === 'thinking'"
                    :parts="block.parts"
                    :is-dark="isDark"
                    :initial-expanded="false"
                    :is-streaming="isMessageStreaming(msg, msgIndex)"
                    :has-non-reasoning-content="
                      hasFollowingContentBlock(msg, blockIndex)
                    "
                  />

                  <template v-else>
                    <template
                      v-for="(part, partIndex) in block.parts"
                      :key="`${msgIndex}-${blockIndex}-${partIndex}-${part.type}`"
                    >
                      <div
                        v-if="part.type === 'plain' && isUserMessage(msg)"
                        class="plain-content"
                      >
                        {{ part.text || "" }}
                      </div>

                      <MarkdownMessagePart
                        v-else-if="part.type === 'plain'"
                        :content="part.text || ''"
                        :refs="messageRefs(msg)"
                        :is-dark="isDark"
                        :custom-html-tags="customMarkdownTags"
                        :is-streaming="isMessageStreaming(msg, msgIndex)"
                      />

                      <button
                        v-else-if="part.type === 'image'"
                        class="image-part"
                        type="button"
                        @click="openImage(partUrl(part))"
                      >
                        <img
                          :src="partUrl(part)"
                          :alt="part.filename || 'image'"
                        />
                      </button>

                      <audio
                        v-else-if="part.type === 'record'"
                        class="audio-part"
                        controls
                        :src="partUrl(part)"
                      />

                      <video
                        v-else-if="part.type === 'video'"
                        class="video-part"
                        controls
                        :src="partUrl(part)"
                      />

                      <div
                        v-else-if="part.type === 'file'"
                        class="file-part"
                        :style="{
                          '--attachment-color':
                            attachmentPresentation(part).color,
                        }"
                      >
                        <v-icon
                          class="file-part-icon"
                          :icon="attachmentPresentation(part).icon"
                          size="24"
                        />
                        <div class="file-part-meta">
                          <span class="file-part-name">
                            {{ attachmentName(part) }}
                          </span>
                          <span class="file-part-kind">
                            {{ attachmentPresentation(part).label }}
                          </span>
                        </div>
                      </div>

                      <PluginViewMessage
                        v-else-if="part.type === 'view'"
                        :part="part"
                        :is-dark="isDark"
                      />
                      <div
                        v-else-if="part.type === 'tool_call'"
                        class="tool-call-block"
                      >
                        <template
                          v-for="tool in part.tool_calls || []"
                          :key="tool.id || tool.name"
                        >
                          <ToolCallItem
                            v-if="isIPythonToolCall(tool)"
                            :is-dark="isDark"
                          >
                            <template #label>
                              <CodeXml :size="16" aria-hidden="true" />
                              <span>{{ tool.name || "python" }}</span>
                              <span class="tool-call-inline-status">
                                {{ toolCallStatusText(tool) }}
                              </span>
                            </template>
                            <template #details>
                              <IPythonToolBlock
                                :tool-call="normalizeToolCall(tool)"
                                :is-dark="isDark"
                                :show-header="false"
                                :force-expanded="true"
                              />
                            </template>
                          </ToolCallItem>
                          <ToolCallCard
                            v-else
                            :tool-call="normalizeToolCall(tool)"
                            :is-dark="isDark"
                          />
                        </template>
                      </div>

                      <ButtonActionRow
                        v-else-if="part.type === 'actionrow'"
                        :part="part"
                        @callback="handleButtonClick(msg, $event)"
                      />

                      <pre v-else class="unknown-part">{{
                        formatJson(part)
                      }}</pre>
                    </template>
                  </template>
                </template>
              </MessageContentTransition>
            </div>
          </div>
        </div>
      </div>
    </section>

    <section class="standalone-composer">
      <ChatInput
        ref="inputRef"
        v-model:prompt="draft"
        :staged-images-url="stagedImagesUrl"
        :staged-audio-url="stagedAudioUrl"
        :staged-files="stagedNonImageFiles"
        :disabled="sending || initializing"
        show-settings
        :is-recording="isRecording"
        :recording-mode="recordingMode"
        :voice-busy="voiceBusy"
        :audio-levels="audioLevels"
        @start-recording="startRecording"
        @stop-recording="stopRecording"
        @cancel-recording="cancelRecording"
        :is-running="Boolean(currSessionId && isSessionRunning(currSessionId))"
        :session-id="currSessionId || null"
        :current-session="currentSession"
        :config-id="configId || 'default'"
        :send-shortcut="sendShortcut"
        @send="sendCurrentMessage"
        @stop="stopCurrentSession"
        @open-settings="settingsOpen = true"
        @remove-image="removeImage"
        @remove-audio="removeAudio"
        @remove-file="removeFile"
        @paste-image="handlePaste"
        @file-select="handleFilesSelected"
      />
    </section>

    <ChatSettingsDialog
      v-model="settingsOpen"
      v-model:enable-streaming="enableStreaming"
      v-model:enable-reasoning="enableReasoning"
      v-model:send-shortcut="sendShortcut"
      v-model:transport-mode="transportMode"
      v-model:stt-provider="selectedSttProvider"
      :stt-providers="sttProviders"
      @configure-stt="settingsOpen = false; router.push('/chat/models?type=speech_to_text')"
    />

    <v-overlay
      v-model="imagePreview.visible"
      class="image-preview-overlay"
      scrim="rgba(0, 0, 0, 0.86)"
      @click="closeImage"
    >
      <img class="preview-image" :src="imagePreview.url" alt="preview" />
    </v-overlay>
  </div>
</template>

<script setup lang="ts">
import { chatPreferences } from "@/utils/chatPreferences";
import PluginViewMessage from "@/components/chat/message_list_comps/PluginViewMessage.vue";
import { useRouter } from "vue-router";
import { CodeXml } from "@lucide/vue";
import MessageContentTransition from "@/components/chat/MessageContentTransition.vue";
import {
  computed,
  nextTick,
  onBeforeUnmount,
  onMounted,
  reactive,
  ref,
  watch,
} from "vue";
import { chatApi, configRouteApi, fileApi } from "@/api/v1";
import ChatSettingsDialog from "@/components/chat/ChatSettingsDialog.vue";
import { useChatVoice } from "@/composables/useChatVoice";
import ChatInput from "@/components/chat/ChatInput.vue";
import { useDragUpload } from "@/composables/useDragUpload";
import {
  CHAT_MARKDOWN_CUSTOM_TAGS,
  registerChatMarkdownComponents,
} from "@/components/chat/chatMarkdownComponents";
import IPythonToolBlock from "@/components/chat/message_list_comps/IPythonToolBlock.vue";
import MarkdownMessagePart from "@/components/chat/message_list_comps/MarkdownMessagePart.vue";
import ReasoningBlock from "@/components/chat/message_list_comps/ReasoningBlock.vue";
import ToolCallCard from "@/components/chat/message_list_comps/ToolCallCard.vue";
import ToolCallItem from "@/components/chat/message_list_comps/ToolCallItem.vue";
import ButtonActionRow from "@/components/chat/ButtonActionRow.vue";
import {
  attachmentName,
  attachmentPresentation,
} from "@/components/chat/attachmentPresentation";
import { useMediaHandling } from "@/composables/useMediaHandling";
import {
  displayParts as displayMessageParts,
  messageBlocks as buildMessageBlocks,
  type MessageDisplayBlock,
  useMessages,
  type ChatRecord,
  type MessagePart,
  type TransportMode,
} from "@/composables/useMessages";
import type { Session } from "@/composables/useSessions";
import { useModuleI18n } from "@/i18n/composables";
import { useCustomizerStore } from "@/stores/customizer";
import { buildWebchatUmoDetails } from "@/utils/chatConfigBinding";

const props = withDefaults(defineProps<{ configId?: string | null }>(), {
  configId: "default",
});

registerChatMarkdownComponents();

const router = useRouter();
const { tm } = useModuleI18n("features/chat");
const customizer = useCustomizerStore();
const currSessionId = ref("");
const currentSession = ref<Session | null>(null);
const draft = ref("");
const initializing = ref(false);
const settingsOpen = ref(false);
const sendShortcut = ref<"enter" | "shift_enter">("enter");
const enableStreaming = ref(true);
const enableReasoning = ref(true);
const shouldStickToBottom = ref(true);
const messagesContainer = ref<HTMLElement | null>(null);
const inputRef = ref<InstanceType<typeof ChatInput> | null>(null);
const imagePreview = reactive({ visible: false, url: "" });

const isDark = computed(() => customizer.uiTheme === "PurpleThemeDark");
const customMarkdownTags = CHAT_MARKDOWN_CUSTOM_TAGS;

const {
  stagedFiles,
  stagedImagesUrl,
  stagedAudioUrl,
  stagedNonImageFiles,
  processAndUploadImage,
  processAndUploadFile,
  handlePaste,
  removeImage,
  removeAudio,
  removeFile,
  clearStaged,
  cleanupMediaCache,
} = useMediaHandling();
const {
  mode: recordingMode,
  busy: voiceBusy,
  levels: audioLevels,
  isRecording,
  sttProviders,
  selectedSttProvider,
  loadProviders: loadSttProviders,
  start: startRecording,
  finish: stopRecording,
  cancel: cancelRecording,
} = useChatVoice({
  draft,
  stagedFiles,
  contextKey: () => currSessionId.value,
  send: sendCurrentMessage,
  configureStt: () => {
    settingsOpen.value = false;
    void router.push("/chat/models?type=speech_to_text");
  },
});
watch(settingsOpen, (open) => {
  if (open) void loadSttProviders();
});

const { isDragging, dragEvents } = useDragUpload(handleFilesSelected);

const {
  sending,
  activeMessages,
  isSessionRunning,
  isMessageStreaming,
  isUserMessage,
  messageContent,
  createLocalExchange,
  sendMessageStream,
  sendButtonInteraction,
  stopSession,
} = useMessages({
  currentSessionId: currSessionId,
  onStreamUpdate: () => {
    if (shouldStickToBottom.value) {
      scrollToBottom();
    }
  },
});

function handleButtonClick(message: ChatRecord, callbackData: string) {
  if (!currSessionId.value) return;
  sendButtonInteraction({
    sessionId: currSessionId.value,
    sourceMessageId: message.id,
    callbackData,
  });
}

const transportMode = ref<TransportMode>(
  chatPreferences().global.transportMode === "websocket"
    ? "websocket"
    : "sse",
);

watch(transportMode, (mode) => {
  chatPreferences((preferences) => { preferences.global.transportMode = mode; });
});

onMounted(async () => {
  await ensureSession();
  inputRef.value?.focusInput();
});

onBeforeUnmount(() => {
  cleanupMediaCache();
});

async function ensureSession() {
  if (currSessionId.value) return currSessionId.value;
  initializing.value = true;
  try {
    const response = await chatApi.createSession();
    const session = response.data?.data as Session;
    currSessionId.value = session.session_id;
    currentSession.value = session;
    await bindConfigToSession(session.session_id);
    return session.session_id;
  } finally {
    initializing.value = false;
  }
}

async function bindConfigToSession(sessionId: string) {
  const confId = props.configId || "default";
  const umo = buildWebchatUmoDetails(sessionId, false).umo;
  await configRouteApi.upsert(umo, { config_id: confId });
}

async function sendCurrentMessage() {
  if (!draft.value.trim() && !stagedFiles.value.length) return;
  const sessionId = await ensureSession();
  const text = draft.value.trim();
  const parts = buildOutgoingParts(text);
  const messageId = crypto.randomUUID?.() || `${Date.now()}-${Math.random()}`;
  const selection = inputRef.value?.getCurrentSelection();
  const { userRecord, botRecord } = createLocalExchange({
    sessionId,
    messageId,
    parts,
  });

  draft.value = "";
  clearStaged({ revokeUrls: false });
  scrollToBottom();
  await focusChatInput();

  sendMessageStream({
    sessionId,
    messageId,
    parts,
    transport: transportMode.value,
    enableStreaming: enableStreaming.value,
    enableReasoning: enableReasoning.value,
    selectedProvider: selection?.providerId || "",
    selectedModel: selection?.modelName || "",
    userRecord,
    botRecord,
  });
}

function buildOutgoingParts(text: string): MessagePart[] {
  const parts: MessagePart[] = [];
  if (text) {
    parts.push({ type: "plain", text });
  }
  stagedFiles.value.forEach((file) => {
    parts.push({
      type: file.type,
      attachment_id: file.attachment_id,
      filename: file.filename,
      embedded_url: file.url,
    });
  });
  return parts;
}

function hasNonReasoningContent(message: ChatRecord) {
  return renderBlocks(message).some((block) => block.kind === "content");
}

function bubbleParts(message: ChatRecord) {
  return displayMessageParts(messageContent(message));
}

function renderBlocks(message: ChatRecord): MessageDisplayBlock[] {
  if (isUserMessage(message)) {
    const parts = bubbleParts(message);
    return parts.length ? [{ kind: "content", parts }] : [];
  }
  return buildMessageBlocks(messageContent(message));
}

function hasFollowingContentBlock(message: ChatRecord, blockIndex: number) {
  return renderBlocks(message)
    .slice(blockIndex + 1)
    .some((block) => block.kind === "content");
}

async function stopCurrentSession() {
  if (!currSessionId.value) return;
  await stopSession(currSessionId.value);
}

async function handleFilesSelected(files: FileList | File[]) {
  const selectedFiles = Array.from(files || []);
  for (const file of selectedFiles) {
    if (file.type.startsWith("image/")) {
      await processAndUploadImage(file);
    } else {
      await processAndUploadFile(file);
    }
  }
}

function scrollToBottom() {
  nextTick(() => {
    const container = messagesContainer.value;
    if (!container) return;
    container.scrollTop = container.scrollHeight;
    shouldStickToBottom.value = true;
  });
}

async function focusChatInput() {
  await nextTick();
  window.requestAnimationFrame(() => {
    inputRef.value?.focusInput();
  });
}

function messageRefs(message: ChatRecord) {
  const refs = messageContent(message).refs;
  if (refs && typeof refs === "object" && Array.isArray(refs.used)) {
    return refs as { used?: Array<Record<string, unknown>> };
  }
  return null;
}

function partUrl(part: MessagePart) {
  if (part.embedded_url) return part.embedded_url;
  if (part.embedded_file?.url) return part.embedded_file.url;
  if (part.attachment_id) return fileApi.contentUrl(part.attachment_id);
  const lookupFilename = part.stored_filename || part.filename;
  if (lookupFilename) return fileApi.byNameUrl(lookupFilename);
  return "";
}

function normalizeToolCall(tool: Record<string, unknown>) {
  const normalized = { ...tool };
  normalized.args = parseJsonSafe(normalized.args || normalized.arguments);
  normalized.result = parseJsonSafe(normalized.result);
  if (!normalized.ts) normalized.ts = Date.now() / 1000;
  if (normalized.result && typeof normalized.result === "object") {
    normalized.result = JSON.stringify(normalized.result, null, 2);
  }
  return normalized;
}

function isIPythonToolCall(tool: Record<string, unknown>) {
  const name = String(tool.name || "").toLowerCase();
  return name.includes("python") || name.includes("ipython");
}

function toolCallStatusText(tool: Record<string, unknown>) {
  // The turn ended before this call returned (see ToolCallCard).
  if (tool.phase === "unknown") return tm("toolStatus.interrupted");
  if (tool.finished_ts) return tm("toolStatus.done");
  return tm("toolStatus.running");
}

function formatJson(value: unknown) {
  if (typeof value === "string") return value;
  try {
    return JSON.stringify(value, null, 2);
  } catch {
    return String(value ?? "");
  }
}

function parseJsonSafe(value: unknown) {
  if (typeof value !== "string") return value;
  try {
    return JSON.parse(value);
  } catch {
    return value;
  }
}

function openImage(url: string) {
  imagePreview.url = url;
  imagePreview.visible = true;
}

function closeImage() {
  imagePreview.visible = false;
  imagePreview.url = "";
}
</script>

<style lang="scss" scoped>
.standalone-chat {
  --standalone-muted: rgba(var(--v-theme-on-surface), 0.62);
  height: 100%;
  min-height: 0;
  position: relative;
  background: var(--astrbot-color-background);
}

/* 全区域拖拽上传遮罩 */
.chat-drop-overlay {
  position: absolute;
  top: 0;
  left: 0;
  right: 0;
  bottom: 0;
  z-index: 100;
  pointer-events: none;
  display: flex;
  align-items: center;
  justify-content: center;
  background-color: rgba(var(--v-theme-primary), 0.12);
  border: 2px dashed rgba(var(--v-theme-primary), 0.45);
  border-radius: var(--astrbot-radius-xl);
}

.chat-drop-overlay-content {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: var(--astrbot-space-2);
}

.chat-drop-text {
  font-size: var(--astrbot-font-size-lg);
  font-weight: var(--astrbot-weight-medium);
  color: var(--astrbot-color-primary);
}

.drop-fade-enter-active,
.drop-fade-leave-active {
  transition: opacity 0.2s ease;
}

.drop-fade-enter-from,
.drop-fade-leave-to {
  opacity: 0;
}

.standalone-messages {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  padding: var(--astrbot-space-5) var(--astrbot-space-5-5) var(--astrbot-space-3-5);
}

.standalone-state {
  height: 100%;
  display: flex;
  align-items: center;
  justify-content: center;
  text-align: center;
}

.welcome-title {
  font-family: "Outfit", "Noto Sans", sans-serif;
  font-size: 24px;
  font-weight: var(--astrbot-weight-bold);
}

.message-list {
  gap: var(--astrbot-space-4-5);
  font-weight: 410;
}

.message-row {
  display: flex;
}

.message-row.from-user {
  justify-content: flex-end;
}

.message-stack {
  max-width: 88%;
}

.from-bot .message-stack {
  flex: 1 1 0;
  min-width: 0;
  max-width: 760px;
}

.from-user .message-stack {
  max-width: 70%;
}

.message-bubble {
  border-radius: var(--astrbot-radius-md);
  padding: var(--astrbot-space-2-5) var(--astrbot-space-3-5);
  line-height: 1.65;
  overflow-wrap: anywhere;
}

.message-bubble.user {
  padding: var(--astrbot-space-3) var(--astrbot-space-4-5);
  border-radius: var(--astrbot-radius-xl);
  background: rgba(var(--v-theme-primary), 0.16);
}

.message-bubble.bot {
  padding-left: 0;
  background: transparent;
}

.plain-content {
  white-space: pre-wrap;
}

.tool-call-inline-status {
  color: var(--standalone-muted);
}

.image-part {
  display: block;
  width: fit-content;
  max-width: 100%;
  border: 0;
  padding: 0;
  margin-top: var(--astrbot-space-2);
  background: transparent;
  cursor: zoom-in;
  text-align: left;
}

.image-part img {
  max-width: min(360px, 100%);
  max-height: 320px;
  border-radius: var(--astrbot-radius-md);
  object-fit: contain;
}

.audio-part,
.video-part {
  display: block;
  max-width: 100%;
  margin-top: var(--astrbot-space-2);
}

.video-part {
  max-height: 320px;
  border-radius: var(--astrbot-radius-md);
}

.file-part {
  --attachment-color: #607d8b;
  display: grid;
  grid-template-columns: auto minmax(0, 1fr);
  align-items: center;
  gap: var(--astrbot-space-2-5);
  width: min(420px, 100%);
  margin-top: var(--astrbot-space-2);
  padding: 9px 10px;
  border-radius: var(--astrbot-radius-md);
  background: rgba(var(--v-theme-on-surface), 0.055);
  background: linear-gradient(
    90deg,
    color-mix(in srgb, var(--attachment-color) 13%, transparent),
    rgba(var(--v-theme-on-surface), 0.055) 58%
  );
}

.file-part-icon {
  color: var(--attachment-color);
}

.file-part-meta {
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 1px;
}

.file-part-name {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: var(--astrbot-font-size-body);
  font-weight: var(--astrbot-weight-medium);
  line-height: 20px;
}

.file-part-kind {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--attachment-color);
  font-size: var(--astrbot-font-size-xs);
  font-weight: var(--astrbot-weight-bold);
  line-height: 14px;
}

.tool-call-block {
  margin: var(--astrbot-space-2) 0;
  display: flex;
  flex-direction: column;
  gap: var(--astrbot-space-1-5);
}

.message-bubble.bot
  > .tool-call-block:first-child
  :deep(.tool-call-card:first-child) {
  margin-top: 0;
}

.unknown-part {
  max-width: 100%;
  overflow-x: auto;
  border-radius: var(--astrbot-radius-md);
  padding: var(--astrbot-space-2-5);
  background: var(--astrbot-color-hover);
  font-size: var(--astrbot-font-size-md);
  line-height: 1.5;
}

.standalone-composer {
  position: relative;
  z-index: 1;
  padding-bottom: var(--astrbot-space-2-5);
  background: var(--astrbot-color-background);
}

.standalone-composer :deep(.input-area) {
  border-top: 0;
}

.image-preview-overlay {
  display: flex;
  align-items: center;
  justify-content: center;
}

.preview-image {
  max-width: min(92vw, 1000px);
  max-height: 88vh;
  border-radius: var(--astrbot-radius-md);
  object-fit: contain;
}
</style>
