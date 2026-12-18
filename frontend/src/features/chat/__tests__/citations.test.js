import { describe, it, expect } from 'vitest'
import DOMPurify from 'dompurify'
import { marked } from 'marked'
import { linkCitations } from '@/features/chat/citations'

marked.setOptions({ gfm: true, breaks: true })
const render = (text, ids) => linkCitations(DOMPurify.sanitize(marked.parse(text)), new Set(ids))

function mount(html) {
  const host = document.createElement('div')
  host.innerHTML = html
  return host
}

describe('linkCitations', () => {
  it('turns a known marker in prose into a button', () => {
    const host = mount(render('Refunds take 14 days [E1].', ['E1']))
    const buttons = host.querySelectorAll('button.citation-ref')
    expect(buttons).toHaveLength(1)
    expect(buttons[0].getAttribute('data-evidence-id')).toBe('E1')
    expect(buttons[0].textContent).toBe('[E1]')
  })

  it('leaves a marker that names no real evidence as plain text', () => {
    const host = mount(render('See [E9] and [note].', ['E1']))
    expect(host.querySelectorAll('button')).toHaveLength(0)
    expect(host.textContent).toContain('[E9]')
  })

  it('does not nest a button inside a link or another button', () => {
    const host = mount(render('[docs [E1]](https://example.org/x)', ['E1']))
    expect(host.querySelectorAll('a button')).toHaveLength(0)
  })

  it('cannot be used to break out of an attribute (marker inside an alt text)', () => {
    // The payload survives DOMPurify (it is only attribute TEXT); a naive string
    // replace of [E1] then splices quotes into the attribute and frees the <img>.
    const payload = 'x <img alt="[E1]<img src=x onerror=alert(1)>"> y'
    const host = mount(render(payload, ['E1']))
    // No element carries an event-handler attribute anywhere.
    const handlers = [...host.querySelectorAll('*')].flatMap((el) =>
      [...el.attributes].map((a) => a.name).filter((n) => n.startsWith('on')))
    expect(handlers).toEqual([])
    // and no <img> with a src of "x" was materialised from the attribute text
    expect([...host.querySelectorAll('img')].filter((i) => i.getAttribute('src') === 'x')).toHaveLength(0)
  })

  it('returns the input unchanged when there is no evidence', () => {
    expect(linkCitations('<p>a [E1]</p>', new Set())).toBe('<p>a [E1]</p>')
  })
})
