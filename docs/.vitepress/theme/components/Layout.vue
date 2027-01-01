<script setup>
import { dataSymbol, useData, useRoute, useRouter } from 'vitepress'
import { computed, nextTick, onMounted, provide, ref, useSlots, watch } from 'vue'
import VPBackdrop from 'vitepress/dist/client/theme-default/components/VPBackdrop.vue'
import VPContent from 'vitepress/dist/client/theme-default/components/VPContent.vue'
import VPFooter from 'vitepress/dist/client/theme-default/components/VPFooter.vue'
import VPLocalNav from 'vitepress/dist/client/theme-default/components/VPLocalNav.vue'
import VPNav from 'vitepress/dist/client/theme-default/components/VPNav.vue'
import VPSidebar from 'vitepress/dist/client/theme-default/components/VPSidebar.vue'
import VPSkipLink from 'vitepress/dist/client/theme-default/components/VPSkipLink.vue'
import { useCloseSidebarOnEscape, useSidebar } from 'vitepress/dist/client/theme-default/composables/sidebar'
import NavigationProgress from './NavigationProgress.vue'
import SectionTabs from './SectionTabs.vue'
import PluginApiPreference from './PluginApiPreference.vue'
import { guideApi, guideBase, movedEventSections, pluginSidebar } from '../../pluginGuides.mjs'

const {
  isOpen: isSidebarOpen,
  open: openSidebar,
  close: closeSidebar
} = useSidebar()

const route = useRoute()
watch(() => route.path, closeSidebar)

useCloseSidebarOnEscape(isSidebarOpen, closeSidebar)

const data = useData()
const { frontmatter } = data
const router = useRouter()
const preferenceKey = 'astrbot:plugin-api'
const preference = ref('star')

// A shared URL always opens the requested guide. Only an explicit switch
// changes the preferred entry point for the rest of the site.
const guide = computed(() => guideApi(route.path))
const api = computed(() => guide.value || preference.value)
const showPreference = computed(() => guide.value && frontmatter.value.search !== false)
onMounted(() => {
  try {
    const saved = localStorage.getItem(preferenceKey)
    if (saved === 'star' || saved === 'sdk') preference.value = saved
  } catch {
    // Storage can be disabled. Routing still works.
  }
  if (guide.value && /\/plugin-new(?:\.html)?$/.test(route.path) &&
      ['#api-preference', '#why-sdk', '#runtime-architecture'].includes(location.hash)) {
    location.replace(`introduction.html${location.search}${location.hash}`)
    return
  }
  if (guide.value && /\/guides\/listen-message-event(?:\.html)?$/.test(route.path) && location.hash) {
    const fragment = location.hash.slice(1)
    const target = Object.keys(movedEventSections).find(key =>
      movedEventSections[key].some(anchor => encodeURIComponent(anchor) === fragment)
    )
    if (target) {
      const [page, section] = target.split('#')
      location.replace(`${page}.html${location.search}#${section}`)
    }
  }
})

provide(dataSymbol, {
  ...data,
  theme: computed(() => ({
    ...data.theme.value,
    sidebar: pluginSidebar(data.theme.value.sidebar, api.value)
  }))
})

async function selectApi(next) {
  preference.value = next
  try {
    localStorage.setItem(preferenceKey, next)
  } catch {
    // Keep the in-memory preference for this session.
  }
  if (next === guide.value) return
  const target = route.path.replace(guideBase[guide.value], guideBase[next])
  const { hash, search } = location
  // A reader scrolling through a long reference may never click an anchor.
  const section = !hash && window.scrollY > 0
    ? [...document.querySelectorAll('.vp-doc :is(h2,h3,h4)[id]')]
        .findLast(heading => heading.getBoundingClientRect().top <= data.site.value.scrollOffset)
    : null
  const top = section?.getBoundingClientRect().top
  await router.go(target + search + hash)
  await nextTick()
  if (section && guide.value === next) {
    const match = document.getElementById(section.id)
    if (match) window.scrollBy(0, match.getBoundingClientRect().top - top)
  }
  if (!hash || location.hash !== hash) return

  // Keep common sections, but don't share a fragment missing from this guide.
  try {
    if (document.getElementById(decodeURIComponent(hash.slice(1)))) return
  } catch {
    // An invalid URL escape can't identify a heading.
  }
  history.replaceState(history.state, '', location.pathname + location.search)
}

