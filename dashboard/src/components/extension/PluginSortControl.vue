<script setup>
const props = defineProps({
  modelValue: {
    type: String,
    required: true,
  },
  items: {
    type: Array,
    required: true,
  },
  label: {
    type: String,
    required: true,
  },
  order: {
    type: String,
    default: "desc",
  },
  ascendingLabel: {
    type: String,
    default: "Ascending",
  },
  descendingLabel: {
    type: String,
    default: "Descending",
  },
  showOrder: {
    type: Boolean,
    default: false,
  },
});

const emit = defineEmits(["update:modelValue", "update:order"]);

const updateSortBy = (value) => {
  emit("update:modelValue", value);
};

const toggleOrder = () => {
  emit("update:order", props.order === "desc" ? "asc" : "desc");
};
</script>

<template>
  <div class="plugin-sort-control">
    <v-select
      :model-value="modelValue"
      :items="items"
      density="compact"
      variant="outlined"
      hide-details
      :label="label"
      class="plugin-sort-control__select"
      @update:model-value="updateSortBy"
    >
      <template #prepend-inner>
        <v-icon size="small">mdi-sort</v-icon>
      </template>
    </v-select>

    <!-- The control keeps the full panel width; the toggle takes its own space
         from the select only while it is shown. -->
    <v-btn
      v-if="showOrder"
      icon
      variant="text"
      density="compact"
      class="plugin-sort-control__order"
      :aria-label="order === 'desc' ? descendingLabel : ascendingLabel"
      @click="toggleOrder"
    >
      <v-icon>{{
        order === "desc" ? "mdi-arrow-down-thin" : "mdi-arrow-up-thin"
      }}</v-icon>
      <v-tooltip activator="parent" location="top">
        {{ order === "desc" ? descendingLabel : ascendingLabel }}
      </v-tooltip>
    </v-btn>
  </div>
</template>

<style scoped>
.plugin-sort-control {
  display: flex;
  align-items: center;
  gap: 8px;
  width: 100%;
}

/* Full width on its own; gives up exactly the toggle's width when it appears. */
.plugin-sort-control__select {
  flex: 1 1 auto;
  min-width: 0;
}

/* Same button as upstream; only its placement inside the panel changed. */
.plugin-sort-control__order {
  flex: 0 0 auto;
}

.plugin-sort-control__select :deep(.v-field__input),
.plugin-sort-control__select :deep(.v-field-label),
.plugin-sort-control__select :deep(.v-select__selection-text),
.plugin-sort-control__select :deep(.v-field__prepend-inner) {
  font-size: 0.875rem;
}
</style>
