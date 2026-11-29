// Decide which rules match an item and run their actions once.
// A port of src/reddit_mod/engine.py. Storage and Reddit calls come in
// through the Ledger and Executor interfaces, so this file has no Devvit imports.

import {
  type Action,
  type AuthorInfo,
  appliesTo,
  type Item,
  matches,
  needsAuthor,
  type Rule,
} from './rules.ts'

/** A failed action blocks a retry for this long, like PERMANENT_RETRY in Python. */
export const PERMANENT_RETRY_MS = 15 * 60 * 1000
export const TRANSIENT_RETRY_MS = 30 * 1000
export const CAP_RETRY_MS = 60 * 1000

export type ActionResult =
  | {kind: 'ok'; detail: string}
  /** Counts as settled, but not as an action against the hourly cap. */
  | {kind: 'skipped'; detail: string}
  | {kind: 'failed'; error: string; transient: boolean}

export type ActionKey = {
  dedupeId: string
  rule: string
  index: number
  fingerprint: string
  dryRun: boolean
}

export interface Ledger {
  /** An ok or skipped row exists. */
  succeeded(key: ActionKey): Promise<boolean>
  /** A permanent failure was recorded at or after sinceMs. */
  failedSince(key: ActionKey, sinceMs: number): Promise<boolean>
  /** The last attempt failed with a timeout or server error. */
  hadTransientFailure(key: ActionKey): Promise<boolean>
  record(key: ActionKey, result: ActionResult, atMs: number): Promise<void>
  /** Live, non-skipped successful actions at or after sinceMs. */
  liveActionsSince(sinceMs: number): Promise<number>
}

export interface Executor {
  execute(
    action: Action,
    item: Item,
    options: {retry: boolean},
  ): Promise<ActionResult>
}

export type Logger = (
  level: 'info' | 'warn' | 'error',
  message: string,
  fields?: Record<string, unknown>,
) => void

export type EngineConfig = {
  rules: Rule[]
  dryRun: boolean
  /** 0 means no cap. Dry runs are never capped. */
  maxActionsPerHour: number
  /** 0 means no age limit. */
  modmailMaxAgeHours: number
  /** The app account's username, so the app never acts on its own content. */
  me: string | undefined
}

export type EngineDeps = {
  ledger: Ledger
  executor: Executor
  loadAuthor: (username: string) => Promise<AuthorInfo>
  /** Lowercase moderator names, or undefined when the list could not be read. */
  moderators: (subreddit: string) => Promise<ReadonlySet<string> | undefined>
  now: () => number
  log: Logger
}

export type HandleResult = {
  /** How many rules ran actions. */
  attempted: number
  /** Set when the item should be handled again after this many ms. */
  retryAfterMs: number | undefined
}

type RuleOutcome = 'ok' | 'transient' | 'permanent' | 'cap'

