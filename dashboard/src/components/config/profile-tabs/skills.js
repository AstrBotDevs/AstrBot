import SkillSetSelector from '@/components/shared/SkillSetSelector.vue';

export default {
  key: 'skills',
  label: 'tabs.skills',
  component: SkillSetSelector,
  model: 'skill_set',
  props: (group, config) => ({
    metadata: group.items.skill_set,
    pluginSet: config.plugin_set,
    disabledPlugins: config.disabled_plugins
  })
};
