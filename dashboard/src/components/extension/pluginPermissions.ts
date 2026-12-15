import { computed, shallowReactive } from "vue";
import type { PluginPermissionReview } from "@/api/generated/openapi-v1";

const reviews = shallowReactive<
  { review: PluginPermissionReview; decide: (approved: boolean) => void }[]
>([]);

export const activePluginReview = computed(() => reviews[0]);

// Batch updates can finish downloading multiple plugins at the same time.
export function confirmPluginPermissions(
  review: PluginPermissionReview,
): Promise<boolean> {
  return new Promise((resolve) => {
    const request = {
      review,
      decide(approved: boolean) {
        if (reviews[0] !== request) return;
        reviews.shift();
        resolve(approved);
      },
    };
    reviews.push(request);
  });
}
