import { ref } from 'vue'

// Which side panels are shown. A per-browser convenience, shared by the header button and the panels.
//
//   evidence   the right-hand Evidence panel: open or closed, like any sidebar. Open by default only on a
//              wide window (there is room beside the conversation); a narrower one starts closed and the
//              panel then opens as a drawer over the page.
//   trace      the Latest trace bar: full detail on a tall window, a slim summary on a short one.
const OPEN_KEY = 'rag_evidence_open'
const TRACE_KEY = 'rag_trace_open'

export const WIDE_WINDOW = 1500
export const TALL_WINDOW = 860

function read(key, fallback) {
  try {
    const v = localStorage.getItem(key)
    return v === null ? fallback : v === '1'
  } catch {
    return fallback
  }
}
function write(key, value) {
  try {
    localStorage.setItem(key, value ? '1' : '0')
  } catch {
    /* storage unavailable: the choice lasts for this page view */
  }
}

const evidenceOpen = ref(read(OPEN_KEY, typeof window === 'undefined' || window.innerWidth >= WIDE_WINDOW))
const traceOpen = ref(read(TRACE_KEY, typeof window === 'undefined' || window.innerHeight >= TALL_WINDOW))

export function useWorkspacePanels() {
  return {
    evidenceOpen,
    traceOpen,
    setEvidenceOpen(value) {
      evidenceOpen.value = value
      write(OPEN_KEY, value)
    },
    toggleEvidence() {
      evidenceOpen.value = !evidenceOpen.value
      write(OPEN_KEY, evidenceOpen.value)
    },
    toggleTrace() {
      traceOpen.value = !traceOpen.value
      write(TRACE_KEY, traceOpen.value)
    },
  }
}
