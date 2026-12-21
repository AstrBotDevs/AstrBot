<template>
  <div class="persona-page">
    <v-container fluid class="pa-0">
      <PersonaManager />
    </v-container>
  </div>
</template>

<script>
import { PersonaManager } from "@/views/persona";

export default {
  name: "PersonaPage",
  components: {
    PersonaManager,
  },
};
</script>

<style lang="scss" scoped>
.persona-page {
  margin: 0 auto;
  max-width: 1200px;
  padding: var(--astrbot-space-6);
  width: 100%;
}

@media (max-width: 768px) {
  .persona-page {
    padding: var(--astrbot-space-4);
  }
}
</style>
