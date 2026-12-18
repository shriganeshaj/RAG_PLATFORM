<template>
  <div class="page">
    <div class="page-header">
      <div>
        <div class="page-eyebrow mono">GATE · POLICY</div>
        <h1 class="page-title">MCP Gate</h1>
        <p class="page-sub text-muted">The thresholds below decide whether a response reaches the user or gets blocked.</p>
      </div>
    </div>

    <div class="layout">
      <div class="panel config-panel">
        <div class="panel-header">
          <h2 class="panel-title"><Icon name="sliders" :size="14" :stroke-width="1.5" class="section-icon" />Thresholds</h2>
        </div>

        <div class="threshold-row">
          <div class="threshold-info">
            <div class="threshold-name">Context precision minimum</div>
            <div class="threshold-desc text-muted">Fraction of retrieved chunks that must be relevant.</div>
          </div>
          <div class="threshold-control">
            <input type="range" min="0" max="1" step="0.05" v-model.number="thresholds.context_precision_min" />
            <span class="threshold-value mono">{{ thresholds.context_precision_min.toFixed(2) }}</span>
          </div>
        </div>

        <div class="threshold-row">
          <div class="threshold-info">
            <div class="threshold-name">Faithfulness minimum</div>
            <div class="threshold-desc text-muted">Fraction of answer claims that must be grounded in context.</div>
          </div>
          <div class="threshold-control">
            <input type="range" min="0" max="1" step="0.05" v-model.number="thresholds.faithfulness_min" />
            <span class="threshold-value mono">{{ thresholds.faithfulness_min.toFixed(2) }}</span>
          </div>
        </div>

        <div class="save-row">
          <button class="save-btn" @click="save" :disabled="saving">{{ saving ? 'Saving…' : 'Save thresholds' }}</button>
          <span v-if="saved" class="saved-text"><Icon name="check" :size="14" /> Saved</span>
        </div>

        <div class="fallback-box">
          <div class="fallback-label">Fallback message</div>
          <p class="fallback-text">"I'm not confident about the retrieved information. Please refine your query."</p>
        </div>
      </div>

      <div class="panel stats-panel">
        <div class="panel-header">
          <h2 class="panel-title"><Icon name="shield" :size="14" :stroke-width="1.5" class="section-icon" />Decision log</h2>
          <span class="stats-scope mono">SESSION</span>
        </div>
        <div class="stat-rows">
          <div class="stat-row">
            <span class="stat-key">Total decisions</span>
            <span class="stat-val mono">{{ stats.total }}</span>
          </div>
          <div class="stat-row">
            <span class="stat-key">Allowed</span>
            <span class="stat-val mono stat-allow">{{ stats.allowed }}</span>
          </div>
          <div class="stat-row">
            <span class="stat-key">Blocked</span>
            <span class="stat-val mono stat-block">{{ stats.blocked }}</span>
          </div>
          <div class="stat-row">
            <span class="stat-key">Block rate</span>
            <span class="stat-val mono">{{ (stats.block_rate * 100).toFixed(1) }}%</span>
          </div>
        </div>
        <div class="rate-bar">
          <div class="progress-bar">
            <div
              class="progress-bar-fill"
              :class="stats.block_rate > 0.35 ? 'critical' : stats.block_rate > 0.2 ? 'warning' : ''"
              :style="{ width: Math.min(100, stats.block_rate * 100) + '%' }"
            ></div>
          </div>
          <span class="rate-caption">Block rate vs. total</span>
        </div>
      </div>
    </div>

    <GuardrailsPanel />
  </div>
</template>

<script setup>
import { ref, onMounted } from 'vue'
import api from '@/api/client'
import Icon from '@/components/Icon.vue'
import GuardrailsPanel from '@/features/mcp/components/GuardrailsPanel.vue'

const thresholds = ref({ context_precision_min: 0.5, faithfulness_min: 0.6 })
const stats = ref({ total: 0, allowed: 0, blocked: 0, block_rate: 0 })
const saving = ref(false)
const saved = ref(false)

async function load() {
  thresholds.value = await api.getThresholds()
  stats.value = await api.getMcpStats()
}

async function save() {
  saving.value = true
  saved.value = false
  try {
    thresholds.value = await api.updateThresholds(thresholds.value)
    saved.value = true
    setTimeout(() => (saved.value = false), 2000)
  } finally {
    saving.value = false
  }
}

onMounted(load)
</script>

