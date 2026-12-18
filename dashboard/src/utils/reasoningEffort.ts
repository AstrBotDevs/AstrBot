import geminiThinkingLevels from "./geminiThinkingLevels.json";
import type { ProviderModelMetadata } from "./providerMetadata";

export function geminiReasoningLevels(
  modelId: string,
  surface: "chat" | "config",
): string[] {
  const model = modelId.slice(modelId.lastIndexOf("/") + 1).trim().toLowerCase();
  const isGemini4 = model.startsWith("gemini-4") || model === "gemini-helium";
  if (!isGemini4 && !/^gemini-3(?:[.-]|$)/.test(model)) return [];

  const { models, fallback } = geminiThinkingLevels[isGemini4 ? "gemini-4" : "gemini-3"];
  const match = Object.entries(models).find(
    ([id]) => model === id || model.startsWith(`${id}-`),
  );
  if (match) return match[1];
  // Chat offers xhigh only for Gemini 4 models known to support it.
  return surface === "chat" && isGemini4
    ? fallback.filter(level => level !== "xhigh")
    : fallback;
}

// Ordered reasoning effort spectrum (weakest to strongest).
export const REASONING_EFFORT_LEVELS = [
  "none",
  "minimal",
  "low",
  "medium",
  "high",
  "xhigh",
  "max",
] as const;
export type ReasoningEffort = (typeof REASONING_EFFORT_LEVELS)[number];

/** Return the menu options and the active preference for this model. */
export function resolveReasoningEffort(
  provider: {
    type?: string;
    model?: string;
    provider?: string;
    ollama_disable_thinking?: boolean | string;
  } | null | undefined,
  metadata: ProviderModelMetadata | null | undefined,
  manual?: string | null,
): { levels: ReasoningEffort[]; effort: ReasoningEffort | null } {
  if (!provider) return { levels: [], effort: null };

  if (provider.provider === "ollama") {
    const disabled = provider.ollama_disable_thinking;
    const thinkingDisabled = typeof disabled === "string"
      ? ["1", "true", "yes", "on"].includes(disabled.trim().toLowerCase())
      : disabled;
    if (thinkingDisabled) {
      return { levels: [], effort: null };
    }
  }

  let supported = metadata?.reasoning_efforts ?? [];
  if (provider.type === "googlegenai_chat_completion") {
    supported = geminiReasoningLevels(provider.model ?? "", "chat");
  }
  const offValue = metadata?.reasoning_off_value;
  if (offValue) {
    supported = supported.map((value) => value === offValue ? "none" : value);
  }
  const levels = REASONING_EFFORT_LEVELS.filter((level) =>
    supported.includes(level),
  );
  return { levels, effort: levels.find((level) => level === manual) ?? null };
}
