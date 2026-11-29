// Drives the real HTTP handler with Devvit's plugins replaced by in-memory
// fakes, the same way the Devvit hello-world template tests its server.

import assert from 'node:assert/strict'
import {createServer, type Server} from 'node:http'
import type {AddressInfo} from 'node:net'
import {after, before, beforeEach, test} from 'node:test'
import {
  type Context,
  reddit,
  redis,
  runWithContext,
  scheduler,
  settings,
} from '@devvit/web/server'
import {Endpoint, onReq, RETRY_JOB} from './server.ts'

type Calls = {name: string; args: unknown[]}[]

let server: Server
let base: string
const store = new Map<string, string>()
const zsets = new Map<string, Map<string, number>>()
let settingValues: Record<string, unknown> = {}
let calls: Calls = []
let logs: string[] = []
let failRemove: Error | undefined
let postDelayMs = 0

const post = {
  id: 't3_abc',
  permalink: '/r/FC2_fans/comments/abc/free_stuff/',
  url: 'https://www.bit.ly/xyz',
  subredditName: 'FC2_fans',
  authorName: 'spammer',
  title: 'free stuff',
  body: '',
  createdAt: new Date(),
  numberOfReports: 0,
  nsfw: false,
  flair: undefined,
  removed: false,
  spam: false,
  approved: false,
  locked: false,
  lock: async () => {
    calls.push({name: 'lock', args: []})
  },
}

function patch(target: object, key: string, value: unknown): void {
  Reflect.set(target, key, value)
}

before(async () => {
  patch(redis, 'get', async (k: string) => store.get(k))
  patch(redis, 'set', async (k: string, v: string, o?: {nx?: boolean}) => {
    if (o?.nx && store.has(k)) return ''
    store.set(k, v)
    return 'OK'
  })
  patch(redis, 'del', async (...keys: string[]) => {
    for (const k of keys) store.delete(k)
  })
  patch(
    redis,
    'zAdd',
    async (k: string, ...m: {member: string; score: number}[]) => {
      const z = zsets.get(k) ?? new Map<string, number>()
      for (const {member, score} of m) z.set(member, score)
      zsets.set(k, z)
      return m.length
    },
  )
  patch(
    redis,
    'zRemRangeByScore',
    async (k: string, min: number, max: number) => {
      const z = zsets.get(k)
      for (const [m, s] of z ?? []) if (s >= min && s <= max) z?.delete(m)
      return 0
    },
  )
  patch(redis, 'zCard', async (k: string) => zsets.get(k)?.size ?? 0)
  patch(settings, 'get', async (k: string) => settingValues[k])
  patch(scheduler, 'runJob', async (job: unknown) => {
    calls.push({name: 'runJob', args: [job]})
    return 'job1'
  })
  patch(reddit, 'getPostById', async () => {
    await new Promise(resolve => setTimeout(resolve, postDelayMs))
    return post
  })
  patch(reddit, 'getUserByUsername', async () => ({
    createdAt: new Date(Date.now() - 365 * 86400_000),
    commentKarma: 50,
    linkKarma: 50,
  }))
  patch(reddit, 'getAppUser', async () => ({username: 'miku01-bot'}))
  patch(reddit, 'getModerators', () => ({
    all: async () => [{username: 'a_mod'}],
  }))
  patch(reddit, 'remove', async (...args: unknown[]) => {
    calls.push({name: 'remove', args})
    if (failRemove) throw failRemove
  })
  patch(reddit, 'addRemovalNote', async (...args: unknown[]) => {
    calls.push({name: 'addRemovalNote', args})
  })
  patch(reddit, 'submitComment', async (...args: unknown[]) => {
    calls.push({name: 'submitComment', args})
    return {
      distinguish: async (sticky: boolean) => {
        calls.push({name: 'distinguish', args: [sticky]})
      },
      lock: async () => {},
    }
  })
  patch(console, 'info', (line: string) => logs.push(line))
  patch(console, 'warn', (line: string) => logs.push(line))
  patch(console, 'error', (line: string) => logs.push(line))

  server = createServer((req, rsp) =>
    runWithContext(
      {appName: 'miku01-bot', subredditName: 'FC2_fans'} as unknown as Context,
      () => onReq(req, rsp),
    ),
  )
  await new Promise<void>(resolve => server.listen(0, '127.0.0.1', resolve))
  base = `http://127.0.0.1:${(server.address() as AddressInfo).port}`
})

