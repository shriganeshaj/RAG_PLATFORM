<template>
  <!-- The illustrated half of the sign-in pages. Decorative: hidden from assistive
       technology. The brain and the glass cube are drawn in SVG so the page needs
       no image files; if /auth/brain.png or /auth/cube.png exist in public/, they
       are used instead (a transparent PNG each) and the drawing is hidden. -->
  <div class="au-art" aria-hidden="true">
    <div class="au-cube-panel"></div>

    <div class="au-brain-wrap">
      <img v-show="brainImg" class="au-art-img" :src="BRAIN_SRC" alt="" @load="brainImg = true" @error="brainImg = false" />
      <svg v-show="!brainImg" class="au-brain" viewBox="0 0 250 270" xmlns="http://www.w3.org/2000/svg">
        <defs>
          <radialGradient id="au-glow" cx="50%" cy="45%" r="55%">
            <stop offset="0" stop-color="#7dffb0" stop-opacity="0.55" />
            <stop offset="0.6" stop-color="#2fbf72" stop-opacity="0.22" />
            <stop offset="1" stop-color="#0a3a22" stop-opacity="0" />
          </radialGradient>
          <clipPath id="au-brain-clip"><path :d="BRAIN" /></clipPath>
          <filter id="au-soft"><feGaussianBlur stdDeviation="3" /></filter>
        </defs>
        <ellipse cx="125" cy="130" rx="125" ry="130" fill="url(#au-glow)" />
        <path :d="BRAIN" fill="#0c3a24" fill-opacity="0.55" stroke="#8fffbd" stroke-opacity="0.5" stroke-width="1.2" />
        <g clip-path="url(#au-brain-clip)">
          <g stroke="#9dffc6" stroke-opacity="0.22" stroke-width="0.6">
            <line v-for="(l, i) in net.lines" :key="`l${i}`" :x1="l[0]" :y1="l[1]" :x2="l[2]" :y2="l[3]" />
          </g>
          <g fill="none" stroke="#b6ffd2" stroke-opacity="0.55" stroke-width="1.1" stroke-linecap="round">
            <path v-for="(d, i) in FOLDS" :key="`f${i}`" :d="d" />
          </g>
          <g filter="url(#au-soft)" fill="#d6ffe5" fill-opacity="0.5">
            <circle v-for="(p, i) in net.glows" :key="`g${i}`" :cx="p[0]" :cy="p[1]" r="5" />
          </g>
          <g fill="#eafff1">
            <circle v-for="(p, i) in net.points" :key="`p${i}`" :cx="p[0]" :cy="p[1]" :r="p[2]" :fill-opacity="p[3]" />
          </g>
        </g>
        <path d="M142 188c2 26 8 50 14 72" fill="none" stroke="#8fffbd" stroke-opacity="0.5" stroke-width="9" stroke-linecap="round" />
      </svg>
    </div>

    <div class="au-cube-wrap">
      <img v-show="cubeImg" class="au-art-img" :src="CUBE_SRC" alt="" @load="cubeImg = true" @error="cubeImg = false" />
      <svg v-show="!cubeImg" class="au-cube" viewBox="40 40 180 175" xmlns="http://www.w3.org/2000/svg">
        <defs>
          <linearGradient id="au-face" x1="0" y1="0" x2="1" y2="1">
            <stop offset="0" stop-color="#d6ffe5" stop-opacity="0.22" />
            <stop offset="1" stop-color="#4fd68c" stop-opacity="0.06" />
          </linearGradient>
        </defs>
        <g v-for="(c, i) in CUBES" :key="i" :transform="`translate(${c.x} ${c.y}) scale(${c.s})`" :opacity="c.o">
          <polygon points="120,50 188,90 120,130 52,90" fill="url(#au-face)" stroke="#c9ffdf" stroke-width="1.1" />
          <polygon points="52,90 120,130 120,210 52,170" fill="url(#au-face)" stroke="#c9ffdf" stroke-width="1.1" />
          <polygon points="188,90 120,130 120,210 188,170" fill="url(#au-face)" stroke="#c9ffdf" stroke-width="1.1" />
          <g stroke="#c9ffdf" stroke-opacity="0.45" stroke-width="0.7">
            <line v-for="n in 7" :key="`a${n}`" :x1="52 + n * 8.5" :y1="90 + n * 5" :x2="52 + n * 8.5" :y2="170 + n * 5" />
            <line v-for="n in 7" :key="`b${n}`" :x1="120 + n * 8.5" :y1="130 - n * 5" :x2="120 + n * 8.5" :y2="210 - n * 5" />
            <line v-for="(l, n) in TOP_GRID" :key="`t${n}`" :x1="l[0]" :y1="l[1]" :x2="l[2]" :y2="l[3]" />
          </g>
        </g>
      </svg>
    </div>

    <div class="au-float au-float-a">
      <span class="au-float-icon au-float-icon-doc"><Icon name="fileText" :size="16" /></span>
      <span class="au-float-text"><strong>A world of knowledge</strong><small>Documents, ideas &amp; discoveries</small></span>
      <Icon name="check" :size="15" class="au-float-check" :stroke-width="2.2" />
    </div>
    <div class="au-float au-float-b">
      <span class="au-float-icon au-float-icon-spark"><Icon name="sparkles" :size="18" /></span>
      <span class="au-float-text"><strong>One clear answer.</strong><small>Less searching. More knowing.</small></span>
    </div>

    <div class="au-vertical">THINKING, MADE VISIBLE</div>
    <div class="au-caption">KNOWLEDGE, REIMAGINED <Icon name="cornerDownRight" :size="13" /></div>
  </div>
