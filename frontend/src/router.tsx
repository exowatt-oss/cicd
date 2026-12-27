import { lazy, Suspense, useEffect, type ComponentType, type ReactNode } from 'react'
import { Navigate, Outlet, createBrowserRouter, useParams, useRouteError } from 'react-router-dom'

import App from '@/App'
import icon from '@/assets/icon-color.png'
import { Skeleton } from '@/components/ui'
import { useAuth } from '@/lib/auth'
import { isChunkLoadError } from '@/lib/chunkReload'
import { pageLoader, type PageKey, type PageModule } from '@/lib/pages'
import { NowPage } from '@/pages/Now'

// Every page but Now loads on demand, so the first paint ships only the shell and the landing
// page. MBS (Merkle Build Service) pages carry the Merkle verifier, the pipeline rail and the
// frontier map, which the rest of the console never needs. Loaders live in lib/pages (shared with
// the sidebar's prefetch) and reload the tab once if a deploy has removed the chunk.
const page = <K extends PageKey, N extends keyof PageModule<K>>(key: K, name: N) =>
  // eslint-disable-next-line @typescript-eslint/no-explicit-any -- route pages take optional props only
  lazy(() => pageLoader(key)().then((m) => ({ default: m[name] as ComponentType<any> })))
const ComparePage = page('compare', 'ComparePage')
const EnginePage = page('engine', 'EnginePage')
const FleetPage = page('fleet', 'FleetPage')
const LanesPage = page('lanes', 'LanesPage')
const LmnopPage = page('lmnop', 'LmnopPage')
const OutagePage = page('outage', 'OutagePage')
const PrReviewerPage = page('prReviewer', 'PrReviewerPage')
const RepoPage = page('repo', 'RepoPage')
const ReposPage = page('repos', 'ReposPage')
const RunnersPage = page('runners', 'RunnersPage')
const RunsPage = page('runs', 'RunsPage')
const RunStoryPage = page('runStory', 'RunStoryPage')
const ScalesetAnalyticsPage = page('scalesetAnalytics', 'ScalesetAnalyticsPage')
const TimingPage = page('timing', 'TimingPage')
const MbsOverviewPage = page('mbsOverview', 'MbsOverviewPage')
const MbsSubmissionsPage = page('mbsSubmissions', 'MbsSubmissionsPage')
const MbsSubmissionPage = page('mbsSubmission', 'MbsSubmissionPage')
const MbsReposPage = page('mbsRepos', 'MbsReposPage')
const MbsLedgerPage = page('mbsLedger', 'MbsLedgerPage')
const MbsHowItWorksPage = page('mbsHowItWorks', 'MbsHowItWorksPage')

function Lazy({ children }: { children: ReactNode }) {
  return (
    <Suspense
      fallback={
        <div className="space-y-4 px-4 py-6 sm:px-6" aria-busy="true">
          <Skeleton className="h-10 w-48" />
          <Skeleton className="h-28 w-full" />
          <Skeleton className="h-64 w-full" />
        </div>
      }
    >
      {children}
    </Suspense>
  )
}

// One-shot guard so a failed re-auth can't loop the browser through the IdP.
const SSO_RETRY_KEY = 'cicd_sso_retry'

/** The auth proxy's sign-in entry point; rd returns here after login. Same-origin by default,
 * overridable with the backend's CICD_SIGN_IN_URL (returned on the 401, read by `api`). */
function signInUrl(): string {
  return `/oauth2/start?rd=${encodeURIComponent(window.location.href)}`
}

function Card({ children }: { children: ReactNode }) {
  return (
    <div className="flex w-full max-w-sm flex-col items-center gap-3 rounded-xl border border-border bg-surface p-8 text-center shadow-pop">
      <img src={icon} alt="Exowatt" className="mb-1 h-9 w-9 rounded-lg" />
      {children}
    </div>
  )
}

const primaryBtn =
  'mt-2 inline-flex h-8 items-center rounded-md bg-brand px-4 text-[13px] font-medium text-white transition-colors hover:bg-brand/90'

