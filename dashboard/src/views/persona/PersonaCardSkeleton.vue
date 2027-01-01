<template>
  <div class="persona-skeleton-card" aria-hidden="true">
    <div class="sk-block persona-skeleton-name" />
    <div class="sk-block persona-skeleton-line" />
    <div class="sk-block persona-skeleton-line persona-skeleton-line--short" />
  </div>
</template>

<script setup>
// Mirrors PersonaCard (name plus a two-line prompt preview, same padding and
// border) so the grid keeps its height while the first load runs.
</script>

<style scoped>
.persona-skeleton-card {
  box-sizing: border-box;
  min-height: 83px;
  padding: 16px 12px 6px 18px;
  border: 1px solid rgba(var(--v-theme-on-surface), 0.11);
  border-radius: 12px;
  background: rgb(var(--v-theme-surface));
}

.persona-skeleton-name {
  width: 55%;
  height: 16px;
  margin-bottom: 8px;
}

.persona-skeleton-line {
  width: 100%;
  height: 13px;
  margin-bottom: 6px;
}

.persona-skeleton-line--short {
  width: 72%;
}
</style>
