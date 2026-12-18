import { marked } from 'marked'
import DOMPurify from 'dompurify'
import { linkCitations } from './citations'

// GitHub-flavored Markdown, single newline -> <br>. Output is sanitized with
// DOMPurify before it ever reaches v-html (defense-in-depth: a malicious source
// document can't inject script through the answer).
marked.setOptions({ gfm: true, breaks: true })

// Remote images are removed: an image URL is a free channel for sending data out in its query string, and
// the server already strips them, so one that arrives anyway is dropped here too. Links open safely.
DOMPurify.addHook('afterSanitizeAttributes', (node) => {
  if (node.tagName === 'IMG' && /^\s*(?:https?:)?\/\//i.test(node.getAttribute('src') || '')) {
    node.remove()
  } else if (node.tagName === 'A' && (node.getAttribute('href') || '').length && !node.getAttribute('href').startsWith('#')) {
    node.setAttribute('rel', 'noopener noreferrer')
    node.setAttribute('target', '_blank')
  }
})

export function renderMarkdown(text) {
  if (!text) return ''
  return DOMPurify.sanitize(marked.parse(text))
}

// The backend's citation surgery (CitationAligner.align_per_claim) renders
// verified citations into the answer text as plain "[E1]" markers. This
// turns each one that corresponds to a REAL evidence_id for this message
// into a clickable button, so a reader can trace one specific sentence back
// to the exact retrieved passage (and, for a derived claim, the actual
// arithmetic) instead of trusting the summary "Grounded 4/4" badge alone.
/** Markers a reader may click: real evidence ids when claim verification supplied them, otherwise
 *  the positions ("1".."n") of the sources the answer was written from (the default path cites [1], [2]). */
export function citableIds(msg) {
  const evidence = (msg.grounding?.evidence || []).map((e) => e.evidence_id)
  if (evidence.length) return new Set(evidence)
  return new Set((msg.sources || []).map((_, i) => String(i + 1)))
}

export function renderAnswerHtml(msg) {
  const html = renderMarkdown(msg.text)
  const ids = citableIds(msg)
  // Only markers that match a real evidence_id become buttons — anything else in
  // brackets (e.g. a literal "[note]" in source prose) stays plain text. The markers
  // are rewritten in the parsed DOM's text nodes, never by string replacement over
  // HTML (which could be steered into an attribute value); see citations.js.
  return linkCitations(html, ids)
}
