<template>
  <nav v-if="total > 0" class="adm-pager" aria-label="Pagination">
    <span class="adm-pager-info" aria-live="polite">{{ from }}–{{ to }} of {{ total.toLocaleString() }}</span>
    <div class="adm-pager-btns">
      <button type="button" class="adm-btn adm-btn-sm" :disabled="disabled || offset <= 0" @click="go(offset - limit)">
        Previous
      </button>
      <button type="button" class="adm-btn adm-btn-sm" :disabled="disabled || offset + limit >= total" @click="go(offset + limit)">
        Next
      </button>
    </div>
  </nav>
</template>

<script setup>
import { computed } from 'vue'

const props = defineProps({
  total: { type: Number, default: 0 },
  limit: { type: Number, required: true },
  offset: { type: Number, default: 0 },
  disabled: { type: Boolean, default: false },
})
const emit = defineEmits(['update:offset'])

const from = computed(() => (props.total ? props.offset + 1 : 0))
const to = computed(() => Math.min(props.offset + props.limit, props.total))

function go(next) {
  emit('update:offset', Math.max(0, next))
}
</script>
