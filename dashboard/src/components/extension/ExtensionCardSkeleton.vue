<template>
  <v-card
    class="rounded-lg d-flex flex-column h-100 ext-skeleton-card"
    variant="outlined"
    elevation="0"
  >
    <v-card-text class="ext-skeleton-text">
      <div class="ext-skeleton-row">
        <div class="sk-block ext-skeleton-logo" />
        <div class="ext-skeleton-meta">
          <div class="sk-block ext-skeleton-title" />
          <div class="sk-block ext-skeleton-chip" />
          <div class="sk-block ext-skeleton-line" />
          <div class="sk-block ext-skeleton-line ext-skeleton-line--short" />
        </div>
      </div>
    </v-card-text>
    <v-card-actions class="ext-skeleton-actions">
      <div class="sk-block ext-skeleton-btn" />
      <v-spacer />
      <div class="sk-block ext-skeleton-btn" />
    </v-card-actions>
  </v-card>
</template>

<script setup>
// Mirrors ExtensionCard (64px logo, title, chip, two description lines, action
// row) so the installed grid keeps its height while loading.
</script>

<style scoped>
.ext-skeleton-card {
  pointer-events: none;
  background: rgb(var(--v-theme-surface));
}

.ext-skeleton-text {
  padding: 12px 14px 8px;
  width: 100%;
}

.ext-skeleton-row {
  display: flex;
  align-items: flex-start;
  gap: 14px;
}

.ext-skeleton-logo {
  flex-shrink: 0;
  width: 64px;
  height: 64px;
  border-radius: 10px;
}

.ext-skeleton-meta {
  flex: 1;
  min-width: 0;
}

.ext-skeleton-title {
  width: 55%;
  height: 20px;
  margin-bottom: 8px;
}

.ext-skeleton-chip {
  width: 70px;
  height: 18px;
  margin-bottom: 10px;
  border-radius: 999px;
}

.ext-skeleton-line {
  width: 100%;
  height: 12px;
  margin-bottom: 5px;
}

.ext-skeleton-line--short {
  width: 65%;
}

.ext-skeleton-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  min-height: 40px;
  padding: 0 14px 10px;
}

.ext-skeleton-btn {
  width: 72px;
  height: 32px;
  border-radius: 6px;
}
</style>
