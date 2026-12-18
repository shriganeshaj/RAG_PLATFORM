import { ref } from 'vue'
import { useChatStore } from '@/stores/chat'

// The length the reader picked last, and whether to stop asking.
export function useAnswerStyle() {
  const chat = useChatStore()

  // Offered as the highlighted option next time, so the common case is one click
  // on the button already under the cursor.
  const lastUsedStyle = ref(localStorage.getItem('rag_last_style') || 'brief')
  const rememberStyle = ref(false)

  function rememberChoice(style) {
    lastUsedStyle.value = style
    localStorage.setItem('rag_last_style', style)
    if (rememberStyle.value) {
      chat.setAnswerStyle(style)
      rememberStyle.value = false
    }
  }

  return { lastUsedStyle, rememberStyle, rememberChoice }
}
