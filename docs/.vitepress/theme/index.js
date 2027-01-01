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

// Both buttons capture the current URL and copy state for one page.
const AsideActions = defineComponent({
  name: 'AsideActions',
  setup() {
    const route = useRoute()
    return () => [
      h(CopyMarkdown, { key: 'copy:' + route.path }),
      h(ArticleShare, { key: 'share:' + route.path })
    ]
  }
})

/** @type {import('vitepress').Theme} */
export default {
  extends: DefaultTheme,
  Layout() {
    return h(Layout, null, {
      // https://vitepress.dev/guide/extending-default-theme#layout-slots
      'aside-outline-after': () => h(AsideActions),
      'not-found': () => h(NotFound)
    })
  }
}
