import { defineStore } from 'pinia';
import { computed, shallowRef } from 'vue';
import type { RouteLocationNormalized } from 'vue-router';

export const useRouterLoadingStore = defineStore('routerLoading', () => {
  const pending = shallowRef<RouteLocationNormalized>();
  const isLoading = computed(() => pending.value !== undefined);

  function start(to: RouteLocationNormalized) {
    pending.value = to;
  }

  function finish(to?: RouteLocationNormalized) {
    // Ignore failures from an earlier route while its replacement is loading.
    if (!to || pending.value === to) pending.value = undefined;
  }

  return { isLoading, start, finish };
});
