<template>
  <table class="doc-table">
    <thead>
      <tr>
        <th>Filename</th>
        <th>Status</th>
        <th>Pages</th>
        <th>Chunks</th>
        <th>Extracted</th>
        <th></th>
      </tr>
    </thead>
    <tbody>
      <tr v-for="d in documents" :key="d.id">
        <td class="filename-cell">
          <Icon :name="fileIcon(d.filename)" :size="16" class="file-icon" />
          <span class="filename-text">{{ d.filename }}</span>
        </td>
        <td>
          <span class="badge-base" :class="statusBadge(d.status)">
            <span class="status-marker" :class="{ pulsing: d.status === 'processing' }"></span>{{ d.status }}
          </span>
          <!-- Which stage, not just "processing": a figure-heavy PDF
               spends minutes describing images, and without this the row
               is indistinguishable from a hang. -->
          <span v-if="progressFor(d.id)" class="stage-inline">
            <span class="stage-name">{{ progressFor(d.id).stage }}</span>
            <span v-if="progressFor(d.id).total" class="stage-count mono">
              {{ progressFor(d.id).current }}/{{ progressFor(d.id).total }}
            </span>
          </span>
          <span v-if="d.error" class="error-text mono" :title="d.error"> {{ d.error.slice(0, 60) }}</span>
        </td>
        <td class="readout">{{ d.page_count ?? '—' }}</td>
        <td class="readout">{{ d.chunk_count ?? '—' }}</td>
        <!-- Per-modality inventory: the direct answer to "did my
             tables and figures actually get indexed?" -->
        <td class="modality-cell">
          <template v-if="d.status === 'ready'">
            <span class="modality-tag" title="Text passages indexed">
              <Icon name="file" :size="11" /> {{ d.text_count ?? 0 }}
            </span>
            <span
              class="modality-tag"
              :class="{ 'tag-active': d.table_count > 0 }"
              title="Tables extracted and indexed"
            >
              <Icon name="layers" :size="11" /> {{ d.table_count ?? 0 }}
            </span>
            <span
              class="modality-tag"
              :class="{ 'tag-active': d.image_count > 0 }"
              title="Figures extracted, described by the vision model, and indexed"
            >
              <Icon name="file" :size="11" /> {{ d.image_count ?? 0 }}
            </span>
          </template>
          <span v-else class="readout">—</span>
        </td>
        <td class="action-cell">
          <IconButton
            class="danger"
            title="Delete document"
            :disabled="deletingDocId === d.id"
            @click="emit('delete', d)"
          ><Icon name="trash" :size="15" /></IconButton>
        </td>
      </tr>
    </tbody>
  </table>
</template>

<script setup>
import Icon from '@/components/Icon.vue'
import IconButton from '@/features/collections/components/IconButton.vue'

defineProps({
  documents: { type: Array, required: true },
  deletingDocId: { type: String, default: '' },
  // (documentId) => running ingestion job for that document, or null
  progressFor: { type: Function, required: true },
})
const emit = defineEmits(['delete'])

// Ingestion state maps onto the shared operational badge vocabulary.
function statusBadge(status) {
  if (status === 'ready') return 'badge-nominal'
  if (status === 'processing') return 'badge-warning'
  if (status === 'failed') return 'badge-critical'
  return 'badge-standby'
}

// ── File icon by extension ─────────────────────────────────────────────────
const IMAGE_EXTS = ['png', 'jpg', 'jpeg', 'gif', 'webp', 'bmp', 'tif', 'tiff']
const SHEET_EXTS = ['xlsx', 'xlsm', 'csv']

function fileIcon(name = '') {
  const ext = name.split('.').pop().toLowerCase()
  if (IMAGE_EXTS.includes(ext)) return 'display'
  if (SHEET_EXTS.includes(ext)) return 'layers'
  return ['pdf', 'docx', 'doc'].includes(ext) ? 'fileText' : 'file'
}
</script>

<style scoped>
.doc-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 13px;
  background: var(--color-surface);
  border: 1px solid var(--color-border);
  border-radius: var(--radius-md);
  overflow: hidden;
}
.doc-table th {
  text-align: left;
  color: var(--color-text-muted);
  font-size: 10px;
  letter-spacing: 0.08em;
  text-transform: uppercase;
  font-weight: 600;
  padding: var(--space-2) var(--space-4);
  background: var(--color-surface-sunken);
  border-bottom: 1px solid var(--color-border);
}
.doc-table td {
  padding: var(--space-2) var(--space-4);
  border-bottom: 1px solid var(--color-border-subtle);
}
.doc-table tbody tr:last-child td { border-bottom: none; }
.doc-table tbody tr:hover { background: var(--color-surface-raised); }
.filename-cell { display: flex; align-items: center; gap: 9px; }
.file-icon { color: var(--color-text-muted); }
.filename-text { overflow: hidden; text-overflow: ellipsis; }

tr:hover .icon-btn {
  opacity: 1;
}

/* ── Action cell in doc table ────────────────────────────────────────────── */
.action-cell {
  width: 40px;
  text-align: right;
}

/* Counts are telemetry — monospace, tabular, bold neutral text. Weight and
   the numeral font carry the "this is data" signal; color stays reserved
   for allow/warn/block state, not decoration. */
.readout {
  font-family: var(--font-mono);
  font-size: 13px;
  font-weight: 600;
  color: var(--color-data);
  font-feature-settings: 'tnum' 1;
}

/* Modality inventory — same telemetry treatment as .readout, but a zero is
   muted and a non-zero is lifted, so "this document has tables/figures in the
   index" is readable at a glance down the column. */
/* Live stage next to the status badge while a document is ingesting. */
.stage-inline { display: inline-flex; align-items: baseline; gap: 5px; margin-left: var(--space-2); }
.stage-inline .stage-name {
  font-size: 10px; font-weight: 600; letter-spacing: 0.05em;
  text-transform: uppercase; color: var(--color-accent);
}
.stage-inline .stage-count {
  font-size: 10.5px; color: var(--color-text-muted); font-feature-settings: 'tnum' 1;
}

.modality-cell { display: flex; align-items: center; gap: var(--space-2); }
.modality-tag {
  display: inline-flex;
  align-items: center;
  gap: 3px;
  font-family: var(--font-mono);
  font-size: 11.5px;
  font-weight: 600;
  color: var(--color-text-faint);
  font-feature-settings: 'tnum' 1;
}
.modality-tag.tag-active { color: var(--color-accent); }

.status-marker { width: 5px; height: 5px; border-radius: var(--radius-full); background: currentColor; flex-shrink: 0; }
/* Ingestion in flight is the one thing on this page worth animating. */
.status-marker.pulsing { animation: pulse 1.2s ease-in-out infinite; }
@keyframes pulse { 0%, 100% { opacity: 1; } 50% { opacity: 0.25; } }

.error-text { color: var(--color-block); font-size: 11.5px; }
</style>