function FullScreen({ children }: { children: ReactNode }) {
  return (
    <div className="flex min-h-screen items-center justify-center bg-canvas px-4">
      {children}
    </div>
  )
}

/**
 * Auth gate. The app is fronted by Exowatt edge SSO (oauth2-proxy on
 * `auth.apps.exowatt.com`), so by the time React mounts the user is normally
 * authenticated. This wrapper handles the transient states:
 *
 *  - **`isLoading`**: `/api/auth/me` still in flight (first paint) — skeleton.
 *  - **clean 401 (`user === null`, NO error)**: the edge forwarded an EXPIRED
 *    Google id-token (oauth2-proxy refresh gap — app-platform#216). A bare
 *    `window.location.reload()` does NOT fix this: oauth2-proxy's own session
 *    cookie is still valid, so a reload just replays the dead token → infinite
 *    reload loop. Instead bounce ONCE through the platform sign-in
 *    (`/oauth2/start`) to mint a fresh token, guarded by a sessionStorage key
 *    so a still-failing re-auth falls back to a manual sign-in card instead of
 *    looping.
 *  - **`isError`**: a non-401 failure (network, 500, backend down). Surface a
 *    manual retry — an IdP bounce wouldn't fix a downed backend.
 *
 * There is no in-app `/login` route — sign-in lives at the edge.
 *
 * Exported for the reauth-loop regression test (`router.test.tsx`), which
 * pins exactly this behaviour so apps generated from the template can't
 * silently regress into the reload-loop bug.
 */
export function RequireAuth() {
  const { user, isLoading, isError, error, refetch } = useAuth()
  // Only treat "no user" as "needs login" when the /api/auth/me call
  // completed cleanly. A backend outage / network error surfaces as
  // `isError` from TanStack Query and is handled separately — auto-
  // bouncing through the IdP wouldn't fix it (and could strand the user
  // on the retry card or loop them through Google).
  const needsLogin = !isLoading && !isError && !user
  const alreadyRetried = typeof window !== 'undefined' && !!sessionStorage.getItem(SSO_RETRY_KEY)

  // The app is gated by the auth proxy. If `/api/auth/me` says we're not
  // authenticated even though we reached the app, the proxy's own session most
  // likely expired while ours thought it was still valid. Bounce once through
  // sign-in to mint a fresh session; the guard prevents a redirect loop if that
  // still doesn't resolve it.
  useEffect(() => {
    if (user) {
      sessionStorage.removeItem(SSO_RETRY_KEY)
      return
    }
    if (needsLogin && !alreadyRetried) {
      sessionStorage.setItem(SSO_RETRY_KEY, '1')
      window.location.replace(signInUrl())
    }
  }, [user, needsLogin, alreadyRetried])

  if (isLoading || (needsLogin && !alreadyRetried)) {
    return (
      <FullScreen>
        <Skeleton className="h-24 w-64" />
      </FullScreen>
    )
  }

  if (isError) {
    // The backend is unreachable / returning non-401 errors. NOT an
    // SSO failure — bouncing through the IdP would just come back to the
    // same broken state. Offer a manual retry against /api/auth/me.
    const message = error instanceof Error ? error.message : 'Unknown error'
    return (
      <FullScreen>
        <Card>
          <h1 className="text-[17px] font-semibold tracking-[-0.01em] text-fg">Unable to reach backend</h1>
          <p className="text-[13px] text-muted">
            The app couldn't load your session. This is usually transient.
            <br />
            <span className="text-xs">({message})</span>
          </p>
          <button type="button" className={primaryBtn} onClick={() => refetch()}>
            Retry
          </button>
        </Card>
      </FullScreen>
    )
  }

  if (needsLogin) {
    // Already bounced through the IdP and still no user — offer a manual
    // retry rather than looping.
    return (
      <FullScreen>
        <Card>
          <h1 className="text-[17px] font-semibold tracking-[-0.01em] text-fg">Sign-in required</h1>
          <p className="text-[13px] text-muted">Your session needs a refresh. Sign in to continue.</p>
          <a className={primaryBtn} href={signInUrl()}>
            Sign in
          </a>
        </Card>
      </FullScreen>
    )
  }

  return <Outlet />
}

