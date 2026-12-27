// The two guide trees share topic slugs. VitePress uses the same sidebar
// for its navigation, active links and previous/next buttons.
export function pluginSidebar(sidebar, mode) {
  if (mode === 'sdk') return sidebar

  return sidebar.map(section => {
    if (!section.base?.endsWith('/dev')) return section
    const items = section.items.flatMap(group => {
      if (!group.base?.endsWith('/dev/sdk')) return [group]
      const legacy = { ...group, base: group.base.replace(/sdk$/, 'star') }
      if (mode === 'star') return [legacy]
      // Include both link sets in llms.txt, independently of browser preferences.
      return [
        { ...group, text: group.text + ' · SDK' },
        { ...legacy, text: group.text + ' · In-Process' }
      ]
    })
    return { ...section, items }
  })
}
