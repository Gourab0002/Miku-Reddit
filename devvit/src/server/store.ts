// Redis-backed Ledger. Replaces the SQLite actions table from state.py.

import {redis} from '@devvit/web/server'
import type {ActionKey, ActionResult, Ledger} from './engine.ts'

const DAY_MS = 24 * 3600 * 1000
/** Successes stop repeats, so they live longer than failures. */
const SUCCESS_TTL_MS = 90 * DAY_MS
/** Matches the Python bot, which pruned failed rows after 30 days. */
const FAILURE_TTL_MS = 30 * DAY_MS
const CAP_KEY = 'miku:cap'

type Row = {
  state: 'ok' | 'skipped' | 'failed'
  transient: boolean
  /** Any attempt so far failed with a timeout or server error. */
  everTransient: boolean
  at: number
}

function rowKey(key: ActionKey): string {
  const mode = key.dryRun ? 'dry' : 'live'
  return `miku:act:${mode}:${key.dedupeId}:${key.rule}:${key.index}:${key.fingerprint}`
}

function parseRow(text: string | undefined): Row | undefined {
  if (!text) return undefined
  try {
    const value: unknown = JSON.parse(text)
    if (
      typeof value === 'object' &&
      value !== null &&
      'state' in value &&
      'at' in value &&
      (value.state === 'ok' ||
        value.state === 'skipped' ||
        value.state === 'failed') &&
      typeof value.at === 'number'
    ) {
      const transient = 'transient' in value && value.transient === true
      const everTransient =
        'everTransient' in value && value.everTransient === true
      return {state: value.state, transient, everTransient, at: value.at}
    }
  } catch {
    // A corrupt row is treated as missing.
  }
  return undefined
}

async function read(key: ActionKey): Promise<Row | undefined> {
  return parseRow(await redis.get(rowKey(key)))
}

export const redisLedger: Ledger = {
  async succeeded(key) {
    const row = await read(key)
    return row?.state === 'ok' || row?.state === 'skipped'
  },
  async failedSince(key, sinceMs) {
    const row = await read(key)
    return row?.state === 'failed' && !row.transient && row.at >= sinceMs
  },
  async hadTransientFailure(key) {
    return (await read(key))?.everTransient ?? false
  },
  async record(key, result: ActionResult, atMs) {
    const previous = await read(key)
    const transient = result.kind === 'failed' && result.transient
    const row: Row = {
      state: result.kind,
      transient,
      everTransient: transient || (previous?.everTransient ?? false),
      at: atMs,
    }
    const ttl = result.kind === 'failed' ? FAILURE_TTL_MS : SUCCESS_TTL_MS
    await redis.set(rowKey(key), JSON.stringify(row), {
      expiration: new Date(atMs + ttl),
    })
    if (result.kind === 'ok' && !key.dryRun) {
      await redis.zAdd(CAP_KEY, {
        member: `${atMs}:${rowKey(key)}`,
        score: atMs,
      })
    }
  },
  async liveActionsSince(sinceMs) {
    await redis.zRemRangeByScore(CAP_KEY, 0, sinceMs - 1)
    return redis.zCard(CAP_KEY)
  },
}

/**
 * Hold a short per-item lock. Triggers can arrive twice and run at the same
 * time, and two runs of one rule could post the same reply twice.
 */
export async function withItemLock<T>(
  dedupeId: string,
  nowMs: number,
  run: () => Promise<T>,
): Promise<{locked: true; value: T} | {locked: false}> {
  const key = `miku:lock:${dedupeId}`
  const token = `${nowMs}:${Math.random().toString(36).slice(2)}`
  await redis.set(key, token, {nx: true, expiration: new Date(nowMs + 60_000)})
  if ((await redis.get(key)) !== token) return {locked: false}
  try {
    return {locked: true, value: await run()}
  } finally {
    if ((await redis.get(key)) === token) await redis.del(key)
  }
}

/** Read-through JSON cache with a TTL. A loader that returns undefined is not cached. */
export async function cached<T>(
  key: string,
  ttlMs: number,
  nowMs: number,
  parse: (value: unknown) => T | undefined,
  load: () => Promise<T | undefined>,
): Promise<T | undefined> {
  const hit = await redis.get(key)
  if (hit) {
    try {
      const value = parse(JSON.parse(hit))
      if (value !== undefined) return value
    } catch {
      // Fall through and reload.
    }
  }
  const value = await load()
  if (value !== undefined) {
    await redis.set(key, JSON.stringify(value), {
      expiration: new Date(nowMs + ttlMs),
    })
  }
  return value
}