const sidebarScopeClass = computed(() => {
  const path = route.path
  const normalizedPath = path
    .replace(/\.html$/, '')
    .replace(/\/$/, '') || '/'

  if (
    normalizedPath === '/what-is-astrbot' || normalizedPath === '/community' || normalizedPath === '/faq'
    || path.startsWith('/deploy/') || path.startsWith('/others/') || path.startsWith('/ospp/')
    || normalizedPath === '/en/what-is-astrbot' || normalizedPath === '/en/community' || normalizedPath === '/en/faq'
    || path.startsWith('/en/deploy/') || path.startsWith('/en/others/') || path.startsWith('/en/ospp/')
  )
    return 'sidebar-scope-intro-deploy'

  if (path.startsWith('/platform/') || path.startsWith('/en/platform/'))
    return 'sidebar-scope-platform'

  if (path.startsWith('/providers/') || path.startsWith('/en/providers/'))
    return 'sidebar-scope-providers'

  if (path.startsWith('/use/') || path.startsWith('/en/use/'))
    return 'sidebar-scope-use'

  if (path.startsWith('/dev/') || path.startsWith('/en/dev/'))
    return 'sidebar-scope-dev'

  return ''
})

const slots = useSlots()
const heroImageSlotExists = computed(() => !!slots['home-hero-image'])

provide('hero-image-slot-exists', heroImageSlotExists)
</script>

<template>
  <NavigationProgress />
  <div
    v-if="frontmatter.layout !== false"
    class="Layout"
    :class="[frontmatter.pageClass, sidebarScopeClass]"
  >
    <slot name="layout-top" />
    <VPSkipLink />
    <VPBackdrop class="backdrop" :show="isSidebarOpen" @click="closeSidebar" />
    <VPNav>
      <template #nav-bar-title-before><slot name="nav-bar-title-before" /></template>
      <template #nav-bar-title-after><slot name="nav-bar-title-after" /></template>
      <template #nav-bar-content-before><slot name="nav-bar-content-before" /></template>
      <template #nav-bar-content-after><slot name="nav-bar-content-after" /></template>
      <template #nav-screen-content-before><slot name="nav-screen-content-before" /></template>
      <template #nav-screen-content-after><slot name="nav-screen-content-after" /></template>
    </VPNav>

    <SectionTabs :api="api" />

    <VPLocalNav :open="isSidebarOpen" @open-menu="openSidebar" />

    <VPSidebar :open="isSidebarOpen">
      <template #sidebar-nav-before>
        <PluginApiPreference v-if="showPreference" class="sidebar-api" :api="api" @select="selectApi" />
        <slot name="sidebar-nav-before" />
      </template>
      <template #sidebar-nav-after><slot name="sidebar-nav-after" /></template>
    </VPSidebar>

    <VPContent>
      <template #page-top><slot name="page-top" /></template>
      <template #page-bottom><slot name="page-bottom" /></template>

      <template #not-found><slot name="not-found" /></template>
      <template #home-hero-before><slot name="home-hero-before" /></template>
      <template #home-hero-info-before><slot name="home-hero-info-before" /></template>
      <template #home-hero-info><slot name="home-hero-info" /></template>
      <template #home-hero-info-after><slot name="home-hero-info-after" /></template>
      <template #home-hero-actions-after><slot name="home-hero-actions-after" /></template>
      <template #home-hero-image><slot name="home-hero-image" /></template>
      <template #home-hero-after><slot name="home-hero-after" /></template>
      <template #home-features-before><slot name="home-features-before" /></template>
      <template #home-features-after><slot name="home-features-after" /></template>

      <template #doc-footer-before><slot name="doc-footer-before" /></template>
      <template #doc-before>
        <PluginApiPreference v-if="showPreference" class="inline-api" :api="api" @select="selectApi" />
        <slot name="doc-before" />
      </template>
      <template #doc-after><slot name="doc-after" /></template>
      <template #doc-top><slot name="doc-top" /></template>
      <template #doc-bottom><slot name="doc-bottom" /></template>

      <template #aside-top><slot name="aside-top" /></template>
      <template #aside-bottom><slot name="aside-bottom" /></template>
      <template #aside-outline-before><slot name="aside-outline-before" /></template>
      <template #aside-outline-after><slot name="aside-outline-after" /></template>
      <template #aside-ads-before><slot name="aside-ads-before" /></template>
      <template #aside-ads-after><slot name="aside-ads-after" /></template>
    </VPContent>

    <VPFooter />
    <slot name="layout-bottom" />
  </div>
  <Content v-else />
</template>

<style scoped>
.Layout {
  display: flex;
  flex-direction: column;
  min-height: 100vh;
}
@media (min-width: 960px) {
  .inline-api { display: none; }
}

@media (max-width: 959px) {
  .sidebar-api { display: none; }
}
</style>
