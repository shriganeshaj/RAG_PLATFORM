// Answer shape. 'auto' preserves the original behaviour; the others map to
// explicit length directives in the backend prompt.
export const ANSWER_STYLES = [
  { key: 'one_line', label: 'One line', hint: 'A single sentence' },
  { key: 'brief',    label: 'Brief',    hint: '2-4 sentences' },
  { key: 'detailed', label: 'Detailed', hint: 'Full structured answer' },
  { key: 'auto',     label: 'Auto',     hint: 'Let the model choose' },
]

export function styleLabel(key) {
  return (ANSWER_STYLES.find(o => o.key === key)?.label || key).toLowerCase()
}
