import { useId, useState, type FormEvent } from 'react'
import { CircleCheck, FileWarning, Lock, Plus } from 'lucide-react'

import { isForbidden, useMbsMe, useMbsRepos, useSetRepo, type MbsRepo } from '@/api/mbs'
import { ActionButton, LoadError, MbsPage, Notice } from '@/components/mbs/common'
import { RepoGlyph } from '@/components/run'
import { Empty, Panel, Skeleton } from '@/components/ui'
import { cn, formatRelative } from '@/lib/format'
import { repoShortName } from '@/lib/mbs'

const NOT_ADMIN = 'Only cicd admins can change opt-in'

function Switch({
  checked,
  onChange,
  disabled,
  label,
  title,
}: {
  checked: boolean
  onChange: (v: boolean) => void
  disabled?: boolean
  label: string
  title?: string
}) {
  return (
    <button
      type="button"
      role="switch"
      aria-checked={checked}
      aria-label={label}
      title={title}
      disabled={disabled}
      onClick={() => onChange(!checked)}
      className="mbs-switch"
    />
  )
}

function RepoRow({ r, admin, onForbidden }: { r: MbsRepo; admin: boolean; onForbidden: () => void }) {
  const set = useSetRepo()
  const save = (patch: Partial<Pick<MbsRepo, 'enabled' | 'artifact_deploy'>>) =>
    set.mutate(
      { repo: r.repo, enabled: r.enabled, base_branch: r.base_branch, artifact_deploy: r.artifact_deploy, ...patch },
      { onError: (e) => isForbidden(e) && onForbidden() },
    )
  const busy = set.isPending
  const why = admin ? undefined : NOT_ADMIN
  return (
    <li className="grid min-w-0 grid-cols-1 items-center gap-x-4 gap-y-2.5 px-4 py-3.5 sm:grid-cols-[minmax(0,1fr)_auto] sm:gap-y-3 lg:grid-cols-[minmax(0,1.4fr)_minmax(0,1fr)_minmax(0,0.8fr)_auto]">
      <div className="flex min-w-0 items-center gap-3">
        <RepoGlyph repo={r.repo} size="md" />
        <div className="min-w-0">
          <div className="truncate text-[13px] font-medium text-fg" title={r.repo}>
            <span className="text-subtle">{r.repo.split('/')[0]}/</span>
            {repoShortName(r.repo)}
          </div>
          <div className="text-[12px] text-muted">
            {r.updated_by ? `changed by ${r.updated_by.split('@')[0]} ${formatRelative(r.updated_at)}` : 'never changed'}
          </div>
        </div>
      </div>
      <div className="order-3 flex min-w-0 flex-wrap items-center gap-x-4 gap-y-1 text-[12px] sm:col-span-2 lg:order-none lg:col-span-1">
        {r.has_template ? (
          <span className="inline-flex items-center gap-1 text-ok-ink">
            <CircleCheck className="h-3.5 w-3.5" aria-hidden />
            Template on <code className="mono">{r.base_branch}</code>
          </span>
        ) : (
          <span className="inline-flex items-center gap-1 text-warn-ink" title={`Add .mbs/pipeline.json to ${r.base_branch}`}>
            <FileWarning className="h-3.5 w-3.5" aria-hidden />
            No <code className="mono">.mbs/pipeline.json</code>
          </span>
        )}
      </div>
      <div className="order-4 text-[12px] text-muted sm:col-span-2 lg:order-none lg:col-span-1">
        {r.stats?.submissions_30d ? (
          <>
            <span className="tabular text-fg-2">{r.stats.accepted_30d ?? 0}</span> of <span className="tabular text-fg-2">{r.stats.submissions_30d}</span>{' '}
            accepted, 30 d
          </>
        ) : (
          'no submissions in 30 d'
        )}
      </div>
      <div className="order-5 flex items-center gap-5 sm:order-none">
        <label className="flex items-center gap-2 text-[12px] text-fg-2">
          <Switch checked={r.enabled} disabled={!admin || busy} label={`MBS enabled for ${r.repo}`} title={why} onChange={(v) => save({ enabled: v })} />
          Enabled
        </label>
        <label className={cn('flex items-center gap-2 text-[12px]', r.enabled ? 'text-fg-2' : 'text-subtle')}>
          <Switch
            checked={r.artifact_deploy}
            disabled={!admin || busy || !r.enabled}
            label={`Artifact deploy for ${r.repo}`}
            title={why ?? (!r.enabled ? 'Enable MBS first' : 'Deploys pull the verified release binary instead of compiling')}
            onChange={(v) => save({ artifact_deploy: v })}
          />
          Artifact deploy
        </label>
      </div>
      {set.isError && !isForbidden(set.error) && (
        <Notice tone="fail" className="order-5 col-span-full" onDismiss={() => set.reset()}>
          Could not save {repoShortName(r.repo)}: {(set.error as Error).message}
        </Notice>
      )}
    </li>
  )
}

