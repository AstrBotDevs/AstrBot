<template>
  <div
    class="stats-skeleton"
    :class="{ 'stats-skeleton--pending': pending }"
    aria-hidden="true"
  >
    <div class="overview-grid">
      <section v-for="n in 6" :key="`overview-${n}`" class="stat-card overview-card">
        <div class="sk-block sk-label" />
        <div class="sk-block sk-value" />
      </section>
    </div>

    <div class="section-toolbar">
      <div class="sk-block sk-title" />
      <div class="sk-block sk-switch" />
    </div>

    <div class="panel-grid">
      <section class="stat-card chart-card">
        <div class="sk-block sk-head" />
        <div class="sk-block sk-chart" />
      </section>
      <section class="stat-card list-card">
        <div class="sk-block sk-head" />
        <div v-for="n in 4" :key="`rank-${n}`" class="sk-block sk-row" />
      </section>
    </div>

    <div class="section-toolbar">
      <div class="sk-block sk-title" />
    </div>

    <div class="token-grid">
      <section class="stat-card chart-card">
        <div class="sk-block sk-head" />
        <div class="sk-block sk-chart sk-chart--tall" />
      </section>
      <section class="stat-card list-card">
        <div class="sk-block sk-head" />
        <div class="sk-block sk-total" />
        <div v-for="n in 3" :key="`model-${n}`" class="sk-block sk-row" />
      </section>
    </div>

    <section class="stat-card list-card">
      <div class="sk-block sk-head" />
      <div v-for="n in 3" :key="`session-${n}`" class="sk-block sk-row" />
    </section>
  </div>
</template>

<script setup>
// Mirrors the statistics page shell (six overview cards, two chart rows) so the
// page keeps its height while the first request is in flight.
defineProps({
  pending: { type: Boolean, default: false },
})
</script>

<style scoped>
.stats-skeleton--pending {
  visibility: hidden;
}

.overview-grid {
  display: grid;
  grid-template-columns: repeat(6, minmax(0, 1fr));
  gap: 16px;
  margin-bottom: 20px;
}

.stat-card {
  border: 0;
  border-radius: 16px;
  background: var(--stats-card);
}

.overview-card {
  padding: 20px 20px 18px;
  min-height: 106px;
}

.sk-label {
  width: 60%;
  height: 13px;
  margin-bottom: 14px;
}

.sk-value {
  width: 45%;
  height: 32px;
}

.section-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  margin-bottom: 16px;
}

.sk-title {
  width: 120px;
  height: 20px;
}

.sk-switch {
  width: 180px;
  height: 36px;
  border-radius: 999px;
}

.panel-grid,
.token-grid {
  display: grid;
  grid-template-columns: 1.6fr 0.9fr;
  gap: 20px;
  margin-bottom: 20px;
  align-items: stretch;
}

.chart-card,
.list-card {
  padding: 22px;
}

.sk-head {
  width: 140px;
  height: 19px;
  margin-bottom: 18px;
}

.sk-chart {
  height: 320px;
  border-radius: 12px;
}

.sk-chart--tall {
  height: 420px;
}

.sk-total {
  width: 55%;
  height: 28px;
  margin: 12px 0 18px;
}

.sk-row {
  width: 100%;
  height: 20px;
  margin-top: 14px;
}

@media (max-width: 1400px) {
  .overview-grid {
    grid-template-columns: repeat(3, minmax(0, 1fr));
  }
}

@media (max-width: 1080px) {
  .panel-grid,
  .token-grid {
    grid-template-columns: 1fr;
  }
}

@media (max-width: 900px) {
  .overview-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}

@media (max-width: 640px) {
  .overview-grid {
    grid-template-columns: 1fr;
  }
}
</style>
