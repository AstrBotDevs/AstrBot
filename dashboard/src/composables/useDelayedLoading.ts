import { getCurrentScope, onScopeDispose, ref, watch } from "vue";
import type { Ref } from "vue";

/**
 * Delays a loading flag so placeholders only appear for genuinely slow loads.
 *
 * A load that finishes before `delay` never flips the flag, so fast pages do not
 * flash a skeleton. A load that is still running after `delay` flips it, and it
 * flips back as soon as the source flag drops.
 *
 * Args:
 *   loading: Source flag, usually a `computed` covering the first paint only.
 *   delay: Milliseconds the source must stay true before the result flips.
 *
 * Returns:
 *   A ref that is true only while a slow load is still in flight.
 */
export function useDelayedLoading(loading: Ref<boolean>, delay = 150) {
  const visible = ref(false);
  let timer: ReturnType<typeof setTimeout> | null = null;

  const clearTimer = () => {
    if (timer !== null) {
      clearTimeout(timer);
      timer = null;
    }
  };

  watch(
    loading,
    (isLoading) => {
      clearTimer();
      if (!isLoading) {
        visible.value = false;
        return;
      }
      timer = setTimeout(() => {
        timer = null;
        if (loading.value) {
          visible.value = true;
        }
      }, delay);
    },
    { immediate: true },
  );

  // Do not leave a pending timer behind when the owning component unmounts.
  if (getCurrentScope()) {
    onScopeDispose(clearTimer);
  }

  return visible;
}