</template>

<script setup>
import { reactive, ref } from 'vue'
import Icon from '@/components/Icon.vue'

// Optional artwork dropped into public/auth/. Held in variables (not literal src
// attributes) so the build does not require the files to exist.
const BRAIN_SRC = '/auth/brain.png'
const CUBE_SRC = '/auth/cube.png'
const brainImg = ref(false)
const cubeImg = ref(false)

// Side-view brain: cerebrum (with the temporal lobe bulging underneath) plus the
// small cerebellum at the back; the brainstem is drawn separately as a stroke.
const BRAIN = 'M28 118C20 70 60 26 118 22C170 18 216 44 227 90C236 124 224 152 204 165C196 171 182 170 172 175C156 183 140 178 124 188C104 200 70 192 52 170C38 156 30 138 28 118Z M168 176C192 170 222 178 224 198C226 216 200 224 182 216C166 209 158 190 168 176Z'
// Gyri and the lateral fissure, as flowing curves so the silhouette reads as a brain.
const FOLDS = [
  'M62 150C96 138 124 150 160 124',
  'M44 110C70 98 84 114 108 96C128 82 150 96 170 80',
  'M70 62C86 78 80 94 100 104',
  'M118 40C128 58 120 74 138 84C150 90 158 80 176 90',
  'M180 54C192 70 188 88 204 100',
  'M52 138C66 150 62 164 80 172',
  'M110 120C124 112 140 122 156 112C172 102 188 116 210 108',
  'M92 176C108 170 120 176 134 168',
  'M178 130C190 138 188 150 204 154',
  'M40 90C46 76 58 66 70 62',
  'M176 190C188 186 202 192 210 202',
  'M174 204C188 200 200 206 208 212',
]

// Deterministic network (seeded) so the picture is identical on every load.
function seeded(seed) {
  let s = seed
  return () => {
    s = (s * 1664525 + 1013904223) % 4294967296
    return s / 4294967296
  }
}
function buildNet() {
  const rand = seeded(7)
  const pts = Array.from({ length: 230 }, () => [20 + rand() * 220, 20 + rand() * 230])
  const lines = []
  for (let i = 0; i < pts.length; i++) {
    for (let j = i + 1; j < pts.length; j++) {
      const dx = pts[i][0] - pts[j][0]
      const dy = pts[i][1] - pts[j][1]
      if (dx * dx + dy * dy < 26 * 26) lines.push([pts[i][0], pts[i][1], pts[j][0], pts[j][1]])
    }
  }
  const points = pts.map((p) => [p[0], p[1], 0.7 + rand() * 1.5, 0.45 + rand() * 0.55])
  const glows = pts.filter((_, i) => i % 9 === 0)
  return { points, lines, glows }
}
const net = reactive(buildNet())

// Grid on the top face: lines parallel to each of its two edge directions.
const lerp = (a, b, t) => a + (b - a) * t
const TOP_GRID = Array.from({ length: 7 }, (_, i) => {
  const t = (i + 1) / 8
  return [
    [lerp(120, 52, t), lerp(50, 90, t), lerp(188, 120, t), lerp(90, 130, t)],
    [lerp(120, 188, t), lerp(50, 90, t), lerp(52, 120, t), lerp(90, 130, t)],
  ]
}).flat()

// Offset, fainter copies behind the main cube give the stacked "glass frames" look.
const CUBES = [
  { x: 22, y: -6, s: 1, o: 0.35 },
  { x: 0, y: 0, s: 1, o: 1 },
  { x: 50, y: 38, s: 0.58, o: 0.8 },
]
</script>
