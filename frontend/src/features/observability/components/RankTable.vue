<template>
  <DataTable>
    <tbody>
      <template v-if="rows.length">
        <tr v-for="(r, i) in rows" :key="i">
          <td><button class="btn-link" @click="emit('select', r)">{{ r.email || r.user_id }}</button></td>
          <td class="num">{{ r[valueKey] }}</td>
        </tr>
      </template>
      <tr v-else><td class="empty" colspan="2">No activity yet.</td></tr>
    </tbody>
  </DataTable>
</template>

<script setup>
import DataTable from './DataTable.vue'

defineProps({
  rows: { type: Array, default: () => [] },
  valueKey: { type: String, required: true },
})
const emit = defineEmits(['select'])
</script>
