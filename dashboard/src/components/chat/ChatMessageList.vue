<template>
  <div
    ref="listRoot"
    class="chat-message-list"
    :class="[`variant-${variant}`, { 'is-dark': isDark }]"
  >
    <div class="messages-list">
      <div
        v-for="(msg, msgIndex) in messages"
        :key="msg.id || `${msgIndex}-${msg.created_at || ''}`"
        class="message-row"
        :class="isUserMessage(msg) ? 'from-user' : 'from-bot'"
        :data-message-id="msg.id == null ? undefined : String(msg.id)"
      >
        <v-avatar
          v-if="!isUserMessage(msg)"
          class="bot-avatar"
          :size="avatarSize"
        >
          <span class="bot-avatar-symbol" aria-hidden="true">✦</span>
        </v-avatar>

        <div class="message-stack">
          <div
            v-if="isUserMessage(msg) && userAttachmentParts(msg).length"
            class="sent-attachments"
            :class="{
              'images-only': hasImageOnlyAttachments(msg),
              'has-media': userAttachmentParts(msg).some(
                (part) => part.type === 'record' || part.type === 'video',
              ),
            }"
          >
            <template
              v-for="(part, attachmentIndex) in userAttachmentParts(msg)"
              :key="`${msgIndex}-attachment-${attachmentIndex}-${part.type}`"
            >
              <button
                v-if="part.type === 'image'"
                class="sent-attachment-card sent-image-card"
                type="button"
                @click="openImage(partUrl(part))"
              >
                <img :src="partUrl(part)" :alt="part.filename || 'image'" />
              </button>

              <div
                v-else
                class="sent-attachment-card sent-file-card"
                :class="{
                  'sent-media-card': part.type === 'record' || part.type === 'video',
                }"
              >
                <div
                  class="sent-attachment-icon"
                  :style="{
                    '--attachment-color': attachmentPresentation(part).color,
                  }"
                >
                  <v-icon
                    class="sent-attachment-icon-symbol"
                    :icon="attachmentPresentation(part).icon"
                    size="24"
                  />
                  <span class="sent-attachment-ext text-truncate">
                    {{ attachmentPresentation(part).label }}
                  </span>
                </div>
                <span class="sent-attachment-name text-truncate">
                  {{ attachmentName(part) }}
                </span>
                <v-btn
                  icon="mdi-download"
                  size="x-small"
                  variant="text"
                  :aria-label="tm('workspaceFiles.download')"
                  :loading="
                    downloadingFiles.has(
                      part.attachment_id ||
                        part.stored_filename ||
                        part.filename ||
                        '',
                    )
                  "
                  @click="downloadPart(part)"
                />
                <audio
                  v-if="part.type === 'record'"
                  class="audio-part"
                  controls
                  preload="metadata"
                  :src="partUrl(part)"
                />
                <video
                  v-else-if="part.type === 'video'"
                  class="video-part"
                  controls
                  preload="metadata"
                  :src="partUrl(part)"
                />
              </div>
            </template>
          </div>

          <div
            v-if="shouldShowMessageBubble(msg)"
            class="message-bubble"
            :class="{ user: isUserMessage(msg), bot: !isUserMessage(msg) }"
            @mouseup="handleMouseUp($event, msg)"
          >
            <MessageContentTransition :loading="messageContent(msg).isLoading">
              <template v-if="isEditingMessage(msg)">
                <div class="inline-message-editor d-flex flex-column">
                  <textarea
                    :value="editDraft"
                    class="inline-message-editor-input"
                    rows="2"
                    autofocus
                    @input="
                      emit(
                        'update:editDraft',
                        ($event.target as HTMLTextAreaElement).value,
                      )
                    "
                    @keydown.esc="emit('cancelEdit')"
                  ></textarea>
                  <div class="inline-message-editor-actions d-flex justify-end">
                    <v-btn
                      class="inline-message-editor-action"
                      size="small"
                      variant="text"
                      @click="emit('cancelEdit')"
                    >
                      {{ t("core.common.cancel") }}
                    </v-btn>
                    <v-btn
                      class="inline-message-editor-action"
                      size="small"
                      color="primary"
                      variant="tonal"
                      :loading="savingEdit"
                      @click="emit('saveEdit')"
                    >
                      {{ t("core.common.save") }}
                    </v-btn>
                  </div>
                </div>
              </template>

              <MessageWork
                v-else
                :blocks="renderBlocks(msg)"
                :is-user="isUserMessage(msg)"
                :is-streaming="isMessageStreaming(msg, msgIndex)"
                :stats="messageContent(msg).agentStats"
                :created-at="msg.created_at"
                v-slot="{ blocks, offset }"
              >
                <template
                  v-for="(block, blockIndex) in blocks"
                  :key="`${msgIndex}-block-${blockIndex}-${block.kind}`"
                >
                  <ReasoningBlock
                    v-if="block.kind === 'thinking'"
                    :parts="block.parts"
                    :is-dark="isDark"
                    :initial-expanded="false"
                    :is-streaming="isMessageStreaming(msg, msgIndex)"
                    :has-non-reasoning-content="
                      hasFollowingContentBlock(msg, blockIndex + offset)
                    "
                  />

                  <template v-else>
                    <template
                      v-for="(part, partIndex) in block.parts"
                      :key="`${msgIndex}-${blockIndex}-${partIndex}-${part.type}`"
                    >
                      <button
                        v-if="part.type === 'reply'"
                        class="reply-quote"
                        type="button"
                        @click="scrollToMessage(part.message_id)"
                      >
                        <v-icon size="15">mdi-reply</v-icon>
                        <span>{{
                          replyPreview(part.message_id, part.selected_text)
                        }}</span>
                      </button>

                      <div
                        v-else-if="part.type === 'plain' && isUserMessage(msg)"
                        class="plain-content"
                      >
                        {{ part.text || "" }}
                      </div>

                      <div
                        v-else-if="
                          part.type === 'plain' && messageThreads(msg).length
                        "
                        class="threaded-message-content"
                      >
                        <ThreadedMarkdownMessagePart
                          :text="part.text || ''"
                          :threads="messageThreads(msg)"
                          :refs="resolvedMessageRefs(msg)"
                          :is-dark="isDark"
                          :custom-html-tags="customMarkdownTags"
                          :is-streaming="isMessageStreaming(msg, msgIndex)"
                          @open-thread="emit('openThread', $event)"
                        />
                      </div>

                      <ChatErrorCard
                        v-else-if="part.type === 'error'"
                        :code="part.code"
                        :message="part.message"
                        @configure-models="emit('configureModels')"
                      />

                      <MarkdownMessagePart
                        v-else-if="part.type === 'plain'"
                        :content="part.text || ''"
                        :refs="resolvedMessageRefs(msg)"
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

                      <ButtonActionRow
                        v-else-if="part.type === 'actionrow'"
                        :part="part"
                        @callback="
                          emit('buttonClick', {
                            message: msg,
                            callbackData: $event,
                          })
                        "
                      />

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
                        <v-btn
                          class="file-part-action"
                          icon="mdi-download"
                          size="x-small"
                          variant="text"
                          :loading="
                            downloadingFiles.has(
                              part.attachment_id ||
                                part.stored_filename ||
                                part.filename ||
                                '',
                            )
                          "
                          @click="downloadPart(part)"
                        />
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

                      <div v-else class="unknown-part">
                        {{ formatJson(part) }}
                      </div>
                    </template>
                  </template>
                </template>
              </MessageWork>
            </MessageContentTransition>
          </div>

          <div v-if="showMessageMeta(msg, msgIndex)" class="message-meta">
            <span v-if="isUserMessage(msg) && msg.created_at">{{
              formatTime(msg.created_at)
            }}</span>
            <span
              v-if="canEditMessage(msg, msgIndex)"
              :title="
                msg.can_edit === false
                  ? tm(
                      `history.${
                        msg.edit_unavailable_reason || 'context_unavailable'
                      }`,
                    )
                  : tm('history.edit')
              "
            >
              <v-btn
                icon
                size="x-small"
                variant="text"
                :disabled="msg.can_edit === false"
                :aria-label="
                  msg.can_edit === false
                    ? tm(
                        `history.${
                          msg.edit_unavailable_reason || 'context_unavailable'
                        }`,
                      )
                    : tm('history.edit')
                "
                @click="emit('openEdit', msg)"
              >
                <SquarePen :size="14" :stroke-width="2" />
              </v-btn>
            </span>
            <RegenerateMenu
              v-if="canRegenerateMessage(msg, msgIndex)"
              :disabled="msg.can_retry === false"
              :unavailable-reason="
                msg.can_retry === false
                  ? tm(
                      `history.${
                        msg.retry_unavailable_reason || 'context_unavailable'
                      }`,
                    )
                  : ''
              "
              @retry="emit('regenerate', msg)"
              @retry-with-model="emit('regenerateWithModel', msg, $event)"
            />
            <v-btn
              v-if="enableCopy && !isUserMessage(msg)"
              icon
              size="x-small"
              variant="text"
              @click="copyMessage(msg)"
            >
              <Copy :size="14" :stroke-width="2" />
            </v-btn>
            <v-menu
              v-if="messageContent(msg).agentStats"
              location="bottom"
              transition="none"
            >
              <template #activator="{ props: statsProps }">
                <v-btn v-bind="statsProps" icon size="x-small" variant="text">
                  <Info :size="14" :stroke-width="2" />
                </v-btn>
              </template>
              <v-card class="stats-card" elevation="4">
                <div
                  v-if="cachedInputTokens(messageContent(msg).agentStats) > 0"
                  class="stats-row"
                >
                  <span>{{ tm("stats.cachedTokens") }}</span>
                  <strong>{{
                    cachedInputTokens(messageContent(msg).agentStats)
                  }}</strong>
                </div>
                <div class="stats-row">
                  <span>{{ tm("stats.inputTokens") }}</span>
                  <strong>{{
                    inputTokens(messageContent(msg).agentStats)
                  }}</strong>
                </div>
                <div class="stats-row">
                  <span>{{ tm("stats.outputTokens") }}</span>
                  <strong>{{
                    outputTokens(messageContent(msg).agentStats)
                  }}</strong>
                </div>
                <div
                  v-if="agentTtft(messageContent(msg).agentStats)"
                  class="stats-row"
                >
                  <span>{{ tm("stats.ttft") }}</span>
                  <strong>{{
                    agentTtft(messageContent(msg).agentStats)
                  }}</strong>
                </div>
                <div class="stats-row">
                  <span>{{ tm("stats.duration") }}</span>
                  <strong>{{
                    agentDuration(messageContent(msg).agentStats)
                  }}</strong>
                </div>
              </v-card>
            </v-menu>
            <StyledMenu
              v-if="messageThreads(msg).length"
              location="bottom"
              transition="none"
              no-border
            >
              <template #activator="{ props: threadMenuProps }">
                <button
                  v-bind="threadMenuProps"
                  class="message-thread-meta"
                  type="button"
                >
                  <v-icon size="14">mdi-source-branch</v-icon>
                  <span>{{
                    threadCountLabel(messageThreads(msg).length)
                  }}</span>
                </button>
              </template>
              <v-list-item
                v-for="thread in messageThreads(msg)"
                :key="thread.thread_id"
                class="styled-menu-item thread-menu-item"
                rounded="md"
                @click="emit('openThread', thread)"
              >
                <template #prepend>
                  <v-icon size="16">mdi-source-branch</v-icon>
                </template>
                <v-list-item-title class="thread-menu-title">
                  {{ threadPreview(thread) }}
                </v-list-item-title>
              </v-list-item>
            </StyledMenu>
            <div v-if="messageRefs(msg).length" class="message-meta-refs">
              <ActionRef
                :refs="resolvedMessageRefs(msg)"
                @open-refs="handleOpenRefs"
              />
            </div>
            <span
              v-if="!isUserMessage(msg) && msg.created_at"
              class="message-time"
              >{{ formatTime(msg.created_at) }}</span
            >
          </div>
          <slot name="after-message" :message="msg" />
        </div>
      </div>
    </div>

    <RefsSidebar
      v-if="manageRefsSidebar"
      v-model="refsSidebarOpen"
      :refs="selectedRefs"
    />

    <v-overlay
      v-model="imagePreview.visible"
      class="image-preview-overlay"
      scrim="rgba(0, 0, 0, 0.86)"
      @click="closeImage"
    >
      <img
        :src="imagePreview.url"
        class="preview-image"
        alt="preview"
        @click.stop
      />
    </v-overlay>
  </div>
