// HTTP routing for Devvit triggers, the retry job, and settings validation.

import {once} from 'node:events'
import type {IncomingMessage, ServerResponse} from 'node:http'
import {scheduler, settings} from '@devvit/web/server'
import type {
  SettingsValidationResponse,
  TriggerResponse,
} from '@devvit/web/shared'
import {handle, TRANSIENT_RETRY_MS} from './engine.ts'
import {log} from './log.ts'
import {
  appUsername,
  asT1,
  asT3,
  dryRunExecutor,
  type ItemRef,
  isTransient,
  liveExecutor,
  loadAuthor,
  loadItem,
  loadModerators,
} from './reddit.ts'
import {appliesTo, type Rule} from './rules.ts'
import {countError, parseSettings, rulesError} from './settings.ts'
import {redisLedger, withItemLock} from './store.ts'

/** Same limit as MAX_RETRY_ATTEMPTS in runner.py. */
export const MAX_ATTEMPTS = 5
export const RETRY_JOB = 'miku-retry'

export const Endpoint = {
  PostSubmit: '/internal/triggers/post-submit',
  PostUpdate: '/internal/triggers/post-update',
  PostReport: '/internal/triggers/post-report',
  CommentSubmit: '/internal/triggers/comment-submit',
  CommentUpdate: '/internal/triggers/comment-update',
  CommentReport: '/internal/triggers/comment-report',
  AutomodFilterPost: '/internal/triggers/automod-filter-post',
  AutomodFilterComment: '/internal/triggers/automod-filter-comment',
  ModMail: '/internal/triggers/modmail',
  Retry: '/internal/scheduler/retry',
  ValidateRules: '/internal/settings/validate-rules',
  ValidateCap: '/internal/settings/validate-cap',
  ValidateModmailAge: '/internal/settings/validate-modmail-age',
} as const

type RetryData = {ref: ItemRef; attempt: number}

export async function onReq(
  req: IncomingMessage,
  rsp: ServerResponse,
): Promise<void> {
  try {
    const body = req.method === 'POST' ? await readJson(req) : undefined
    const result = await route(req.url ?? '', body)
    writeJson(
      result === undefined ? 404 : 200,
      result ?? {error: 'not found'},
      rsp,
    )
  } catch (err) {
    log('error', 'server error', {
      error: err instanceof Error ? err.stack : String(err),
    })
    writeJson(500, {error: 'server error'}, rsp)
  }
}

async function route(url: string, body: unknown): Promise<object | undefined> {
  switch (url) {
    case Endpoint.PostSubmit: {
      const id = nestedId(body, 'post')
      return trigger(
        id
          ? {kind: 'submission', source: 'submission', id: asT3(id)}
          : undefined,
      )
    }
    case Endpoint.PostUpdate: {
      const id = nestedId(body, 'post')
      return trigger(
        id ? {kind: 'submission', source: 'edited', id: asT3(id)} : undefined,
      )
    }
    case Endpoint.PostReport: {
      const id = nestedId(body, 'post')
      return trigger(
        id ? {kind: 'submission', source: 'reports', id: asT3(id)} : undefined,
      )
    }
    case Endpoint.AutomodFilterPost: {
      const id = nestedId(body, 'post')
      return trigger(
        id ? {kind: 'submission', source: 'modqueue', id: asT3(id)} : undefined,
      )
    }
    case Endpoint.CommentSubmit: {
      const id = nestedId(body, 'comment')
      return trigger(
        id ? {kind: 'comment', source: 'comment', id: asT1(id)} : undefined,
      )
    }
    case Endpoint.CommentUpdate: {
      const id = nestedId(body, 'comment')
      return trigger(
        id ? {kind: 'comment', source: 'edited', id: asT1(id)} : undefined,
      )
    }
    case Endpoint.CommentReport: {
      const id = nestedId(body, 'comment')
      return trigger(
        id ? {kind: 'comment', source: 'reports', id: asT1(id)} : undefined,
      )
    }
    case Endpoint.AutomodFilterComment: {
      const id = nestedId(body, 'comment')
      return trigger(
        id ? {kind: 'comment', source: 'modqueue', id: asT1(id)} : undefined,
      )
    }
    case Endpoint.ModMail: {
      const id = field(body, 'conversationId')
      return trigger(id ? {kind: 'modmail', conversationId: id} : undefined)
    }
    case Endpoint.Retry: {
      const data = parseRetryData(
        typeof body === 'object' && body !== null && 'data' in body
          ? body.data
          : undefined,
      )
      if (data) await processRef(data.ref, data.attempt)
      else log('warn', 'retry job without usable data')
      return {}
    }
    case Endpoint.ValidateRules:
      return validation(rulesError(settingValue(body)))
    case Endpoint.ValidateCap:
      return validation(countError(settingValue(body), 'Hourly action cap'))
    case Endpoint.ValidateModmailAge:
      return validation(countError(settingValue(body), 'Modmail age limit'))
    default:
      return undefined
  }
}

async function trigger(ref: ItemRef | undefined): Promise<TriggerResponse> {
  if (ref) await processRef(ref, 1)
  return {}
}

/** SettingsValidationRequest.value. */
function settingValue(body: unknown): unknown {
  return typeof body === 'object' && body !== null && 'value' in body
    ? body.value
    : undefined
}

