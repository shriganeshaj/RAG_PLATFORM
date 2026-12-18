import { beforeEach, describe, expect, it, vi } from 'vitest'
import { mount } from '@vue/test-utils'
import { createMemoryHistory, createRouter } from 'vue-router'

import LoginView from '@/features/auth/views/LoginView.vue'
import RegisterView from '@/features/auth/views/RegisterView.vue'
import { httpError, settle, stubAuthActions } from '@/__tests__/helpers'

async function mountPage(component, path = '/login') {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/login', component: LoginView }, { path: '/register', component: RegisterView },
      { path: '/', component: { template: '<div />' } }, { path: '/collections', component: { template: '<div />' } },
    ],
  })
  await router.push(path)
  const w = mount(component, { global: { plugins: [router] } })
  await settle()
  return { w, router }
}

const fill = async (w, fields) => {
  for (const [selector, value] of Object.entries(fields)) await w.get(selector).setValue(value)
}
const submit = async (w) => {
  await w.get('form').trigger('submit')
  await settle()
}

let login, register
beforeEach(() => {
  vi.clearAllMocks()
  ;({ login, register } = stubAuthActions())
})

describe('Login page', () => {
  it('shows the welcome copy, both tabs with Log in current, and labelled fields', async () => {
    const { w } = await mountPage(LoginView)
    expect(w.get('h1').text()).toBe('Welcome back.')
    expect(w.get('[data-test=tab-login]').attributes('aria-current')).toBe('page')
    expect(w.get('[data-test=tab-signup]').attributes('aria-current')).toBeUndefined()
    expect(w.get('label[for=login-email]').text()).toBe('Email address')
    expect(w.get('label[for=login-password]').text()).toBe('Password')
    expect(w.get('[data-test=submit]').text()).toContain('Log in to your workspace')
  })

  it('links the tabs to the real login and signup URLs', async () => {
    const { w } = await mountPage(LoginView)
    expect(w.get('[data-test=tab-signup]').attributes('href')).toBe('/register')
    expect(w.get('[data-test=tab-login]').attributes('href')).toBe('/login')
  })

  it('does not call the API for an empty form and explains what is missing', async () => {
    const { w } = await mountPage(LoginView)
    await submit(w)
    expect(login).not.toHaveBeenCalled()
    expect(w.get('[data-test=email-error]').text()).toMatch(/enter your email/i)
    expect(w.get('[data-test=password-error]').text()).toMatch(/enter your password/i)
    expect(w.get('#login-email').attributes('aria-invalid')).toBe('true')
  })

  it('rejects a malformed email without calling the API', async () => {
    const { w } = await mountPage(LoginView)
    await fill(w, { '#login-email': 'not-an-email', '#login-password': 'whatever' })
    await submit(w)
    expect(login).not.toHaveBeenCalled()
    expect(w.get('[data-test=email-error]').text()).toMatch(/valid email/i)
  })

  it('clears a field error as soon as the user edits it', async () => {
    const { w } = await mountPage(LoginView)
    await submit(w)
    await w.get('#login-email').setValue('a@b.co')
    expect(w.find('[data-test=email-error]').exists()).toBe(false)
  })

  it('toggles password visibility accessibly', async () => {
    const { w } = await mountPage(LoginView)
    const toggle = w.get('[data-test=toggle-password]')
    expect(w.get('#login-password').attributes('type')).toBe('password')
    expect(toggle.attributes('aria-pressed')).toBe('false')
    await toggle.trigger('click')
    expect(w.get('#login-password').attributes('type')).toBe('text')
    expect(toggle.attributes('aria-pressed')).toBe('true')
    expect(toggle.attributes('aria-label')).toBe('Hide password')
  })

  it('signs in and goes to the page the user was heading to', async () => {
    login.mockResolvedValue({})
    const { w, router } = await mountPage(LoginView, '/login?redirect=/collections')
    await fill(w, { '#login-email': 'me@x.com', '#login-password': 'secret-pass' })
    await submit(w)
    expect(login).toHaveBeenCalledWith('me@x.com', 'secret-pass')
    expect(router.currentRoute.value.path).toBe('/collections')
  })

  it('never follows an off-site redirect', async () => {
    login.mockResolvedValue({})
    const { w, router } = await mountPage(LoginView, '/login?redirect=//evil.example.com')
    await fill(w, { '#login-email': 'me@x.com', '#login-password': 'secret-pass' })
    await submit(w)
    expect(router.currentRoute.value.path).toBe('/')
  })

  it('shows a generic message for wrong credentials and clears the password', async () => {
    login.mockRejectedValue(httpError(401, 'Invalid email or password.'))
    const { w } = await mountPage(LoginView)
    await fill(w, { '#login-email': 'me@x.com', '#login-password': 'wrong' })
    await submit(w)
    expect(w.get('[data-test=form-error]').text()).toContain('Incorrect email or password.')
    expect(w.get('[data-test=form-error]').attributes('role')).toBe('alert')
    expect(w.get('#login-password').element.value).toBe('')
  })

  it.each([
    [403, 'This account is disabled.', /disabled/i],
    [500, undefined, /server had a problem/i],
  ])('explains a %s response', async (status, detail, pattern) => {
    login.mockRejectedValue(httpError(status, detail))
    const { w } = await mountPage(LoginView)
    await fill(w, { '#login-email': 'me@x.com', '#login-password': 'secret-pass' })
    await submit(w)
    expect(w.get('[data-test=form-error]').text()).toMatch(pattern)
  })

  it('explains a network failure', async () => {
    login.mockRejectedValue(Object.assign(new Error('Network Error'), { code: 'ERR_NETWORK' }))
    const { w } = await mountPage(LoginView)
    await fill(w, { '#login-email': 'me@x.com', '#login-password': 'secret-pass' })
    await submit(w)
    expect(w.get('[data-test=form-error]').text()).toMatch(/can't reach the server/i)
  })

  it('disables the form and shows progress while signing in, and ignores a double submit', async () => {
    let finish
    login.mockReturnValue(new Promise((resolve) => { finish = resolve }))
    const { w } = await mountPage(LoginView)
    await fill(w, { '#login-email': 'me@x.com', '#login-password': 'secret-pass' })
    await w.get('form').trigger('submit')
    await w.get('form').trigger('submit')
    expect(login).toHaveBeenCalledTimes(1)
    expect(w.get('[data-test=submit]').attributes('disabled')).toBeDefined()
    expect(w.get('[data-test=submit]').text()).toContain('Logging in')
    finish({})
  })

  it('explains password recovery honestly instead of linking nowhere', async () => {
    const { w } = await mountPage(LoginView)
    expect(w.find('[data-test=forgot-note]').exists()).toBe(false)
    await w.get('[data-test=forgot]').trigger('click')
    expect(w.get('[data-test=forgot-note]').text()).toMatch(/contact your platform administrator/i)
  })

  it('offers no single sign-on when none is configured', async () => {
    const { w } = await mountPage(LoginView)
    expect(w.find('[data-test=sso]').exists()).toBe(false)
    expect(w.text()).not.toContain('or continue with')
  })
})

describe('Sign-up page', () => {
  it('shows the sign-up copy with the Sign up tab current and a link back to log in', async () => {
    const { w } = await mountPage(RegisterView, '/register')
    expect(w.get('h1').text()).toBe('Start your next chapter.')
    expect(w.get('[data-test=tab-signup]').attributes('aria-current')).toBe('page')
    expect(w.text()).toContain('Already have an account?')
    expect(w.get('#reg-password-hint, #reg-password-hint').text()).toBe('At least 8 characters. Make it uniquely yours.')
  })

  it('validates the email and password length before calling the API', async () => {
    const { w } = await mountPage(RegisterView, '/register')
    await fill(w, { '#reg-email': 'nope', '#reg-password': 'short' })
    await submit(w)
    expect(register).not.toHaveBeenCalled()
    expect(w.get('[data-test=email-error]').text()).toMatch(/valid email/i)
    expect(w.get('[data-test=password-error]').text()).toMatch(/at least 8/i)
  })

  it('creates the account and goes to the app; the name is optional', async () => {
    register.mockResolvedValue({})
    const { w, router } = await mountPage(RegisterView, '/register')
    await fill(w, { '#reg-email': 'new@x.com', '#reg-password': 'A-long-password-1' })
    await submit(w)
    expect(register).toHaveBeenCalledWith('new@x.com', 'A-long-password-1', '')
    expect(router.currentRoute.value.path).toBe('/')
  })

  it('sends the full name when given', async () => {
    register.mockResolvedValue({})
    const { w } = await mountPage(RegisterView, '/register')
    await fill(w, { '#reg-name': 'Asha Rao', '#reg-email': 'new@x.com', '#reg-password': 'A-long-password-1' })
    await submit(w)
    expect(register).toHaveBeenCalledWith('new@x.com', 'A-long-password-1', 'Asha Rao')
  })

  it('shows the server reason when the password is refused', async () => {
    register.mockRejectedValue(httpError(400, 'That password is too common. Choose a less guessable one.'))
    const { w } = await mountPage(RegisterView, '/register')
    await fill(w, { '#reg-email': 'new@x.com', '#reg-password': 'password123' })
    await submit(w)
    expect(w.get('[data-test=form-error]').text()).toContain('too common')
  })

  it('says so when registration is switched off', async () => {
    register.mockRejectedValue(httpError(403))
    const { w } = await mountPage(RegisterView, '/register')
    await fill(w, { '#reg-email': 'new@x.com', '#reg-password': 'A-long-password-1' })
    await submit(w)
    expect(w.get('[data-test=form-error]').text()).toMatch(/registration is disabled/i)
  })

  it('toggles password visibility', async () => {
    const { w } = await mountPage(RegisterView, '/register')
    await w.get('[data-test=toggle-password]').trigger('click')
    expect(w.get('#reg-password').attributes('type')).toBe('text')
  })
})