</template>

<script setup lang="ts">
import ChatErrorCard from "@/components/chat/message_list_comps/ChatErrorCard.vue";
import PluginViewMessage from "@/components/chat/message_list_comps/PluginViewMessage.vue";
import MessageContentTransition from "@/components/chat/MessageContentTransition.vue";
import { computed, nextTick, reactive, ref } from "vue";
import { Copy, Info, SquarePen, CodeXml } from "@lucide/vue";
import axios from "axios";
import { fileApi } from "@/api/v1";
import RegenerateMenu, {
  type RegenerateModelSelection,
} from "@/components/chat/RegenerateMenu.vue";
import ThreadedMarkdownMessagePart from "@/components/chat/ThreadedMarkdownMessagePart.vue";
import MessageWork from "@/components/chat/message_list_comps/MessageWork.vue";
import ReasoningBlock from "@/components/chat/message_list_comps/ReasoningBlock.vue";
import ToolCallCard from "@/components/chat/message_list_comps/ToolCallCard.vue";
import ToolCallItem from "@/components/chat/message_list_comps/ToolCallItem.vue";
import IPythonToolBlock from "@/components/chat/message_list_comps/IPythonToolBlock.vue";
import RefsSidebar from "@/components/chat/message_list_comps/RefsSidebar.vue";
import ActionRef from "@/components/chat/message_list_comps/ActionRef.vue";
import ButtonActionRow from "@/components/chat/ButtonActionRow.vue";
import MarkdownMessagePart from "@/components/chat/message_list_comps/MarkdownMessagePart.vue";
import StyledMenu from "@/components/shared/StyledMenu.vue";
import {
  CHAT_MARKDOWN_CUSTOM_TAGS,
  registerChatMarkdownComponents,
} from "@/components/chat/chatMarkdownComponents";
import {
  attachmentName,
  attachmentPresentation,
} from "@/components/chat/attachmentPresentation";
import {
  displayParts as displayMessageParts,
  messageBlocks as buildMessageBlocks,
  type MessageDisplayBlock,
} from "@/composables/useMessages";
import type {
  ChatContent,
  ChatRecord,
  ChatThread,
  MessagePart,
} from "@/composables/useMessages";
import { useI18n, useModuleI18n } from "@/i18n/composables";
import { copyToClipboard } from "@/utils/clipboard";

