<template>
  <v-card class="rounded-lg sk-card" variant="outlined" elevation="0">
    <v-card-text class="sk-content">
      <div class="sk-block sk-cover" />
      <div class="sk-info">
        <div class="sk-block sk-line sk-title" />
        <div class="sk-block sk-line sk-meta" />
        <div class="sk-block sk-line sk-desc" />
        <div class="sk-block sk-line sk-desc sk-desc--last" />
      </div>
    </v-card-text>
    <v-card-actions class="sk-actions">
      <div class="sk-block sk-chip" />
      <v-spacer />
      <div class="sk-block sk-btn" />
      <div class="sk-block sk-btn" />
    </v-card-actions>
  </v-card>
</template>

<script setup>
// Placeholder that mirrors MarketPluginCard's metrics (76px cover, three text
// rows, 32px action buttons) so the grid does not jump when the data lands.
</script>

<style scoped>
.sk-card {
  background: rgb(var(--v-theme-surface));
  pointer-events: none;
}

.sk-content {
  display: flex;
  flex-direction: row;
  gap: 12px;
  width: 100%;
  padding: 12px;
  padding-bottom: 8px;
  overflow: hidden;
}

.sk-cover {
  flex-shrink: 0;
  width: 76px;
  height: 76px;
  border-radius: 8px;
}

.sk-info {
  display: flex;
  flex-direction: column;
  flex: 1;
  min-width: 0;
}

.sk-line {
  border-radius: 4px;
}

.sk-title {
  width: 55%;
  height: 21px;
  margin-bottom: 4px;
}

.sk-meta {
  width: 40%;
  height: 20px;
  margin-bottom: 6px;
}

.sk-desc {
  width: 100%;
  height: 15px;
  margin-bottom: 2px;
}

.sk-desc--last {
  width: 65%;
  margin-bottom: 6px;
}

.sk-actions {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 0 12px 8px;
  min-height: 40px;
}

.sk-chip {
  width: 64px;
  height: 20px;
}

.sk-btn {
  width: 64px;
  height: 32px;
  border-radius: 4px;
}

.sk-block {
  position: relative;
  overflow: hidden;
  background: rgba(var(--v-theme-on-surface), 0.08);
}

.sk-block::after {
  content: "";
  position: absolute;
  inset: 0;
  transform: translateX(-100%);
  background: linear-gradient(
    90deg,
    transparent,
    rgba(var(--v-theme-on-surface), 0.07),
    transparent
  );
  animation: sk-shimmer 1.4s ease-in-out infinite;
}

@keyframes sk-shimmer {
  100% {
    transform: translateX(100%);
  }
}

@media (prefers-reduced-motion: reduce) {
  .sk-block::after {
    animation: none;
  }
}
</style>
