import DOMPurify from 'dompurify'

/**
 * Turn "[E1]" (evidence id) or "[1]" (source position) markers in ALREADY-SANITIZED answer HTML into clickable buttons.
 *
 * The earlier implementation ran a string replace over the sanitized HTML. A marker
 * that sat inside an attribute value (an <img alt="[E1]<img src=x onerror=...>"> that a
 * poisoned document taught the model to emit survives sanitizing, because its payload is
 * only attribute TEXT) got a <button ...> with its own quotes spliced into the attribute,
 * which closed the attribute early and turned the rest of the payload into a live element.
 *
 * So markers are only ever replaced inside TEXT NODES of the parsed document (never in
 * attribute values), buttons are built with the DOM API (never by string concatenation),
 * and the result is sanitized once more because it is about to reach v-html.
 *
 * @param {string} sanitizedHtml  output of DOMPurify.sanitize
 * @param {Set<string>} evidenceIds only markers naming real evidence ("E1") or a real source position ("1") become buttons
 */
export function linkCitations(sanitizedHtml, evidenceIds) {
  if (!sanitizedHtml || !evidenceIds || !evidenceIds.size) return sanitizedHtml || ''
  const template = document.createElement('template')
  template.innerHTML = sanitizedHtml

  const textNodes = []
  const walker = document.createTreeWalker(template.content, NodeFilter.SHOW_TEXT)
  while (walker.nextNode()) textNodes.push(walker.currentNode)

  for (const node of textNodes) {
    const value = node.nodeValue || ''
    if (!/\[E?\d+\]/.test(value)) continue
    // Not inside something already interactive.
    if (node.parentElement && node.parentElement.closest('a, button')) continue
    const fragment = document.createDocumentFragment()
    for (const part of value.split(/(\[E?\d+\])/)) {
      if (!part) continue
      const match = /^\[(E?\d+)\]$/.exec(part)
      if (match && evidenceIds.has(match[1])) {
        const button = document.createElement('button')
        button.type = 'button'
        button.className = 'citation-ref'
        button.setAttribute('data-evidence-id', match[1])
        button.textContent = part
        fragment.appendChild(button)
      } else {
        fragment.appendChild(document.createTextNode(part))
      }
    }
    node.parentNode.replaceChild(fragment, node)
  }
  return DOMPurify.sanitize(template.innerHTML)
}