export async function handle(
  item: Item,
  config: EngineConfig,
  deps: EngineDeps,
): Promise<HandleResult> {
  const rules = config.rules.filter(r => r.enabled)
  let retryAfterMs: number | undefined
  const markRetry = (ms: number) => {
    if (retryAfterMs === undefined || ms < retryAfterMs) retryAfterMs = ms
  }

  if (isOwnContent(item, config.me)) return {attempted: 0, retryAfterMs}
  if (await isOtherModerator(item, config.me, deps)) {
    return {attempted: 0, retryAfterMs}
  }
  if (!freshEnough(item, config.modmailMaxAgeHours, deps.now())) {
    return {attempted: 0, retryAfterMs}
  }

  let author: AuthorInfo | undefined
  if (rules.some(r => needsAuthor(r) && appliesTo(r, item))) {
    author = item.author ? await deps.loadAuthor(item.author) : undefined
    if (author?.kind === 'failed') {
      // An age or karma rule must not pass just because the account lookup failed.
      markRetry(TRANSIENT_RETRY_MS)
      return {attempted: 0, retryAfterMs}
    }
  }

  const keyFor = (rule: Rule, action: Action): ActionKey => ({
    dedupeId: item.dedupeId,
    rule: rule.name,
    index: action.index,
    fingerprint: action.fingerprint,
    dryRun: config.dryRun,
  })
  const failedRecently = (key: ActionKey) =>
    deps.ledger.failedSince(key, deps.now() - PERMANENT_RETRY_MS)
  const overCap = async () => {
    if (config.dryRun || config.maxActionsPerHour <= 0) return false
    const count = await deps.ledger.liveActionsSince(deps.now() - 3600_000)
    return count >= config.maxActionsPerHour
  }

  const runRule = async (rule: Rule): Promise<RuleOutcome> => {
    for (const action of rule.actions) {
      const key = keyFor(rule, action)
      if (await deps.ledger.succeeded(key)) continue
      // This action failed and is still in cooldown. Later actions, such as
      // the public reply, wait until this one succeeds.
      if (await failedRecently(key)) return 'permanent'
      if (await overCap()) return 'cap'
      const retry = await deps.ledger.hadTransientFailure(key)
      const result = await deps.executor.execute(action, item, {retry})
      await deps.ledger.record(key, result, deps.now())
      const fields = {
        rule: rule.name,
        action: action.name,
        item: item.id,
        subreddit: item.subreddit,
        dryRun: config.dryRun,
      }
      if (result.kind !== 'failed') {
        deps.log('info', config.dryRun ? 'dry-run' : 'acted', {
          ...fields,
          detail: result.detail,
          skipped: result.kind === 'skipped',
        })
        continue
      }
      deps.log('error', 'failed', {...fields, error: result.error})
      // Transient errors are retried soon. Permanent errors wait out the
      // cooldown so a missing permission cannot hot-loop on the same item.
      return result.transient ? 'transient' : 'permanent'
    }
    return 'ok'
  }

  let attempted = 0
  for (const rule of rules) {
    if (!appliesTo(rule, item)) continue
    if (!matches(rule, item, author, deps.now() / 1000)) continue
    const unsettled: Action[] = []
    for (const action of rule.actions) {
      if (!(await deps.ledger.succeeded(keyFor(rule, action)))) {
        unsettled.push(action)
      }
    }
    const next = unsettled[0]
    if (next === undefined) {
      if (rule.stopAfterMatch) break
      continue
    }
    if (await failedRecently(keyFor(rule, next))) {
      // The next action is the one that failed. Do not run anything after it.
      markRetry(PERMANENT_RETRY_MS)
      if (rule.stopAfterMatch) break
      continue
    }
    if (await overCap()) {
      markRetry(CAP_RETRY_MS)
      deps.log('warn', 'hourly action cap reached', {
        cap: config.maxActionsPerHour,
        rule: rule.name,
        item: item.id,
      })
      break
    }
    deps.log('info', 'match', {
      rule: rule.name,
      kind: item.kind,
      source: item.source,
      item: item.id,
      subreddit: item.subreddit,
    })
    const outcome = await runRule(rule)
    attempted += 1
    if (outcome === 'transient') markRetry(TRANSIENT_RETRY_MS)
    else if (outcome === 'permanent') markRetry(PERMANENT_RETRY_MS)
    else if (outcome === 'cap') markRetry(CAP_RETRY_MS)
    if (outcome === 'transient' || outcome === 'cap' || rule.stopAfterMatch) {
      break
    }
  }
  return {attempted, retryAfterMs}
}

function isOwnContent(item: Item, me: string | undefined): boolean {
  // A removal reply that matches the same rule would queue another reply.
  if (item.kind === 'modmail' || !me || !item.author) return false
  return item.author.toLowerCase() === me.toLowerCase()
}

async function isOtherModerator(
  item: Item,
  me: string | undefined,
  deps: EngineDeps,
): Promise<boolean> {
  // Other moderators are left for a person to handle.
  if (!item.author || !item.subreddit) return false
  if (me && item.author.toLowerCase() === me.toLowerCase()) return false
  const names = await deps.moderators(item.subreddit)
  return names?.has(item.author.toLowerCase()) ?? false
}

function freshEnough(item: Item, maxAgeHours: number, nowMs: number): boolean {
  if (item.kind !== 'modmail' || maxAgeHours <= 0) return true
  if (item.createdUtc <= 0) return false
  return nowMs / 1000 - item.createdUtc <= maxAgeHours * 3600
}