function field(body: unknown, key: string): string | undefined {
  if (typeof body !== 'object' || body === null || !(key in body)) {
    return undefined
  }
  const value: unknown = Reflect.get(body, key)
  return typeof value === 'string' && value ? value : undefined
}

/** The id of the post or comment snapshot in a trigger payload. */
function nestedId(body: unknown, key: 'post' | 'comment'): string | undefined {
  if (typeof body !== 'object' || body === null || !(key in body)) {
    return undefined
  }
  return field(Reflect.get(body, key), 'id')
}

function validation(error: string | undefined): SettingsValidationResponse {
  return error === undefined ? {success: true} : {success: false, error}
}

function couldApply(rules: Rule[], ref: ItemRef): boolean {
  const kind = ref.kind
  const source = ref.kind === 'modmail' ? 'modmail' : ref.source
  return rules.some(r => r.enabled && (r.on.has(kind) || r.on.has(source)))
}

/** Load the item, run the rules, and schedule a retry when the engine asks for one. */
export async function processRef(ref: ItemRef, attempt: number): Promise<void> {
  const now = Date.now()
  const parsed = parseSettings({
    dryRun: await settings.get('dryRun'),
    maxActionsPerHour: await settings.get('maxActionsPerHour'),
    modmailMaxAgeHours: await settings.get('modmailMaxAgeHours'),
    rules: await settings.get('rules'),
  })
  if (!parsed.ok) {
    // Fail closed. A broken rule set must not half-work.
    log('error', 'settings are invalid; doing nothing', {errors: parsed.errors})
    return
  }
  const config = parsed.settings
  if (!couldApply(config.rules, ref)) return

  let item: Awaited<ReturnType<typeof loadItem>>
  try {
    item = await loadItem(ref)
  } catch (err) {
    log('warn', 'could not load item', {
      ref,
      error: err instanceof Error ? err.message : String(err),
    })
    if (isTransient(err)) await scheduleRetry(ref, attempt, TRANSIENT_RETRY_MS)
    return
  }
  if (!item) return
  const loaded = item
  if (!config.rules.some(r => appliesTo(r, loaded))) return

  const me = await appUsername(now)
  const outcome = await withItemLock(item.dedupeId, now, () =>
    handle(
      loaded,
      {
        rules: config.rules,
        dryRun: config.dryRun,
        maxActionsPerHour: config.maxActionsPerHour,
        modmailMaxAgeHours: config.modmailMaxAgeHours,
        me,
      },
      {
        ledger: redisLedger,
        executor: config.dryRun ? dryRunExecutor : liveExecutor(me),
        loadAuthor: name => loadAuthor(name, Date.now()),
        moderators: sub => loadModerators(sub, Date.now()),
        now: Date.now,
        log,
      },
    ),
  )
  // Another delivery of the same event holds the lock. Check again shortly.
  const retryAfterMs = outcome.locked
    ? outcome.value.retryAfterMs
    : TRANSIENT_RETRY_MS
  if (retryAfterMs !== undefined)
    await scheduleRetry(ref, attempt, retryAfterMs)
}

async function scheduleRetry(
  ref: ItemRef,
  attempt: number,
  delayMs: number,
): Promise<void> {
  if (attempt >= MAX_ATTEMPTS) {
    log('error', 'giving up after max attempts', {ref, attempts: attempt})
    return
  }
  const data: RetryData = {ref, attempt: attempt + 1}
  await scheduler.runJob({
    name: RETRY_JOB,
    runAt: new Date(Date.now() + delayMs),
    data,
  })
}

export function parseRetryData(value: unknown): RetryData | undefined {
  if (typeof value !== 'object' || value === null) return undefined
  if (!('attempt' in value) || !('ref' in value)) return undefined
  const {attempt, ref} = value
  if (typeof attempt !== 'number' || typeof ref !== 'object' || ref === null) {
    return undefined
  }
  if (!('kind' in ref)) return undefined
  if (ref.kind === 'modmail') {
    return 'conversationId' in ref && typeof ref.conversationId === 'string'
      ? {ref: {kind: 'modmail', conversationId: ref.conversationId}, attempt}
      : undefined
  }
  if (!('id' in ref) || !('source' in ref) || typeof ref.id !== 'string') {
    return undefined
  }
  const source = ref.source
  if (
    source !== 'submission' &&
    source !== 'comment' &&
    source !== 'modqueue' &&
    source !== 'reports' &&
    source !== 'edited'
  ) {
    return undefined
  }
  if (ref.kind === 'submission') {
    return {ref: {kind: 'submission', source, id: asT3(ref.id)}, attempt}
  }
  if (ref.kind === 'comment') {
    return {ref: {kind: 'comment', source, id: asT1(ref.id)}, attempt}
  }
  return undefined
}

async function readJson(req: IncomingMessage): Promise<unknown> {
  const chunks: Uint8Array[] = []
  req.on('data', chunk => chunks.push(chunk))
  await once(req, 'end')
  const text = `${Buffer.concat(chunks)}`
  return text ? JSON.parse(text) : undefined
}

function writeJson(status: number, json: object, rsp: ServerResponse): void {
  const body = JSON.stringify(json)
  rsp.writeHead(status, {
    'Content-Length': Buffer.byteLength(body),
    'Content-Type': 'application/json',
  })
  rsp.end(body)
}