after(async () => {
  await new Promise<void>((resolve, reject) =>
    server.close(err => (err ? reject(err) : resolve())),
  )
})

beforeEach(() => {
  store.clear()
  zsets.clear()
  settingValues = {}
  calls = []
  logs = []
  failRemove = undefined
  postDelayMs = 0
})

async function send(path: string, body: unknown): Promise<Response> {
  return fetch(`${base}${path}`, {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify(body),
  })
}

const submit = () =>
  send(Endpoint.PostSubmit, {type: 'PostSubmit', post: {id: 't3_abc'}})

const logged = (msg: string) =>
  logs.map(l => JSON.parse(l)).filter(l => l.msg === msg)

test('a new post in dry run is logged and Reddit is not changed', async () => {
  const rsp = await submit()
  assert.equal(rsp.status, 200)
  assert.deepEqual(
    logged('dry-run').map(l => l.action),
    ['remove', 'lock', 'reply'],
  )
  assert.match(
    logged('dry-run')[2]?.detail ?? '',
    /links from bit\.ly are not allowed in r\/FC2_fans/,
  )
  assert.deepEqual(calls, [])
  // A second delivery of the same event logs nothing new.
  await submit()
  assert.equal(logged('dry-run').length, 3)
})

test('live mode removes, locks, and replies as the app', async () => {
  settingValues = {dryRun: false}
  await submit()
  assert.deepEqual(
    calls.map(c => c.name),
    ['remove', 'addRemovalNote', 'lock', 'submitComment', 'distinguish'],
  )
  assert.deepEqual(calls[0]?.args, ['t3_abc', false])
  assert.deepEqual(calls[3]?.args, [
    {
      id: 't3_abc',
      text: 'Removed: links from bit.ly are not allowed in r/FC2_fans.',
      runAs: 'APP',
    },
  ])
})

test('a failed removal schedules a retry and posts no reply', async () => {
  settingValues = {dryRun: false}
  failRemove = Error('403 Forbidden')
  const startedAt = Date.now()
  await submit()
  assert.deepEqual(
    calls.map(c => c.name),
    ['remove', 'runJob'],
  )
  const job = calls[1]?.args[0] as {name: string; runAt: Date; data: unknown}
  assert.equal(job.name, RETRY_JOB)
  assert.ok(job.runAt.getTime() - startedAt >= 15 * 60 * 1000 - 1000)
  assert.deepEqual(job.data, {
    ref: {kind: 'submission', source: 'submission', id: 't3_abc'},
    attempt: 2,
  })
})

test('the retry job gives up after five attempts', async () => {
  settingValues = {dryRun: false}
  failRemove = Error('503 Service Unavailable')
  await send(Endpoint.Retry, {
    name: RETRY_JOB,
    data: {
      ref: {kind: 'submission', source: 'submission', id: 't3_abc'},
      attempt: 5,
    },
  })
  assert.deepEqual(
    calls.map(c => c.name),
    ['remove'],
  )
  assert.equal(logged('giving up after max attempts').length, 1)
})

test('broken rules stop the app instead of half-working', async () => {
  settingValues = {dryRun: false, rules: '[{"name": "x"}]'}
  await submit()
  assert.deepEqual(calls, [])
  assert.equal(logged('settings are invalid; doing nothing').length, 1)
})

test('the rules setting is validated before it is saved', async () => {
  const bad = await (
    await send(Endpoint.ValidateRules, {value: '{nope', isEditing: true})
  ).json()
  assert.equal(Reflect.get(Object(bad), 'success'), false)
  const good = await (
    await send(Endpoint.ValidateRules, {value: '[]', isEditing: true})
  ).json()
  assert.deepEqual(good, {success: true})
})

test('two deliveries at once post one reply', async () => {
  settingValues = {dryRun: false}
  // Both requests are inside the handler at the same time.
  postDelayMs = 20
  await Promise.all([submit(), submit()])
  assert.equal(calls.filter(c => c.name === 'submitComment').length, 1)
  assert.equal(calls.filter(c => c.name === 'remove').length, 1)
  // The loser of the race checks again later instead of dropping the event.
  assert.equal(calls.filter(c => c.name === 'runJob').length, 1)
})
