import { createApp } from 'vue'
import { createPinia, setActivePinia } from 'pinia'
import App from './App.vue'
import router from './router/index'
import { useAuthStore } from './stores/auth'
import './assets/main.css'

const pinia = createPinia()
setActivePinia(pinia) // the router guard and API hooks use stores outside components

// Hydrate the cookie session (GET /auth/me) before the first render so the
// shell doesn't flash signed-out. The router guard awaits the same promise.
useAuthStore()
  .initAuth()
  .finally(() => {
    createApp(App).use(pinia).use(router).mount('#app')
  })
