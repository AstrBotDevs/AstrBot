<script setup>
import { useData, useRouter } from 'vitepress'
import { onMounted, onUnmounted, ref } from 'vue'

const router = useRouter()
const { lang } = useData()
const visible = ref(false)
const previousBeforePageLoad = router.onBeforePageLoad
const previousAfterRouteChange = router.onAfterRouteChange
const minimumVisibleTime = 180
let pendingHref
let visibleSince = 0
let dismissTimer

async function beforePageLoad(href) {
  if ((await previousBeforePageLoad?.(href)) === false)
    return false

  clearTimeout(dismissTimer)
  const destination = new URL(href, window.location.href).pathname.replace(/(\.html|\/)$/, '')
  const current = router.route.path.replace(/(\.html|\/)$/, '')

  if (destination === current) {
    pendingHref = undefined
    visible.value = false
    return
  }

  pendingHref = href
  if (!visible.value) {
    visibleSince = performance.now()
    visible.value = true
  }
}

function afterRouteChange(href) {
  if (href === pendingHref) {
    pendingHref = undefined
    const remaining = Math.max(0, minimumVisibleTime - (performance.now() - visibleSince))
    dismissTimer = setTimeout(() => {
      visible.value = false
    }, remaining)
  }
  return (previousAfterRouteChange ?? router.onAfterRouteChanged)?.(href)
}

onMounted(() => {
  router.onBeforePageLoad = beforePageLoad
  router.onAfterRouteChange = afterRouteChange
})

onUnmounted(() => {
  clearTimeout(dismissTimer)
  if (router.onBeforePageLoad === beforePageLoad)
    router.onBeforePageLoad = previousBeforePageLoad
  if (router.onAfterRouteChange === afterRouteChange)
    router.onAfterRouteChange = previousAfterRouteChange
})
</script>

<template>
  <Transition name="navigation-progress">
    <div
      v-if="visible"
      class="NavigationProgress"
      role="progressbar"
      :aria-label="lang.startsWith('zh') ? '正在加载文档' : 'Loading documentation'"
    />
  </Transition>
</template>

<style scoped>
.NavigationProgress {
  position: fixed;
  inset: 0 0 auto;
  z-index: calc(max(var(--vp-z-index-sidebar), var(--vp-z-index-layout-top)) + 1);
  height: 2px;
  overflow: hidden;
  background-color: var(--vp-c-gray-2);
  pointer-events: none;
}

.NavigationProgress::before,
.NavigationProgress::after {
  content: '';
  position: absolute;
  inset: 0;
  background-color: var(--vp-c-brand-1);
  transform-origin: left;
  animation-duration: 2s;
  animation-iteration-count: infinite;
}

.NavigationProgress::before {
  animation-name: navigation-progress-leading;
  animation-timing-function: cubic-bezier(0.2, 0.6, 0.4, 1);
}

.NavigationProgress::after {
  animation-name: navigation-progress-trailing;
  animation-timing-function: cubic-bezier(0.15, 0.4, 0.55, 1);
}

.navigation-progress-leave-active {
  transition: opacity 150ms ease;
}

.navigation-progress-leave-to {
  opacity: 0;
}

@keyframes navigation-progress-leading {
  0% {
    transform: translateX(-16%) scaleX(0.24);
  }
  24% {
    transform: translateX(8%) scaleX(0.46);
  }
  51% {
    transform: translateX(68%) scaleX(0.42);
  }
  66%,
  100% {
    transform: translateX(100%) scaleX(0.16);
  }
}

@keyframes navigation-progress-trailing {
  0%,
  38% {
    transform: translateX(-36%) scaleX(0.36);
  }
  56% {
    transform: translateX(-14%) scaleX(0.46);
  }
  72% {
    transform: translateX(25%) scaleX(0.67);
  }
  100% {
    transform: translateX(100%) scaleX(0.22);
  }
}

@media (prefers-reduced-motion: reduce) {
  .NavigationProgress::before {
    animation: none;
    transform: scaleX(0.35);
  }

  .NavigationProgress::after {
    display: none;
  }

  .navigation-progress-leave-active {
    transition: none;
  }
}
</style>