const props = withDefaults(
  defineProps<{
    messages: ChatRecord[];
    isDark?: boolean;
    isMessageStreaming?: (message: ChatRecord, index: number) => boolean;
    variant?: "main" | "thread";
    enableEdit?: boolean;
    enableRegenerate?: boolean;
    enableThreadSelection?: boolean;
    enableCopy?: boolean;
    manageRefsSidebar?: boolean;
    editingMessageId?: string | number | null;
    editDraft?: string;
    savingEdit?: boolean;
  }>(),
  {
    isDark: false,
    variant: "main",
    enableEdit: false,
    enableRegenerate: false,
    enableThreadSelection: false,
    enableCopy: true,
    manageRefsSidebar: true,
    editingMessageId: null,
    editDraft: "",
    savingEdit: false,
  },
);

const emit = defineEmits<{
  configureModels: [];
  "update:editDraft": [value: string];
  openEdit: [message: ChatRecord];
  cancelEdit: [];
  saveEdit: [];
  regenerate: [message: ChatRecord];
  regenerateWithModel: [
    message: ChatRecord,
    selection: RegenerateModelSelection,
  ];
  selectBotText: [event: MouseEvent, message: ChatRecord];
  openThread: [thread: ChatThread];
  openRefs: [refs: unknown];
  buttonClick: [payload: { message: ChatRecord; callbackData: string }];
}>();