<style scoped>
.page {
  padding: var(--space-7) var(--space-7);
  max-width: 1180px;
}

.page-header {
  margin-bottom: var(--space-6);
}

.page-eyebrow {
  font-size: 10px;
  font-weight: 600;
  letter-spacing: 0.14em;
  color: var(--color-text-faint);
  margin-bottom: 6px;
}

.page-title {
  font-size: 24px;
  font-weight: 600;
  line-height: 1.2;
  margin: 0 0 var(--space-1) 0;
}

.page-sub {
  font-size: 13px;
  margin: 0;
}

.layout {
  display: grid;
  grid-template-columns: 1fr 320px;
  gap: var(--space-4);
  align-items: start;
}

.config-panel,
.stats-panel {
  padding: var(--space-4);
}

.panel-title {
  display: flex;
  align-items: center;
  gap: 8px;
}
.section-icon { color: var(--color-accent); }

.stats-scope {
  font-size: 9.5px;
  font-weight: 600;
  letter-spacing: 0.1em;
  color: var(--color-text-faint);
}

.threshold-row {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: var(--space-5);
  padding-bottom: var(--space-4);
  margin-bottom: var(--space-4);
  border-bottom: 1px solid var(--color-border-subtle);
}

.threshold-name {
  font-weight: 600;
  font-size: 13px;
  margin-bottom: var(--space-1);
}

.threshold-desc {
  font-size: 12px;
}

.threshold-control {
  display: flex;
  align-items: center;
  gap: var(--space-3);
  flex-shrink: 0;
}

.threshold-control input[type='range'] {
  width: 160px;
  accent-color: var(--color-accent);
}

/* The armed threshold is a set-point readout — bold neutral mono, tabular. */
.threshold-value {
  width: 42px;
  text-align: right;
  font-size: 15px;
  font-weight: 700;
  color: var(--color-data);
  font-feature-settings: 'tnum' 1;
}

.save-row {
  display: flex;
  align-items: center;
  gap: var(--space-3);
  margin-bottom: var(--space-4);
}

.save-btn {
  background: var(--gradient-accent);
  box-shadow: var(--shadow-accent);
  color: var(--color-accent-contrast);
  border: none;
  padding: 9px var(--space-4);
  border-radius: var(--radius-md);
  font-weight: 600;
  font-size: 13px;
  cursor: pointer;
  transition: opacity var(--transition-fast);
}
.save-btn:hover:not(:disabled) { opacity: 0.88; }

.save-btn:disabled {
  opacity: 0.4;
  cursor: not-allowed;
}

.saved-text {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  color: var(--color-allow);
  font-size: 11px;
  font-weight: 700;
  letter-spacing: 0.06em;
  text-transform: uppercase;
}

.fallback-box {
  background: var(--color-surface-sunken);
  border: 1px solid var(--color-border-subtle);
  border-left: 2px solid var(--color-warn);
  border-radius: var(--radius-sm);
  padding: var(--space-3);
}
.fallback-label {
  font-size: 10px;
  font-weight: 600;
  letter-spacing: 0.1em;
  text-transform: uppercase;
  color: var(--color-text-muted);
  margin-bottom: var(--space-2);
}
.fallback-text {
  font-family: var(--font-mono);
  font-size: 12px;
  line-height: 1.6;
  color: var(--color-text-muted);
  margin: 0;
}

.stat-rows {
  display: flex;
  flex-direction: column;
}

.stat-row {
  display: flex;
  justify-content: space-between;
  align-items: center;
  padding: var(--space-2) 0;
  border-bottom: 1px solid var(--color-border-subtle);
}
.stat-row:last-child { border-bottom: none; }

.stat-key {
  font-size: 10.5px;
  font-weight: 600;
  letter-spacing: 0.06em;
  text-transform: uppercase;
  color: var(--color-text-muted);
}

.stat-val {
  font-size: 16px;
  font-weight: 700;
  color: var(--color-data);
  font-feature-settings: 'tnum' 1;
  line-height: 1;
}

.stat-allow {
  color: var(--color-allow);
}

.stat-block {
  color: var(--color-block);
}

.rate-bar {
  margin-top: var(--space-4);
  padding-top: var(--space-3);
  border-top: 1px solid var(--color-border-subtle);
}
.rate-caption {
  display: block;
  margin-top: 6px;
  font-size: 9.5px;
  font-weight: 600;
  letter-spacing: 0.08em;
  text-transform: uppercase;
  color: var(--color-text-faint);
}
</style>
