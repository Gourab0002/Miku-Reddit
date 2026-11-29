import type {
  ActionKey,
  ActionResult,
  EngineConfig,
  EngineDeps,
  Executor,
  Ledger,
} from '../server/engine.ts'
import {
  type Action,
  type AuthorInfo,
  DEFAULT_RULES,
  type Item,
  parseRules,
  type Rule,
} from '../server/rules.ts'

export const NOW = Date.UTC(2026, 10, 29, 12, 0, 0)

export function item(overrides: Partial<Item> = {}): Item {
  return {
    source: 'submission',
    kind: 'submission',
    id: 't3_abc',
    dedupeId: 't3_abc',
    subreddit: 'FC2_fans',
    author: 'someone',
    title: 'Hello',
    body: '',
    domain: '',
    url: 'https://www.reddit.com/r/FC2_fans/comments/abc/hello/',
    permalink: 'https://www.reddit.com/r/FC2_fans/comments/abc/hello/',
    createdUtc: NOW / 1000 - 60,
    reportCount: 0,
    isSelf: true,
    over18: false,
    linkFlairText: '',
    removed: false,
    approved: false,
    locked: false,
    modmailInternal: false,
    modmailFromParticipant: false,
    ...overrides,
  }
}

export function rules(raw: unknown = DEFAULT_RULES): Rule[] {
  const parsed = parseRules(raw)
  if (parsed.errors.length > 0) throw Error(parsed.errors.join('\n'))
  return parsed.rules
}

/** In-memory Ledger with the same semantics as the Redis one. */
export class MemoryLedger implements Ledger {
  rows = new Map<
    string,
    {result: ActionResult; at: number; everTransient: boolean}
  >()
  live: number[] = []

  #key(k: ActionKey): string {
    return JSON.stringify([
      k.dryRun,
      k.dedupeId,
      k.rule,
      k.index,
      k.fingerprint,
    ])
  }
  async succeeded(k: ActionKey) {
    const kind = this.rows.get(this.#key(k))?.result.kind
    return kind === 'ok' || kind === 'skipped'
  }
  async failedSince(k: ActionKey, since: number) {
    const row = this.rows.get(this.#key(k))
    return (
      row?.result.kind === 'failed' && !row.result.transient && row.at >= since
    )
  }
  async hadTransientFailure(k: ActionKey) {
    return this.rows.get(this.#key(k))?.everTransient ?? false
  }
  async record(k: ActionKey, result: ActionResult, at: number) {
    const transient = result.kind === 'failed' && result.transient
    const everTransient =
      transient || (this.rows.get(this.#key(k))?.everTransient ?? false)
    this.rows.set(this.#key(k), {result, at, everTransient})
    if (result.kind === 'ok' && !k.dryRun) this.live.push(at)
  }
  async liveActionsSince(since: number) {
    return this.live.filter(t => t >= since).length
  }
}

export type Call = {action: Action['name']; item: string; retry: boolean}

/** Records every call. `fail` decides the result per action name. */
export class FakeExecutor implements Executor {
  calls: Call[] = []
  fail = new Map<string, ActionResult>()

  async execute(action: Action, it: Item, options: {retry: boolean}) {
    this.calls.push({action: action.name, item: it.id, retry: options.retry})
    return this.fail.get(action.name) ?? {kind: 'ok', detail: action.name}
  }
}

export type Harness = {
  config: EngineConfig
  deps: EngineDeps
  ledger: MemoryLedger
  executor: FakeExecutor
  clock: {now: number}
  logs: {level: string; message: string; fields: Record<string, unknown>}[]
}

export function harness(
  options: {
    rules?: Rule[]
    dryRun?: boolean
    maxActionsPerHour?: number
    author?: AuthorInfo
    moderators?: ReadonlySet<string> | undefined
  } = {},
): Harness {
  const ledger = new MemoryLedger()
  const executor = new FakeExecutor()
  const clock = {now: NOW}
  const logs: Harness['logs'] = []
  const author: AuthorInfo = options.author ?? {
    kind: 'found',
    createdUtc: NOW / 1000 - 365 * 86400,
    commentKarma: 500,
    linkKarma: 500,
  }
  return {
    config: {
      rules: options.rules ?? rules(),
      dryRun: options.dryRun ?? false,
      maxActionsPerHour: options.maxActionsPerHour ?? 120,
      modmailMaxAgeHours: 48,
      me: 'miku01-bot',
    },
    deps: {
      ledger,
      executor,
      loadAuthor: async () => author,
      moderators: async () =>
        'moderators' in options ? options.moderators : new Set(['a_mod']),
      now: () => clock.now,
      log: (level, message, fields = {}) => logs.push({level, message, fields}),
    },
    ledger,
    executor,
    clock,
    logs,
  }
}
