import { ref } from 'vue'
import { pageLabel } from '@/features/chat/sources'

// ── Per-claim citation provenance (click [E1] → evidence + calculation) ────
export function useEvidencePanel() {
  const activeEvidence = ref(null) // { msgId, evidenceId, text, documentId, pageNumber, source, claims }

  function onCitationClick(event, msg) {
    const el = event.target.closest('[data-evidence-id]')
    if (!el) return
    const eid = el.dataset.evidenceId

    // Second click on the same citation collapses the panel rather than
    // re-opening it — a lightweight toggle, not a modal that needs a
    // dedicated close click every time.
    if (activeEvidence.value?.msgId === msg.id && activeEvidence.value?.evidenceId === eid) {
      activeEvidence.value = null
      return
    }

    // Default path (no claim verification): "[2]" is the 2nd source, and the source itself carries the
    // passage, document name and page.
    if (!msg.grounding) {
      const src = /^\d+$/.test(eid) ? (msg.sources || [])[Number(eid) - 1] : null
      if (!src) return
      activeEvidence.value = {
        msgId: msg.id, evidenceId: eid, text: src.snippet || src.caption || '',
        documentId: src.document_id, pageNumber: src.page_number,
        documentName: src.document_name || '', pageLabel: pageLabel(src),
        source: src, claims: [],
      }
      return
    }

    const evidence = (msg.grounding.evidence || []).find((e) => e.evidence_id === eid)
    if (!evidence) return
    // Sources already carry a resolved, browser-loadable asset_url / clean
    // table_markdown for this evidence_id — reuse that proven rendering path
    // instead of a second one built from EvidenceItem.asset_path, which is a
    // filesystem path, not a servable URL.
    const source = (msg.sources || []).find((s) => s.evidence_id === eid)
    const claims = (msg.grounding.claims || []).filter((c) => (c.evidence_ids || []).includes(eid))

    activeEvidence.value = {
      msgId: msg.id, evidenceId: eid, text: evidence.content,
      documentId: evidence.document_id, pageNumber: evidence.page_number,
      documentName: evidence.document_name || source?.document_name || '',
      pageLabel: pageLabel(source || evidence),
      source, claims,
    }
  }

  function closeEvidencePanel() {
    activeEvidence.value = null
  }

  return { activeEvidence, onCitationClick, closeEvidencePanel }
}
