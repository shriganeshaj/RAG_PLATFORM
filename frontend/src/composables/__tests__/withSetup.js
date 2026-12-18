import { defineComponent, h } from 'vue'
import { mount } from '@vue/test-utils'

/** Run a composable inside a real component so its lifecycle hooks fire. */
export function withSetup(composable) {
  let result
  const wrapper = mount(defineComponent({
    setup() {
      result = composable()
      return () => h('div')
    },
  }))
  return { result, wrapper }
}