registerChatMarkdownComponents();

const { t } = useI18n();
const { tm } = useModuleI18n("features/chat");
const customMarkdownTags = CHAT_MARKDOWN_CUSTOM_TAGS;
const downloadingFiles = ref(new Set<string>());
const imagePreview = reactive({ visible: false, url: "" });
const refsSidebarOpen = ref(false);
const selectedRefs = ref<Record<string, unknown> | null>(null);
const listRoot = ref<HTMLElement | null>(null);
const avatarSize = computed(() => (props.variant === "thread" ? 36 : 56));

function isUserMessage(message: ChatRecord) {
  return messageContent(message).type === "user";
}

function messageContent(message: ChatRecord): ChatContent {
  return message.content || { type: "bot", message: [] };
}

function messageParts(message: ChatRecord): MessagePart[] {
  const parts = messageContent(message).message;
  if (Array.isArray(parts)) return parts;
  if (typeof parts === "string") return [{ type: "plain", text: parts }];
  return [];
}

function isAttachmentPart(part: MessagePart) {
  return ["image", "record", "video", "file"].includes(part.type);
}

function userAttachmentParts(message: ChatRecord) {
  if (!isUserMessage(message)) return [];
  return messageParts(message).filter(isAttachmentPart);
}

function hasImageOnlyAttachments(message: ChatRecord) {
  const attachments = userAttachmentParts(message);
  return (
    attachments.length > 0 && attachments.every((part) => part.type === "image")
  );
}

function bubbleParts(message: ChatRecord) {
  if (!isUserMessage(message))
    return displayMessageParts(messageContent(message));
  return messageParts(message).filter((part) => !isAttachmentPart(part));
}

function shouldShowMessageBubble(message: ChatRecord) {
  return (
    !isUserMessage(message) ||
    isEditingMessage(message) ||
    messageContent(message).isLoading ||
    bubbleParts(message).length > 0
  );
}

function isMessageStreaming(message: ChatRecord, messageIndex: number) {
  return props.isMessageStreaming?.(message, messageIndex) ?? false;
}

function isEditingMessage(message: ChatRecord) {
  return (
    props.editingMessageId != null &&
    message.id != null &&
    String(props.editingMessageId) === String(message.id)
  );
}

