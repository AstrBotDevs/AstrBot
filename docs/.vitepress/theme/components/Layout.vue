<script setup>
import { useRoute } from 'vitepress'
import { computed, provide, useSlots } from 'vue'
import VPBackdrop from 'vitepress/dist/client/theme-default/components/VPBackdrop.vue'
import VPContent from 'vitepress/dist/client/theme-default/components/VPContent.vue'
import VPFooter from 'vitepress/dist/client/theme-default/components/VPFooter.vue'
import VPLocalNav from 'vitepress/dist/client/theme-default/components/VPLocalNav.vue'
import VPNav from 'vitepress/dist/client/theme-default/components/VPNav.vue'
import VPSidebar from 'vitepress/dist/client/theme-default/components/VPSidebar.vue'
import VPSkipLink from 'vitepress/dist/client/theme-default/components/VPSkipLink.vue'
import { useData } from 'vitepress/dist/client/theme-default/composables/data'
import { layoutInfoInjectionKey, registerWatchers } from 'vitepress/dist/client/theme-default/composables/layout'
import { useNav } from 'vitepress/dist/client/theme-default/composables/nav'
import { useSidebarControl } from 'vitepress/dist/client/theme-default/composables/sidebar'
import NavigationProgress from './NavigationProgress.vue'
import SectionTabs from './SectionTabs.vue'

const {
  isOpen: isSidebarOpen,
  open: openSidebar,
  close: closeSidebar
} = useSidebarControl()

registerWatchers({ closeSidebar })

// VitePress 2 marks everything behind the open nav screen inert.
const { isScreenOpen } = useNav()

const route = useRoute()
const { frontmatter, theme } = useData()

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

provide(layoutInfoInjectionKey, { heroImageSlotExists })
</script>

<template>
  <NavigationProgress />
  <div
    v-if="frontmatter.layout !== false"
    class="Layout"
    :class="[frontmatter.pageClass, theme.gradedContainers && 'vp-graded-containers', sidebarScopeClass]"
  >
    <slot name="layout-top" />
    <VPSkipLink :inert="isScreenOpen" />
    <VPBackdrop class="backdrop" :show="isSidebarOpen" @click="closeSidebar" />
    <VPNav>
      <template #nav-bar-title-before><slot name="nav-bar-title-before" /></template>
      <template #nav-bar-title-after><slot name="nav-bar-title-after" /></template>
      <template #nav-bar-content-before><slot name="nav-bar-content-before" /></template>
      <template #nav-bar-content-after><slot name="nav-bar-content-after" /></template>
      <template #nav-screen-content-before><slot name="nav-screen-content-before" /></template>
      <template #nav-screen-content-after><slot name="nav-screen-content-after" /></template>
    </VPNav>

    <SectionTabs />

    <VPLocalNav :open="isSidebarOpen" :inert="isScreenOpen" @open-menu="openSidebar" />

    <VPSidebar :open="isSidebarOpen" :inert="isScreenOpen">
      <template #sidebar-nav-before><slot name="sidebar-nav-before" /></template>
      <template #sidebar-nav-after><slot name="sidebar-nav-after" /></template>
    </VPSidebar>

    <VPContent :inert="isScreenOpen">
      <template #page-top><slot name="page-top" /></template>
      <template #page-bottom><slot name="page-bottom" /></template>

      <template #not-found><slot name="not-found" /></template>
      <template #home-hero-before><slot name="home-hero-before" /></template>
      <template #home-hero-info-before><slot name="home-hero-info-before" /></template>
      <template #home-hero-info><slot name="home-hero-info" /></template>
      <template #home-hero-info-after><slot name="home-hero-info-after" /></template>
      <template #home-hero-actions-before-actions><slot name="home-hero-actions-before-actions" /></template>
      <template #home-hero-actions-after><slot name="home-hero-actions-after" /></template>
      <template #home-hero-image><slot name="home-hero-image" /></template>
      <template #home-hero-after><slot name="home-hero-after" /></template>
      <template #home-features-before><slot name="home-features-before" /></template>
      <template #home-features-after><slot name="home-features-after" /></template>

      <template #doc-footer-before><slot name="doc-footer-before" /></template>
      <template #doc-before><slot name="doc-before" /></template>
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

    <VPFooter :inert="isScreenOpen" />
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
</style>