/** Old `/pipelines/:repoId` links → the repository page. */
function RepoRedirect() {
  const { repoId } = useParams()
  return <Navigate to={`/repos/${repoId ?? ''}`} replace />
}

/**
 * Route error element. A chunk that failed to load after the one automatic reload (a deploy
 * mid-navigation, an expired SSO session on the asset request) gets a "new version" card; any
 * other error still offers a reload, which is what fixes most of them.
 */
export function RouteError() {
  const error = useRouteError()
  const chunk = isChunkLoadError(error)
  return (
    <FullScreen>
      <Card>
        <h1 className="text-[17px] font-semibold tracking-[-0.01em] text-fg">
          {chunk ? 'The console was updated' : 'Something went wrong'}
        </h1>
        <p className="text-[13px] text-muted">
          {chunk
            ? 'This tab is running an older version, and the page you opened is no longer on the server. Reload to get the new version.'
            : 'This page failed to render. Reloading usually fixes it.'}
        </p>
        <button type="button" className={primaryBtn} onClick={() => window.location.reload()}>
          Reload
        </button>
        <a className="text-[12px] text-muted underline" href="/">
          Return to the app
        </a>
      </Card>
    </FullScreen>
  )
}

export const router = createBrowserRouter([
  {
    element: <RequireAuth />,
    errorElement: <RouteError />,
    children: [
      {
        element: <App />,
        children: [
          { path: '/', element: <NowPage /> },
          { path: '/runs', element: <Lazy><RunsPage /></Lazy> },
          { path: '/repos', element: <Lazy><ReposPage /></Lazy> },
          { path: '/repos/:repoId', element: <Lazy><RepoPage /></Lazy> },
          { path: '/runners', element: <Lazy><RunnersPage /></Lazy> },
          { path: '/outage', element: <Lazy><OutagePage /></Lazy> },
          { path: '/pipelines', element: <Navigate to="/runs" replace /> },
          { path: '/pipelines/:repoId', element: <RepoRedirect /> },
          { path: '/pipelines/:repoId/:number', element: <Lazy><RunStoryPage /></Lazy> },
          { path: '/fleet', element: <Lazy><FleetPage /></Lazy> },
          { path: '/timing', element: <Lazy><TimingPage /></Lazy> },
          { path: '/lanes', element: <Lazy><LanesPage /></Lazy> },
          { path: '/runner-analytics', element: <Lazy><ScalesetAnalyticsPage /></Lazy> },
          { path: '/engine', element: <Lazy><EnginePage /></Lazy> },
          { path: '/vs-actions', element: <Lazy><ComparePage /></Lazy> },
          { path: '/pr-reviewer', element: <Lazy><PrReviewerPage /></Lazy> },
          { path: '/lmnop', element: <Lazy><LmnopPage /></Lazy> },
          // MBS (Merkle Build Service)
          { path: '/mbs', element: <Lazy><MbsOverviewPage /></Lazy> },
          { path: '/mbs/submissions', element: <Lazy><MbsSubmissionsPage /></Lazy> },
          { path: '/mbs/submissions/:id', element: <Lazy><MbsSubmissionPage /></Lazy> },
          { path: '/mbs/repos', element: <Lazy><MbsReposPage /></Lazy> },
          { path: '/mbs/ledger', element: <Lazy><MbsLedgerPage /></Lazy> },
          { path: '/mbs/how-it-works', element: <Lazy><MbsHowItWorksPage /></Lazy> },
          // Stale / unknown paths (e.g. the old /login) bounce to the app
          // root instead of react-router's default "404 Not Found" error
          // page.
          { path: '*', element: <Navigate to="/" replace /> },
        ],
      },
    ],
  },
])
