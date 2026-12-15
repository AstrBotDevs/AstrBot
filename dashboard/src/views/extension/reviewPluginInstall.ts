import { pluginApi } from "@/api/v1";
import type { PluginPermissionReview } from "@/api/generated/openapi-v1";
import { confirmPluginPermissions } from "@/components/extension/pluginPermissions";

export async function decidePluginReview(review: PluginPermissionReview) {
  const approved = await confirmPluginPermissions(review);
  const response = await pluginApi.decideInstall(review.token, approved);
  return approved ? response : null;
}

export async function reviewPluginInstall(
  response: Awaited<ReturnType<typeof pluginApi.installGithub>>,
) {
  const review = response.data.data?.permission_review;
  return review
    ? decidePluginReview(review as PluginPermissionReview)
    : response;
}
