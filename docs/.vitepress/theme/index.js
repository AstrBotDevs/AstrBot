// https://vitepress.dev/guide/custom-theme
import { defineComponent, h } from 'vue'
import { useRoute } from 'vitepress'
import DefaultTheme from 'vitepress/theme'
import './styles/style.css'
import './styles/markdown.css'
import './styles/custom-block.css'
import './styles/font.css'
import Layout from './components/Layout.vue'
import ArticleShare from './components/ArticleShare.vue'
import CopyMarkdown from './components/CopyMarkdown.vue'
import NotFound from './components/NotFound.vue'

// Remount on route change so the composable refreshes the current page's .md URL.
const AsideCopyMarkdown = defineComponent({
  name: 'AsideCopyMarkdown',
  setup() {
    const route = useRoute()
    return () => h(CopyMarkdown, { key: route.path })
  }
})

/** @type {import('vitepress').Theme} */
export default {
  extends: DefaultTheme,
  Layout() {
    return h(Layout, null, {
      // https://vitepress.dev/guide/extending-default-theme#layout-slots
      'aside-outline-after': () => [h(AsideCopyMarkdown), h(ArticleShare)],
      'not-found': () => h(NotFound)
    })
  }
}
