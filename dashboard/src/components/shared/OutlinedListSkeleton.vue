<template>
  <div
    class="outlined-list-skeleton"
    :class="{ 'outlined-list-skeleton--pending': pending }"
    aria-hidden="true"
  >
    <v-card
      v-for="n in count"
      :key="n"
      class="rounded-lg outlined-list-skeleton__row"
      variant="outlined"
      elevation="0"
    >
      <div class="outlined-list-skeleton__main">
        <div class="outlined-list-skeleton__content">
          <div class="outlined-list-skeleton__header">
            <div class="sk-block outlined-list-skeleton__emoji" />
            <div class="sk-block outlined-list-skeleton__title" />
          </div>
          <div class="sk-block outlined-list-skeleton__desc" />
          <div class="sk-block outlined-list-skeleton__meta" />
        </div>
        <div class="outlined-list-skeleton__actions">
          <div class="sk-block outlined-list-skeleton__icon" />
          <div class="sk-block outlined-list-skeleton__control" />
        </div>
      </div>
    </v-card>
  </div>
</template>

<script setup>
// Row placeholder shared by the pages that list OutlinedActionListItem: same
// padding, min height and gaps, so the list keeps its shape while loading.
defineProps({
  count: { type: Number, default: 5 },
  // Mounted before the delay elapses: keeps the layout in place without painting.
  pending: { type: Boolean, default: false },
})
</script>

<style scoped>
.outlined-list-skeleton {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.outlined-list-skeleton--pending {
  visibility: hidden;
}

.outlined-list-skeleton__row {
  background: rgb(var(--v-theme-surface));
  pointer-events: none;
}

.outlined-list-skeleton__main {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  min-height: 104px;
  padding: 16px;
}

.outlined-list-skeleton__content {
  flex: 1;
  min-width: 0;
}

.outlined-list-skeleton__header {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 10px;
}

.outlined-list-skeleton__emoji {
  flex-shrink: 0;
  width: 24px;
  height: 24px;
}

.outlined-list-skeleton__title {
  width: 220px;
  max-width: 45%;
  height: 20px;
}

.outlined-list-skeleton__desc {
  width: 72%;
  max-width: 560px;
  height: 14px;
  margin-bottom: 8px;
}

.outlined-list-skeleton__meta {
  width: 38%;
  max-width: 280px;
  height: 12px;
}

.outlined-list-skeleton__actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-shrink: 0;
}

.outlined-list-skeleton__icon {
  width: 28px;
  height: 28px;
  border-radius: 6px;
}

.outlined-list-skeleton__control {
  width: 44px;
  height: 32px;
  border-radius: 6px;
}
</style>
