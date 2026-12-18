// ── Multimodal source rendering ─────────────────────────────────────────────
const MODALITY_ICONS = { image: 'display', table: 'layers', text: 'file' }

export function modalityIcon(nodeType) {
  return MODALITY_ICONS[nodeType] || MODALITY_ICONS.text
}

// A figure's snippet is the description written for the search index, and a
// table's is its markdown — neither reads well in a one-line chip. Prefer the
// caption, which is what the document itself calls the thing.
export function sourceLabel(source) {
  if (source.caption) return source.caption.slice(0, 90)
  if (source.node_type === 'table') return 'Table'
  if (source.node_type === 'image') return 'Figure'
  return (source.snippet || '').slice(0, 80) + '…'
}

// "p87" for a single page, "pp87–88" when the passage crosses a page break.
export function pageLabel(s) {
  return s.page_end && s.page_end !== s.page_number
    ? `pp${s.page_number}–${s.page_end}`
    : `p${s.page_number}`
}

export function sourceDocName(s, documents) {
  const d = documents.find(x => x.id === s.document_id)
  return d?.filename || `doc·${String(s.document_id).slice(-6)}`
}
