// How a document is described in the Sources list: a type label, a one-line size, and
// which family it belongs to (for the icon colour and the type filter).

const EXT_FAMILY = {
  pdf: 'pdf',
  doc: 'word', docx: 'word',
  xls: 'sheet', xlsx: 'sheet', xlsm: 'sheet', csv: 'sheet',
  txt: 'text', md: 'text',
  png: 'image', jpg: 'image', jpeg: 'image', gif: 'image', webp: 'image', bmp: 'image', tif: 'image', tiff: 'image',
}

export const DOC_FAMILIES = [
  { key: 'all', label: 'All types' },
  { key: 'pdf', label: 'PDF' },
  { key: 'word', label: 'Word' },
  { key: 'sheet', label: 'Spreadsheets' },
  { key: 'text', label: 'Text' },
  { key: 'image', label: 'Images' },
]

export function extOf(filename) {
  const m = /\.([A-Za-z0-9]+)$/.exec(filename || '')
  return m ? m[1].toLowerCase() : ''
}

export function docFamily(filename) {
  return EXT_FAMILY[extOf(filename)] || 'other'
}

export function docTypeLabel(filename) {
  const ext = extOf(filename)
  return ext ? ext.toUpperCase() : 'FILE'
}

/** "18 pages", "3 sheets", "1 page"; empty when the document has no page count. */
export function docSizeLabel(doc) {
  const n = Number(doc?.page_count) || 0
  if (!n) return ''
  const unit = docFamily(doc.filename) === 'sheet' ? 'sheet' : 'page'
  return `${n} ${unit}${n === 1 ? '' : 's'}`
}

/** "PDF · 18 pages" */
export function docSubtitle(doc) {
  const size = docSizeLabel(doc)
  return size ? `${docTypeLabel(doc.filename)} · ${size}` : docTypeLabel(doc.filename)
}

export function docIconName(filename) {
  const family = docFamily(filename)
  if (family === 'pdf') return 'pdf'
  if (family === 'word') return 'word'
  return 'file'
}