function AddRepo({ onForbidden }: { onForbidden: () => void }) {
  const id = useId()
  const set = useSetRepo()
  const [name, setName] = useState('Exowatt-Labs/')
  const [base, setBase] = useState('main')
  const valid = /^[A-Za-z0-9-]+\/[A-Za-z0-9._-]+$/.test(name.trim())
  const submit = (e: FormEvent) => {
    e.preventDefault()
    if (!valid) return
    set.mutate(
      { repo: name.trim(), enabled: true, base_branch: base.trim() || 'main', artifact_deploy: false },
      { onSuccess: () => setName('Exowatt-Labs/'), onError: (er) => isForbidden(er) && onForbidden() },
    )
  }
  return (
    <form onSubmit={submit} className="flex min-w-0 flex-wrap items-end gap-3 border-t border-border px-4 py-3.5">
      <label htmlFor={`${id}-r`} className="flex min-w-0 flex-[1_1_16rem] flex-col gap-1 text-[12px] text-muted">
        Opt in another repository
        <input id={`${id}-r`} className="mbs-input mono" value={name} onChange={(e) => setName(e.target.value)} spellCheck={false} />
      </label>
      <label htmlFor={`${id}-b`} className="flex w-32 flex-col gap-1 text-[12px] text-muted">
        Base branch
        <input id={`${id}-b`} className="mbs-input mono" value={base} onChange={(e) => setBase(e.target.value)} spellCheck={false} />
      </label>
      <ActionButton type="submit" disabled={!valid || set.isPending} className="h-[30px] px-3">
        <Plus className="h-3.5 w-3.5" aria-hidden />
        Opt in
      </ActionButton>
      {set.isError && !isForbidden(set.error) && (
        <Notice tone="fail" className="w-full" onDismiss={() => set.reset()}>
          {(set.error as Error).message}
        </Notice>
      )}
    </form>
  )
}

/** `/mbs/repos` — which repositories MBS verifies, and whether deploys pull its artifact. */
export function MbsReposPage() {
  const repos = useMbsRepos()
  const me = useMbsMe()
  const admin = !!me.data?.admin
  const [forbidden, setForbidden] = useState(false)
  const list = [...(repos.data ?? [])].sort((a, b) => Number(b.enabled) - Number(a.enabled) || a.repo.localeCompare(b.repo))
  return (
    <MbsPage>
      <p className="mb-4 text-[13px] text-fg-2">
        Enabled + <code className="mono text-[12px]">.mbs/pipeline.json</code> on the base branch, then label a PR{' '}
        <code className="mono text-[12px]">mbs</code>.{' '}
        <span className="text-muted" title="The repo's deploy pulls the verified release binary instead of compiling.">
          Artifact deploy: ship the verified binary.
        </span>
      </p>
      {!me.isLoading && !admin && (
        <Notice tone="warn" className="mb-4">
          <span className="inline-flex items-center gap-1.5">
            <Lock className="h-3.5 w-3.5" aria-hidden />
            You can see opt-in, but only cicd admins can change it.
          </span>
        </Notice>
      )}
      {forbidden && (
        <Notice tone="fail" className="mb-4" onDismiss={() => setForbidden(false)}>
          The server refused the change (403): only cicd admins can change opt-in.
        </Notice>
      )}
      {repos.isError ? (
        <LoadError error={repos.error} what="repositories" onRetry={() => void repos.refetch()} />
      ) : (
        <Panel title="Repositories" aside={repos.data ? <span>{list.filter((r) => r.enabled).length} of {list.length} enabled</span> : undefined}>
          {repos.isLoading ? (
            <div className="space-y-2 p-4">
              <Skeleton className="h-12 w-full" />
              <Skeleton className="h-12 w-full" />
            </div>
          ) : list.length ? (
            <ul className="divide-y divide-row">
              {list.map((r) => (
                <RepoRow key={r.repo} r={r} admin={admin} onForbidden={() => setForbidden(true)} />
              ))}
            </ul>
          ) : (
            <Empty>No repositories yet.</Empty>
          )}
          {admin && <AddRepo onForbidden={() => setForbidden(true)} />}
        </Panel>
      )}
    </MbsPage>
  )
}
