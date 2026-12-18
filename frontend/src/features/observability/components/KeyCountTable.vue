<template>
  <DataTable>
    <tbody>
      <tr v-for="(r, i) in rows" :key="i">
        <td class="mono">{{ r.key || '—' }}</td>
        <td class="num">{{ r.count }}</td>
      </tr>
    </tbody>
  </DataTable>
</template>

<script setup>
import DataTable from './DataTable.vue'

defineProps({
  rows: { type: Array, default: () => [] },
})
</script>
