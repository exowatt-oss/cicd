/**
 * RequireAuth — reauth-loop regression test.
 *
 * This is the canonical pin for the template's auth gate. Apps generated from
 * this template inherit `RequireAuth`; without this test, a copy could drift
 * back into the reload-loop bug that bit inventory-management
 * (Exowatt-Labs/inventory-management#156).
 *
 * The bug this pins: on a clean 401 from `/api/auth/me` (the edge forwarded an
 * EXPIRED Google id-token — app-platform#216), an old guard called
 * `window.location.reload()`, which just replayed the dead token because
 * oauth2-proxy's own cookie was still valid → infinite reload loop.
 *
 * The correct behaviour bounces ONCE through the platform sign-in
 * (`/oauth2/start`) behind a sessionStorage guard, then falls back to a manual
 * sign-in card instead of looping. These tests assert exactly that: one
 * bounce, then no further navigation; `isError` never bounces; success clears
 * the guard.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'
import { MemoryRouter, Routes, Route, RouterProvider, createMemoryRouter } from 'react-router-dom'

import { RequireAuth, RouteError } from './router'
import { useAuth } from '@/lib/auth'
import type { User } from '@/api/types'

vi.mock('@/lib/auth', () => ({ useAuth: vi.fn() }))

const mockedUseAuth = vi.mocked(useAuth)

const SSO_RETRY_KEY = 'cicd_sso_retry'
const HREF = 'https://cicd.example.com/some/page'
const EXPECTED_SIGN_IN = `/oauth2/start?rd=${encodeURIComponent(HREF)}`

const USER: User = {
  email: 'op@example.com',
  name: 'Op',
  picture: null,
}

let replaceSpy: ReturnType<typeof vi.fn>

beforeEach(() => {
  sessionStorage.clear()
  replaceSpy = vi.fn()
  vi.stubGlobal('location', { href: HREF, replace: replaceSpy })
})

afterEach(() => {
  vi.unstubAllGlobals()
  vi.clearAllMocks()
})

function setAuth(value: Partial<ReturnType<typeof useAuth>>) {
  mockedUseAuth.mockReturnValue({
    user: null,
    isLoading: false,
    isError: false,
    error: null,
    isAuthenticated: false,
    refetch: vi.fn(),
    ...value,
  } as ReturnType<typeof useAuth>)
}

function renderGuard() {
  return render(
    <MemoryRouter initialEntries={['/']}>
      <Routes>
        <Route element={<RequireAuth />}>
          <Route index element={<div>protected content</div>} />
        </Route>
      </Routes>
    </MemoryRouter>,
  )
}

describe('RequireAuth', () => {
  it('bounces once through the platform sign-in on a clean 401 and sets the guard', () => {
    setAuth({ user: null, isLoading: false, isError: false })
    renderGuard()

    expect(replaceSpy).toHaveBeenCalledTimes(1)
    expect(replaceSpy).toHaveBeenCalledWith(EXPECTED_SIGN_IN)
    expect(sessionStorage.getItem(SSO_RETRY_KEY)).toBe('1')
    // Never the old reload-loop behaviour.
    expect(screen.queryByText('protected content')).not.toBeInTheDocument()
  })

  it('does NOT bounce again once the guard is set — shows a manual sign-in card', () => {
    sessionStorage.setItem(SSO_RETRY_KEY, '1')
    setAuth({ user: null, isLoading: false, isError: false })
    renderGuard()

    expect(replaceSpy).not.toHaveBeenCalled()
    expect(screen.getByText('Sign-in required')).toBeInTheDocument()
    const link = screen.getByRole('link', { name: /^sign in$/i })
    expect(link).toHaveAttribute('href', EXPECTED_SIGN_IN)
  })

  it('never bounces through the IdP on a non-401 backend error', () => {
    setAuth({ user: null, isLoading: false, isError: true, error: new Error('boom') })
    renderGuard()

    expect(replaceSpy).not.toHaveBeenCalled()
    expect(screen.getByText(/couldn't load your session/i)).toBeInTheDocument()
  })

  it('renders protected content and clears the guard once authenticated', () => {
    sessionStorage.setItem(SSO_RETRY_KEY, '1')
    setAuth({ user: USER, isLoading: false, isError: false, isAuthenticated: true })
    renderGuard()

    expect(replaceSpy).not.toHaveBeenCalled()
    expect(screen.getByText('protected content')).toBeInTheDocument()
    expect(sessionStorage.getItem(SSO_RETRY_KEY)).toBeNull()
  })
})

describe('RouteError', () => {
  function renderThrowing(err: Error) {
    function Boom(): never {
      throw err
    }
    const router = createMemoryRouter([{ path: '/', element: <Boom />, errorElement: <RouteError /> }])
    return render(<RouterProvider router={router} />)
  }

  it('tells a stale tab to reload when a page chunk is gone', () => {
    const reload = vi.fn()
    vi.stubGlobal('location', { href: HREF, replace: replaceSpy, reload })
    vi.spyOn(console, 'error').mockImplementation(() => {})
    renderThrowing(new TypeError('Failed to fetch dynamically imported module: https://x/assets/Fleet-old.js'))
    expect(screen.getByText('The console was updated')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Reload' }))
    expect(reload).toHaveBeenCalledTimes(1)
  })

  it('offers Reload for any other render error too', () => {
    vi.spyOn(console, 'error').mockImplementation(() => {})
    renderThrowing(new Error('kaboom'))
    expect(screen.getByText('Something went wrong')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Reload' })).toBeInTheDocument()
  })
})
