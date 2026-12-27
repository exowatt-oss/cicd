import { useState } from 'react'
import { Link } from 'react-router-dom'
import { ArrowRight, KeyRound, PackageCheck, Trash2 } from 'lucide-react'

import { isForbidden, isNotFound, useMbsKeys, useRevokeKey, type MbsKey, type MbsRepo } from '@/api/mbs'
import { RepoGlyph } from '@/components/run'
import { Button, Panel, Skeleton, Tag } from '@/components/ui'
import { cn, formatRelative } from '@/lib/format'
import { REGISTER_CMD, repoShortName } from '@/lib/mbs'

import { CmdChip, Notice, ToneBadge } from './common'

// ----------------------------------------------------------------- signing keys

function KeyRow({ k }: { k: MbsKey }) {
  const revoke = useRevokeKey()
  const [confirm, setConfirm] = useState(false)
  const revoked = !!k.revoked_at
  return (
    <li className={cn('min-w-0 px-4 py-2.5', revoked && 'opacity-70')}>
      <div className="flex min-w-0 items-start gap-2.5">
        <KeyRound className={cn('mt-0.5 h-4 w-4 shrink-0', revoked ? 'text-subtle' : 'text-fg-2')} aria-hidden />
        <div className="min-w-0 flex-1">
          <div className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1">
            <span className="truncate text-[13px] font-medium text-fg">{k.title || 'Untitled key'}</span>
            <Tag title={k.source === 'github' ? 'Signing key from your GitHub account' : 'Registered with mbs keys register'}>
              {k.source === 'github' ? 'GitHub' : 'MBS'}
            </Tag>
            {revoked && <ToneBadge tone="skip" label="Revoked" subtle />}
          </div>
          <div className="mt-0.5 flex min-w-0 items-center gap-x-2 text-[12px] text-muted">
            <code className="mono min-w-0 truncate text-fg-2" title={`${k.key_type} ${k.fingerprint}`}>
              {k.fingerprint.replace(/^SHA256:/, '')}
            </code>
            <span className="shrink-0 text-subtle">
              {revoked ? `revoked ${formatRelative(k.revoked_at)}` : k.created_at ? formatRelative(k.created_at) : null}
            </span>
          </div>
        </div>
        {k.can_revoke && !revoked && !confirm && (
          <Button variant="ghost" onClick={() => setConfirm(true)} className="-mr-1.5">
            <Trash2 className="h-3.5 w-3.5" aria-hidden />
            Revoke
          </Button>
        )}
      </div>
      {confirm && (
        <div className="mt-2 ml-6.5 flex flex-wrap items-center gap-2 rounded-lg bg-fail-soft px-3 py-2 text-[12.5px] text-fail-ink" role="alert">
          <span className="min-w-0 flex-1">Revoke this key? Tokens it signs stop verifying immediately.</span>
          <Button variant="danger" disabled={revoke.isPending} onClick={() => revoke.mutate(k.id, { onSettled: () => setConfirm(false) })}>
            {revoke.isPending ? 'Revoking…' : 'Revoke key'}
          </Button>
          <Button variant="ghost" onClick={() => setConfirm(false)}>
            Cancel
          </Button>
        </div>
      )}
      {revoke.isError && (
        <Notice tone="fail" className="mt-2 ml-6.5" onDismiss={() => revoke.reset()}>
          {isForbidden(revoke.error) ? 'You can only revoke your own MBS keys.' : 'The key could not be revoked. Try again.'}
        </Notice>
      )}
    </li>
  )
}

export function KeysCard({ className }: { className?: string }) {
  const keys = useMbsKeys()
  const list = keys.data?.keys ?? []
  const active = list.filter((k) => !k.revoked_at).length
  return (
    <Panel
      title="Signing keys"
      aside={
        keys.data ? (
          <span title="MBS accepts tokens signed by an SSH key registered to the submitting GitHub user">
            {keys.data.login ? `@${keys.data.login} · ` : ''}
            {active} active
          </span>
        ) : undefined
      }
      className={className}
    >
      {keys.isLoading ? (
        <div className="space-y-2 px-4 py-3">
          <Skeleton className="h-9 w-full" />
        </div>
      ) : keys.isError ? (
        <div className="px-4 py-3">
          <Notice tone="warn">
            {isForbidden(keys.error)
              ? 'Your session cannot list signing keys.'
              : isNotFound(keys.error)
                ? 'Signing keys are not available on this server yet.'
                : 'Could not load your signing keys.'}
          </Notice>
        </div>
      ) : list.length ? (
        <ul className="divide-y divide-row">
          {list.map((k) => (
            <KeyRow key={k.id} k={k} />
          ))}
        </ul>
      ) : (
        <p className="px-4 py-3 text-[13px] text-muted">No keys yet.</p>
      )}
      <div className="flex min-w-0 items-center gap-2 border-t border-border px-4 py-2.5">
        <span className="shrink-0 text-[12px] text-muted">Add this machine</span>
        <CmdChip cmd={keys.data?.register_cmd || REGISTER_CMD} label="Copy register command" className="ml-auto" />
      </div>
    </Panel>
  )
}

// ----------------------------------------------------------------- opted-in repos

export function OptedInRepos({ repos, loading, className }: { repos: MbsRepo[] | undefined; loading: boolean; className?: string }) {
  const on = (repos ?? []).filter((r) => r.enabled)
  return (
    <Panel
      title="Opted-in repositories"
      className={className}
      aside={
        <Link to="/mbs/repos" className="inline-flex items-center gap-1 text-fg-2 hover:text-fg">
          Manage <ArrowRight className="h-3.5 w-3.5" aria-hidden />
        </Link>
      }
    >
      {loading ? (
        <div className="p-4">
          <Skeleton className="h-9 w-full" />
        </div>
      ) : on.length ? (
        <ul className="divide-y divide-row">
          {on.map((r) => (
            <li key={r.repo} className="flex min-w-0 items-center gap-2.5 px-4 py-2.5">
              <RepoGlyph repo={r.repo} size="md" />
              <span className="min-w-0 flex-1 truncate text-[13px] font-medium text-fg" title={`${r.repo} · base ${r.base_branch}`}>
                {repoShortName(r.repo)}
              </span>
              {r.artifact_deploy && (
                <PackageCheck className="h-4 w-4 shrink-0 text-shipped-ink" aria-label="Artifact deploy on" />
              )}
              {r.stats?.submissions_30d != null && (
                <span className="tabular shrink-0 text-[12px] text-muted" title="Accepted of submitted, last 30 days">
                  {r.stats.accepted_30d ?? 0}/{r.stats.submissions_30d} accepted
                </span>
              )}
            </li>
          ))}
        </ul>
      ) : (
        <div className="flex flex-wrap items-center gap-x-3 gap-y-1 px-4 py-3 text-[13px] text-muted">
          No repository opted in.
          <Link to="/mbs/repos" className="inline-flex items-center gap-1 text-fg-2 hover:text-fg">
            Opt one in <ArrowRight className="h-3.5 w-3.5" aria-hidden />
          </Link>
        </div>
      )}
    </Panel>
  )
}
