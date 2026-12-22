import McpServerSelector from '@/components/shared/McpServerSelector.vue';

export default {
  key: 'mcp',
  label: 'tabs.installedMcpServers',
  component: McpServerSelector,
  model: 'mcp',
  props: group => ({ metadata: group.items['mcp.servers'] })
};