function canEditMessage(message: ChatRecord, _messageIndex: number) {
  return (
    props.enableEdit &&
    isUserMessage(message) &&
    Boolean(message.turn_id) &&
    message.id != null &&
    !String(message.id).startsWith("local-")
  );
}

function canRegenerateMessage(message: ChatRecord, messageIndex: number) {
  return (
    props.enableRegenerate &&
    !isUserMessage(message) &&
    !isMessageStreaming(message, messageIndex) &&
    Boolean(message.turn_id)
  );
}

function showMessageMeta(message: ChatRecord, messageIndex: number) {
  return (
    !messageContent(message).isLoading &&
    !isMessageStreaming(message, messageIndex)
  );
}

function hasNonReasoningContent(message: ChatRecord) {
  return renderBlocks(message).some((block) => block.kind === "content");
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

function handleMouseUp(event: MouseEvent, message: ChatRecord) {
  if (props.enableThreadSelection && !isUserMessage(message)) {
    emit("selectBotText", event, message);
  }
}

function messageThreads(message: ChatRecord) {
  return message.threads || [];
}

function threadCountLabel(count: number) {
  return tm("thread.count", { count });
}

function threadPreview(thread: ChatThread) {
  return truncate(thread.selected_text || tm("thread.title"), 48);
}

function partUrl(part: MessagePart) {
  if (part.embedded_url) return part.embedded_url;
  if (part.embedded_file?.url) return part.embedded_file.url;
  if (part.attachment_id) {
    return fileApi.contentUrl(part.attachment_id);
  }
  const lookupFilename = part.stored_filename || part.filename;
  if (lookupFilename) {
    return fileApi.byNameUrl(lookupFilename);
  }
  return "";
}

function plainTextFromMessage(message: ChatRecord) {
  return messageParts(message)
    .filter((part) => part.type === "plain" && part.text)
    .map((part) => part.text)
    .join("\n");
}

function replyPreview(messageId?: string | number, fallback?: string) {
  if (fallback) return truncate(fallback, 80);
  const found = props.messages.find(
    (message) => String(message.id) === String(messageId),
  );
  const text = found ? plainTextFromMessage(found) : "";
  return text ? truncate(text, 80) : tm("reply.replyTo");
}

function truncate(value: string, max: number) {
  return value.length > max ? `${value.slice(0, max)}...` : value;
}

function scrollToMessage(messageId?: string | number) {
  if (!messageId) return;
  const index = props.messages.findIndex(
    (message) => String(message.id) === String(messageId),
  );
  if (index < 0) return;
  nextTick(() => {
    listRoot.value
      ?.querySelectorAll(".message-row")
      [index]?.scrollIntoView({ behavior: "smooth", block: "center" });
  });
}

function formatJson(value: unknown) {
  if (typeof value === "string") {
    const parsed = parseJsonSafe(value);
    if (parsed !== value) return JSON.stringify(parsed, null, 2);
    return value;
  }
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

function messageRefs(message: ChatRecord) {
  return resolvedMessageRefs(message).used;
}

function resolvedMessageRefs(message: ChatRecord) {
  return normalizeRefs(messageContent(message).refs);
}

function normalizeRefs(refs: unknown) {
  if (!refs) return { used: [] as Array<Record<string, unknown>> };
  const used = Array.isArray((refs as any)?.used)
    ? (refs as any).used
    : Array.isArray(refs)
    ? refs
    : [];
  return { used: normalizeRefItems(used) };
}

function normalizeRefItems(items: unknown[]) {
  return items
    .map((item: any) => ({
      index: item?.index,
      title: item?.title || item?.url || tm("refs.title"),
      url: item?.url,
      snippet: item?.snippet,
      favicon: item?.favicon,
    }))
    .filter((item) => item.url);
}

function handleOpenRefs(refs: unknown) {
  if (!props.manageRefsSidebar) {
    emit("openRefs", refs);
    return;
  }
  selectedRefs.value =
    refs && typeof refs === "object" ? (refs as Record<string, unknown>) : null;
  refsSidebarOpen.value = true;
}

function normalizeToolCall(tool: Record<string, unknown>) {
  const normalized = { ...tool };
  normalized.args = normalized.args ?? normalized.arguments ?? {};
  normalized.ts = normalized.ts ?? Date.now() / 1000;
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

async function copyMessage(message: ChatRecord) {
  const text = plainTextFromMessage(message);
  if (!text) return;
  await copyToClipboard(text);
}

async function downloadPart(part: MessagePart) {
  const key = part.attachment_id || part.stored_filename || part.filename || "";
  if (!key) return;
  downloadingFiles.value = new Set(downloadingFiles.value).add(key);
  try {
    const response = await axios.get(partUrl(part), { responseType: "blob" });
    const url = URL.createObjectURL(response.data);
    const anchor = document.createElement("a");
    anchor.href = url;
    anchor.download = part.filename || "file";
    anchor.click();
    URL.revokeObjectURL(url);
  } finally {
    const next = new Set(downloadingFiles.value);
    next.delete(key);
    downloadingFiles.value = next;
  }
}

function openImage(url: string) {
  imagePreview.url = url;
  imagePreview.visible = true;
}

function closeImage() {
  imagePreview.visible = false;
}

function formatTime(value: string) {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "";
  return date.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
}

function inputTokens(stats: any) {
  const usage = stats?.token_usage || {};
  return usage.input_other || 0;
}

function outputTokens(stats: any) {
  return stats?.token_usage?.output || 0;
}

function cachedInputTokens(stats: any) {
  return stats?.token_usage?.input_cached || 0;
}

function agentDuration(stats: any) {
  const directDuration = readPositiveNumber(stats, [
    "duration",
    "total_duration",
  ]);
  if (directDuration !== null) return formatDuration(directDuration);

  const startTime = readPositiveNumber(stats, ["start_time"]);
  const endTime = readPositiveNumber(stats, ["end_time"]);
  if (startTime === null || endTime === null || endTime < startTime) return "-";
  return formatDuration(endTime - startTime);
}

function agentTtft(stats: any) {
  const ttft = readPositiveNumber(stats, [
    "time_to_first_token",
    "ttft",
    "first_token_latency",
  ]);
  if (ttft === null) return "";
  return formatDuration(ttft);
}

function readPositiveNumber(source: any, keys: string[]) {
  for (const key of keys) {
    const value = Number(source?.[key]);
    if (Number.isFinite(value) && value > 0) return value;
  }
  return null;
}

function formatDuration(seconds: number) {
  if (seconds < 1) return `${Math.round(seconds * 1000)}ms`;
  if (seconds < 60) return `${seconds.toFixed(1)}s`;
  const minutes = Math.floor(seconds / 60);
  const restSeconds = Math.round(seconds % 60);
  return `${minutes}m ${restSeconds}s`;
}
</script>

<style lang="scss" scoped>
.chat-message-list {
  container: chat-messages / inline-size;
  --chat-border: rgba(var(--v-border-color), 0.16);
  --chat-muted: rgba(var(--v-theme-on-surface), 0.62);
  width: 100%;
  color: var(--astrbot-color-on-surface);
}

.chat-message-list.is-dark {
  --chat-border: rgba(255, 255, 255, 0.1);
}

.messages-list {
  display: flex;
  flex-direction: column;
  gap: var(--astrbot-space-5-5);
}

.message-row {
  display: flex;
  gap: var(--astrbot-space-2-5);
  max-width: 100%;
}

.message-row.from-user {
  justify-content: flex-end;
}

.message-stack {
  display: flex;
  flex-direction: column;
  max-width: min(760px, 82%);
}

.from-bot .message-stack {
  flex: 1 1 0;
  min-width: 0;
  max-width: 760px;
}

.from-user .message-stack {
  align-items: flex-end;
  max-width: 60%;
}

.sent-attachments {
  display: flex;
  max-width: 100%;
  gap: var(--astrbot-space-2-5);
  margin-bottom: var(--astrbot-space-2);
  padding: var(--astrbot-space-0-5) var(--astrbot-space-0-5) var(--astrbot-space-1);
  overflow-x: auto;
  overflow-y: hidden;
  scrollbar-width: thin;
}

.sent-attachments.has-media {
  flex-wrap: wrap;
  justify-content: flex-end;
}

.sent-attachment-card {
  --attachment-color: #607d8b;
  position: relative;
  display: inline-flex;
  flex: 0 0 auto;
  align-items: center;
  justify-content: flex-start;
  gap: var(--astrbot-space-2);
  height: 60px;
  overflow: hidden;
  border: 0;
  border-radius: var(--astrbot-radius-md);
  background: rgba(var(--v-theme-on-surface), 0.055);
  color: var(--astrbot-color-on-surface);
}

.sent-image-card {
  width: 64px;
  padding: 0;
  border: 0;
  cursor: zoom-in;
}

.sent-image-card img {
  width: 100%;
  height: 100%;
  border-radius: var(--astrbot-radius-md);
  object-fit: cover;
}

.sent-attachments.images-only {
  max-width: min(420px, 100%);
}

.sent-attachments.images-only .sent-image-card {
  width: 180px;
  height: 180px;
}

.sent-attachments.images-only .sent-image-card img {
  object-fit: cover;
  background: rgba(var(--v-theme-on-surface), 0.04);
}

.sent-file-card {
  width: 236px;
  padding: var(--astrbot-space-2) var(--astrbot-space-2-5);
  background: rgba(var(--v-theme-on-surface), 0.055);
  background: linear-gradient(
    90deg,
    color-mix(in srgb, var(--attachment-color) 14%, transparent),
    rgba(var(--v-theme-on-surface), 0.055) 62%
  );
}

.sent-attachment-icon {
  display: inline-flex;
  flex-shrink: 0;
  min-width: 36px;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 1px;
  color: var(--attachment-color);
}

.sent-file-card.sent-media-card {
  display: grid;
  align-self: flex-start;
  grid-template-columns: auto minmax(0, 1fr) auto;
  width: 320px;
  max-width: 100%;
  height: auto;
}

.sent-media-card .audio-part,
.sent-media-card .video-part {
  grid-column: 1 / -1;
  width: 100%;
  margin-top: 0;
}

.sent-attachment-icon-symbol {
  color: var(--attachment-color);
}

.sent-attachment-ext {
  max-width: 58px;
  font-size: var(--astrbot-font-size-xxs);
  font-weight: var(--astrbot-weight-bold);
  line-height: 12px;
  color: var(--attachment-color);
}

.sent-attachment-name {
  min-width: 0;
  flex: 1;
  font-size: var(--astrbot-font-size-md);
  line-height: 18px;
}

.bot-avatar {
  margin-top: var(--astrbot-space-0-5);
  color: var(--astrbot-color-primary);
  user-select: none;
}

.bot-avatar-symbol {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  font-size: 30px;
  margin-top: -2px;
  line-height: 0;
  pointer-events: none;
  user-select: none;
}

.message-bubble {
  border-radius: var(--astrbot-radius-md);
  padding: var(--astrbot-space-2-5) var(--astrbot-space-3-5);
  line-height: 1.65;
  overflow-wrap: anywhere;
}

.message-bubble.user {
  color: var(--astrbot-color-text);
  padding: var(--astrbot-space-3) var(--astrbot-space-4-5);
  font-size: 15px;
  max-width: 100%;
  border-radius: var(--astrbot-radius-xl);
  background: rgba(var(--v-theme-primary), 0.16);
}

.message-bubble.bot {
  background: transparent;
  padding-left: 0;
}

.plain-content {
  white-space: pre-wrap;
}

.inline-message-editor {
  gap: var(--astrbot-space-1-5);
  min-width: min(420px, 72vw);
}

.inline-message-editor-input {
  width: 100%;
  min-height: 0;
  max-height: 220px;
  padding: 0;
  border: 0;
  outline: 0;
  resize: vertical;
  background: transparent;
  color: inherit;
  font: inherit;
  line-height: 1.65;
  white-space: pre-wrap;
}

.inline-message-editor-actions {
  gap: var(--astrbot-space-1-5);
  margin-top: var(--astrbot-space-0-5);
}

.inline-message-editor-action {
  min-height: 34px;
  padding: 0 var(--astrbot-space-3-5);
  border-radius: 14px;
}

.chat-message-list :deep(.markdown-content p) {
  margin: 0.25rem 0;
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

.reply-quote {
  width: 100%;
  display: flex;
  align-items: center;
  gap: var(--astrbot-space-1-5);
  border: 0;
  border-left: 3px solid var(--astrbot-color-primary);
  border-radius: var(--astrbot-radius-sm);
  padding: 7px 9px;
  margin-bottom: var(--astrbot-space-2);
  background: rgba(var(--v-theme-primary), 0.08);
  color: inherit;
  cursor: pointer;
  text-align: left;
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
  max-width: min(420px, 100%);
  max-height: 360px;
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
  max-height: 360px;
  border-radius: var(--astrbot-radius-md);
}

.file-part {
  --attachment-color: #607d8b;
  display: grid;
  grid-template-columns: auto minmax(0, 1fr) auto;
  align-items: center;
  gap: var(--astrbot-space-2-5);
  width: min(420px, 100%);
  margin-top: var(--astrbot-space-2);
  padding: 9px 8px 9px 10px;
  border: 0;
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

.file-part-action {
  color: var(--astrbot-color-on-surface);
  opacity: 0.72;
}

.file-part:hover .file-part-action {
  opacity: 1;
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

.tool-call-inline-status {
  color: var(--chat-muted);
  font-size: var(--astrbot-font-size-sm);
}

.message-meta {
  display: flex;
  align-items: center;
  gap: var(--astrbot-space-0-5);
  min-height: 24px;
  color: var(--chat-muted);
  font-size: var(--astrbot-font-size-sm);
}

.message-meta-refs {
  display: flex;
  align-items: center;
}

.from-bot .message-meta :deep(> .v-btn:first-child) {
  margin-inline-start: -6px;
}

.from-bot .message-time:not(:first-child) {
  margin-inline-start: var(--astrbot-space-1-5);
}

.message-thread-meta {
  min-height: 24px;
  display: inline-flex;
  align-items: center;
  gap: var(--astrbot-space-1);
  border: 0;
  border-radius: var(--astrbot-radius-md);
  padding: 0 var(--astrbot-space-1-5);
  background: transparent;
  color: inherit;
  font: inherit;
  font-size: var(--astrbot-font-size-sm);
  line-height: 24px;
  cursor: pointer;
}

.message-thread-meta:hover {
  background: var(--astrbot-color-hover);
}

.thread-menu-item {
  max-width: min(320px, 72vw);
}

.thread-menu-title {
  max-width: 240px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: var(--astrbot-font-size-md);
}

.from-user .message-meta {
  justify-content: flex-end;
}

@media (hover: hover) and (pointer: fine) {
  .from-user .message-meta {
    opacity: 0;
    pointer-events: none;
  }

  .from-user:hover .message-meta,
  .from-user:focus-within .message-meta {
    opacity: 1;
    pointer-events: auto;
  }
}

.stats-card {
  min-width: 150px;
  padding: var(--astrbot-space-2) var(--astrbot-space-2-5);
}

.stats-row {
  display: flex;
  justify-content: space-between;
  margin-bottom: var(--astrbot-space-1);
  padding: var(--astrbot-space-0-5) 0;
  font-size: var(--astrbot-font-size-md);
  line-height: 1.35;
}

.stats-row span {
  color: var(--chat-muted);
}

.stats-row strong {
  font-size: var(--astrbot-font-size-sm);
  font-weight: var(--astrbot-weight-semibold);
}

.threaded-message-content {
  color: inherit;
}

.image-preview-overlay {
  display: flex;
  align-items: center;
  justify-content: center;
}

.preview-image {
  max-width: min(92vw, 1200px);
  max-height: 90vh;
  object-fit: contain;
  cursor: zoom-out;
}

.variant-thread .messages-list {
  gap: var(--astrbot-space-3-5);
}

.variant-thread .message-stack {
  max-width: min(300px, 86%);
}

.variant-thread .from-user .message-stack {
  max-width: 78%;
}

.variant-thread .bot-avatar-symbol {
  font-size: 24px;
}

.variant-thread .from-bot .bot-avatar {
  display: none;
}

.variant-thread .from-bot .message-stack {
  max-width: 100%;
}

.variant-thread .message-bubble {
  padding: 9px 12px;
  border-radius: 18px;
  font-size: var(--astrbot-font-size-body);
}

.variant-thread .message-bubble.user {
  border: 1px solid rgba(var(--v-theme-on-surface), 0.1);
  background: var(--astrbot-color-on-surface);
  color: var(--astrbot-color-surface);
}

.variant-thread .message-bubble.bot {
  border: 0;
  background: transparent;
  padding-left: var(--astrbot-space-3);
}

@container chat-messages (max-width: 600px) {
  .message-row.from-bot .bot-avatar {
    display: none;
  }

  .message-bubble.bot {
    padding-inline: 0;
  }
}

@media (max-width: 760px) {
  .messages-list {
    gap: var(--astrbot-space-4-5);
  }

  .message-row.from-bot {
    flex-direction: column;
    gap: var(--astrbot-space-0-5);
  }

  .message-row.from-bot .bot-avatar {
    display: none;
  }

  .message-row.from-bot .message-stack {
    max-width: 100%;
  }

  .message-stack {
    max-width: 88%;
  }

  .from-user .message-stack {
    max-width: 82%;
  }

  .sent-file-card {
    width: min(220px, calc(100vw - 28px));
    height: 58px;
  }

  .sent-image-card {
    width: 58px;
    height: 58px;
  }

  .sent-attachments.images-only .sent-image-card {
    width: min(180px, calc(100vw - 52px));
    height: min(180px, calc(100vw - 52px));
  }

  .message-bubble {
    padding: 9px 12px;
  }

  .message-bubble.user {
    padding: var(--astrbot-space-2-5) var(--astrbot-space-3-5);
  }

  .inline-message-editor {
    min-width: min(100%, calc(100vw - 36px));
  }

  .image-part img {
    max-width: min(100%, calc(100vw - 36px));
    max-height: 300px;
  }

  .video-part {
    max-height: 300px;
  }

  .variant-thread .messages-list {
    gap: var(--astrbot-space-3);
  }

  .variant-thread .message-stack,
  .variant-thread .from-bot .message-stack {
    max-width: 100%;
  }

  .variant-thread .from-user .message-stack {
    max-width: 82%;
  }

  .variant-thread .message-bubble.bot {
    padding-left: 0;
  }
}
</style>
