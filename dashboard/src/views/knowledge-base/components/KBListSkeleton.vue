<template>
  <div
    class="kb-skeleton"
    :class="{ 'kb-skeleton--pending': pending }"
    aria-hidden="true"
  >
    <v-card
      v-for="n in 5"
      :key="n"
      class="rounded-lg sk-row"
      variant="outlined"
      elevation="0"
    >
      <div class="sk-row__main">
        <div class="sk-row__content">
          <div class="sk-row__header">
            <div class="sk-block sk-emoji" />
            <div class="sk-block sk-title" />
          </div>
          <div class="sk-block sk-desc" />
        </div>
        <div class="sk-block sk-action" />
      </div>
    </v-card>
  </div>
</template>

<script setup>
// Mirrors OutlinedActionListItem plus the KB row content (emoji, title,
// description, trailing action) so the page keeps its height while loading.
defineProps({
  // Mounted but not shown yet: keeps the layout in place during the delay
  // window so the empty state cannot flash before the placeholder appears.
  pending: { type: Boolean, default: false },
})
</script>

<style scoped>
.kb-skeleton {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.kb-skeleton--pending {
  visibility: hidden;
}

.sk-row {
  background: rgb(var(--v-theme-surface));
  pointer-events: none;
}

.sk-row__main {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  min-height: 104px;
  padding: 16px;
}

.sk-row__content {
  flex: 1;
  min-width: 0;
}

.sk-row__header {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 10px;
}

.sk-emoji {
  flex-shrink: 0;
  width: 24px;
  height: 24px;
}

.sk-title {
  width: 220px;
  max-width: 45%;
  height: 20px;
}

.sk-desc {
  width: 72%;
  max-width: 560px;
  height: 14px;
}

.sk-action {
  flex-shrink: 0;
  width: 88px;
  height: 32px;
}
</style>
