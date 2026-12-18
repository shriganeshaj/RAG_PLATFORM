<template>
  <div
    class="drop-zone"
    :class="{ dragover: isDragging, uploading: isUploading }"
    @dragenter.prevent="isDragging = true"
    @dragover.prevent="isDragging = true"
    @dragleave.prevent="isDragging = false"
    @drop.prevent="handleDrop"
    @click="!isUploading && $refs.fileInput.click()"
  >
    <input ref="fileInput" type="file" multiple hidden @change="handleFileInputChange" />
    <template v-if="isUploading">
      <div class="upload-spinner"></div>
      <div class="drop-label">Uploading <strong>{{ uploadingName }}</strong>…</div>
    </template>
    <template v-else>
      <div class="drop-icon"><Icon name="upload" :size="24" :stroke-width="1.6" /></div>
      <div class="drop-label">
        <strong>Click to upload</strong> or drag &amp; drop here
      </div>
      <div class="drop-sub">PDF, DOCX, XLSX, CSV, images (PNG/JPG), MD, TXT — tables and figures are extracted too</div>
    </template>
  </div>
</template>

<script setup>
import { ref } from 'vue'
import Icon from '@/components/Icon.vue'

defineProps({
  isUploading: { type: Boolean, default: false },
  uploadingName: { type: String, default: '' },
})
const emit = defineEmits(['upload'])

const isDragging = ref(false)

function handleFileInputChange(e) {
  emit('upload', Array.from(e.target.files))
  e.target.value = ''
}

function handleDrop(e) {
  isDragging.value = false
  emit('upload', Array.from(e.dataTransfer.files))
}
</script>

<style scoped>
.drop-zone {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: var(--space-2);
  padding: var(--space-6) var(--space-4);
  border: 1px dashed var(--color-border-strong);
  border-radius: var(--radius-md);
  background: var(--color-surface);
  cursor: pointer;
  text-align: center;
  transition: border-color var(--transition-base), background var(--transition-base);
  margin-bottom: var(--space-4);
}
.drop-zone:hover, .drop-zone.dragover {
  border-color: var(--color-accent);
  background: var(--color-accent-weak);
}
.drop-zone.uploading {
  cursor: default;
  border-style: solid;
  border-color: var(--color-accent);
  background: var(--color-accent-weak);
}

.drop-icon  { display: grid; place-items: center; width: 40px; height: 40px; border-radius: var(--radius-md); border: 1px solid var(--color-accent-border); background: var(--color-accent-weak); color: var(--color-accent); margin-bottom: 4px; }
.drop-label { font-size: 13px; color: var(--color-text); }
.drop-sub   { font-size: 11px; color: var(--color-text-faint); }

/* upload spinner */
.upload-spinner {
  width: 28px;
  height: 28px;
  border: 3px solid var(--color-accent-soft);
  border-top-color: var(--color-accent);
  border-radius: 50%;
  animation: spin 0.8s linear infinite;
  margin-bottom: 4px;
}
@keyframes spin { to { transform: rotate(360deg); } }
</style>
