import { nextTick, ref } from 'vue'

// threadRef is bound to the ChatThread component; its root element is the
// scroll container.
export function useThreadScroll() {
  const threadRef = ref(null)

  function scrollBottom() {
    nextTick(() => {
      const el = threadRef.value?.$el
      if (el) el.scrollTop = el.scrollHeight
    })
  }

  return { threadRef, scrollBottom }
}
