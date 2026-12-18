import { onBeforeUnmount, watch } from 'vue'

/**
 * Close a popover on an outside click or Escape. `root` is a ref to the element that
 * contains both the trigger and the popover, so a click on the trigger is not "outside".
 * Listeners exist only while the popover is open.
 */
export function useDismiss(root, isOpen, close) {
  function onPointerDown(event) {
    const el = root.value
    if (el && !el.contains(event.target)) close()
  }
  function onKeydown(event) {
    if (event.key === 'Escape') close()
  }
  function detach() {
    document.removeEventListener('pointerdown', onPointerDown, true)
    document.removeEventListener('keydown', onKeydown)
  }

  watch(isOpen, (open) => {
    detach()
    if (open) {
      document.addEventListener('pointerdown', onPointerDown, true)
      document.addEventListener('keydown', onKeydown)
    }
  }, { immediate: true })

  onBeforeUnmount(detach)
}
