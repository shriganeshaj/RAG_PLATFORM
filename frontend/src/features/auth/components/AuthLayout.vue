<template>
  <div class="au-page">
    <aside class="au-aside" aria-label="About this workspace">
      <header class="au-brand">
        <div class="au-brand-row">
          <Icon name="layers" :size="40" :stroke-width="1.5" class="au-brand-mark" />
          <span class="au-brand-name">ragspace<span class="au-brand-dot">.</span></span>
        </div>
        <p class="au-brand-tag">Your knowledge. Connected.</p>
        <span class="au-edition"><Icon name="sparkles" :size="14" /> THE KNOWLEDGE EDITION</span>
      </header>

      <div class="au-hero">
        <p class="au-eyebrow"><span class="au-eyebrow-dot" aria-hidden="true"></span> A WORKSPACE FOR YOUR KNOWLEDGE</p>
        <h2 class="au-headline">Everything you know.<br /><span class="au-headline-accent">More than you imagine.</span></h2>
        <p class="au-lede">Turn your documents into answers. Connect your knowledge and discover what comes next.</p>
      </div>

      <BrandArtwork />
    </aside>

    <main class="au-main">
      <div class="au-top-link"><slot name="top-link" /></div>
      <div class="au-mobile-brand" aria-hidden="true">
        <Icon name="layers" :size="26" :stroke-width="1.6" /> <span>ragspace<span class="au-brand-dot-dark">.</span></span>
      </div>
      <div class="au-formcol"><slot /></div>
    </main>
  </div>
</template>

<script setup>
import '@/features/auth/auth.css'
import Icon from '@/components/Icon.vue'
import BrandArtwork from './BrandArtwork.vue'
</script>
