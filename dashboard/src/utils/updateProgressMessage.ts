type MessageFields = { status: string; stage: string; message: string; error_code?: string };

export function getUpdateProgressMessage(progress: MessageFields, t: (key: string) => string): string {
  if (progress.status === "error") {
    if (progress.error_code === "cli_update_required") {
      return t("core.header.updateDialog.progress.cliUpdateRequired");
    }
    if (progress.error_code === "git_checkout_update_required") {
      return t("core.header.updateDialog.progress.gitCheckoutUpdateRequired");
    }
    return progress.message || t("core.header.updateDialog.progress.failed");
  }
  if (progress.status === "success") {
    return progress.message || t("core.header.updateDialog.progress.completed");
  }
  if (progress.stage === "dependencies") {
    return t("core.header.updateDialog.progress.dependencies");
  }
  if (progress.stage === "restart") {
    return t("core.header.updateDialog.progress.restart");
  }
  return progress.message || t("core.header.updateDialog.progress.preparing");
}
