import assert from 'node:assert/strict'
import {test} from 'node:test'
import {harness, item, NOW, rules} from '../test/fixtures.ts'
import {
  CAP_RETRY_MS,
  handle,
  PERMANENT_RETRY_MS,
  TRANSIENT_RETRY_MS,
} from './engine.ts'

const spamLink = (overrides = {}) =>
  item({domain: 'bit.ly', isSelf: false, title: 'free stuff?', ...overrides})

test('dry run logs every action once and changes nothing twice', async () => {
  const h = harness({dryRun: true})
  const first = await handle(spamLink(), h.config, h.deps)
  assert.equal(first.attempted, 1)
  assert.deepEqual(
    h.executor.calls.map(c => c.action),
    ['remove', 'lock', 'reply'],
  )
  assert.ok(h.logs.some(l => l.message === 'dry-run'))
  // A duplicate trigger delivery does nothing.
  const second = await handle(spamLink(), h.config, h.deps)
  assert.equal(second.attempted, 0)
  assert.equal(h.executor.calls.length, 3)
})

test('dry-run records do not block a later live run', async () => {
  const h = harness({dryRun: true})
  await handle(spamLink(), h.config, h.deps)
  const live = {...h.config, dryRun: false}
  await handle(spamLink(), live, h.deps)
  assert.equal(h.executor.calls.length, 6)
})

test('first matching rule wins unless stop_after_match is false', async () => {
  const h = harness()
  await handle(spamLink(), h.config, h.deps)
  // The title ends in "?", but blocked-domain matched first.
  assert.ok(!h.executor.calls.some(c => c.action === 'flair'))

  const keepGoing = rules([
    {
      name: 'a',
      on: ['submission'],
      when: {domain_in: ['bit.ly']},
      stop_after_match: false,
      actions: ['lock'],
    },
    {
      name: 'b',
      on: ['submission'],
      when: {title_regex: '\\?$'},
      actions: [{flair: {text: 'Question'}}],
    },
  ])
  const h2 = harness({rules: keepGoing})
  const result = await handle(spamLink(), h2.config, h2.deps)
  assert.equal(result.attempted, 2)
  assert.deepEqual(
    h2.executor.calls.map(c => c.action),
    ['lock', 'flair'],
  )
})

test('a failed removal blocks the public reply until it succeeds', async () => {
  const h = harness()
  h.executor.fail.set('remove', {
    kind: 'failed',
    error: '403',
    transient: false,
  })
  const first = await handle(spamLink(), h.config, h.deps)
  assert.equal(first.retryAfterMs, PERMANENT_RETRY_MS)
  assert.deepEqual(
    h.executor.calls.map(c => c.action),
    ['remove'],
  )

  // Seen again inside the cooldown, for example from a report: still no reply.
  h.clock.now += 60_000
  await handle(spamLink({source: 'reports'}), h.config, h.deps)
  assert.deepEqual(
    h.executor.calls.map(c => c.action),
    ['remove'],
  )

  // After the cooldown the removal is tried again, then the rest runs.
  h.executor.fail.clear()
  h.clock.now += PERMANENT_RETRY_MS
  const later = await handle(spamLink(), h.config, h.deps)
  assert.equal(later.retryAfterMs, undefined)
  assert.deepEqual(
    h.executor.calls.map(c => c.action),
    ['remove', 'remove', 'lock', 'reply'],
  )
})

test('a transient failure retries soon and tells the executor it is a retry', async () => {
  const h = harness()
  h.executor.fail.set('reply', {
    kind: 'failed',
    error: 'timeout',
    transient: true,
  })
  const first = await handle(spamLink(), h.config, h.deps)
  assert.equal(first.retryAfterMs, TRANSIENT_RETRY_MS)
  h.executor.fail.clear()
  await handle(spamLink(), h.config, h.deps)
  const replies = h.executor.calls.filter(c => c.action === 'reply')
  assert.deepEqual(
    replies.map(c => c.retry),
    [false, true],
  )
  // remove and lock already succeeded and are not repeated.
  assert.equal(h.executor.calls.filter(c => c.action === 'remove').length, 1)
})

test('the app never acts on its own content', async () => {
  const h = harness()
  await handle(spamLink({author: 'Miku01-Bot'}), h.config, h.deps)
  assert.equal(h.executor.calls.length, 0)
})

test('other moderators are left alone', async () => {
  const h = harness()
  await handle(spamLink({author: 'A_Mod'}), h.config, h.deps)
  assert.equal(h.executor.calls.length, 0)
  // If the moderator list cannot be read, the item is still handled.
  const h2 = harness({moderators: undefined})
  await handle(spamLink({author: 'A_Mod'}), h2.config, h2.deps)
  assert.equal(h2.executor.calls.length, 3)
})

test('a failed account lookup retries instead of letting the item through', async () => {
  const h = harness({author: {kind: 'failed'}})
  const result = await handle(item({title: 'buy followers'}), h.config, h.deps)
  assert.equal(result.retryAfterMs, TRANSIENT_RETRY_MS)
  assert.equal(h.executor.calls.length, 0)
})

test('young low-karma accounts are removed and told why', async () => {
  const h = harness({
    author: {
      kind: 'found',
      createdUtc: NOW / 1000 - 600,
      commentKarma: 1,
      linkKarma: 0,
    },
  })
  await handle(
    item({kind: 'comment', source: 'comment', id: 't1_x', dedupeId: 't1_x'}),
    h.config,
    h.deps,
  )
  assert.deepEqual(
    h.executor.calls.map(c => c.action),
    ['remove', 'reply'],
  )
})

test('the hourly cap stops live actions but never dry runs', async () => {
  const h = harness({maxActionsPerHour: 2})
  const result = await handle(spamLink(), h.config, h.deps)
  assert.equal(result.retryAfterMs, CAP_RETRY_MS)
  assert.deepEqual(
    h.executor.calls.map(c => c.action),
    ['remove', 'lock'],
  )
  // An hour later the reply goes out.
  h.clock.now += 3600_000 + 1
  await handle(spamLink(), h.config, h.deps)
  assert.deepEqual(
    h.executor.calls.map(c => c.action),
    ['remove', 'lock', 'reply'],
  )

  const dry = harness({maxActionsPerHour: 1, dryRun: true})
  await handle(spamLink(), dry.config, dry.deps)
  assert.equal(dry.executor.calls.length, 3)
})

test('changing an action re-runs it on items it already handled', async () => {
  const before = rules([
    {
      name: 'r',
      on: ['submission'],
      when: {domain_in: ['bit.ly']},
      actions: [{remove: {mod_note: 'a'}}],
    },
  ])
  const after = rules([
    {
      name: 'r',
      on: ['submission'],
      when: {domain_in: ['bit.ly']},
      actions: [{remove: {mod_note: 'b'}}],
    },
  ])
  const h = harness({rules: before})
  await handle(spamLink(), h.config, h.deps)
  await handle(spamLink(), {...h.config, rules: after}, h.deps)
  assert.equal(h.executor.calls.length, 2)
})

test('old modmail is ignored and new appeals get one reply', async () => {
  const h = harness()
  const appeal = (ageHours: number, lastMessage: string) =>
    item({
      kind: 'modmail',
      source: 'modmail',
      id: 'conv1',
      dedupeId: `modmail_conv1_${lastMessage}`,
      title: 'Ban appeal',
      author: 'banned_user',
      createdUtc: NOW / 1000 - ageHours * 3600,
      modmailFromParticipant: true,
    })
  await handle(appeal(49, 'm1'), h.config, h.deps)
  assert.equal(h.executor.calls.length, 0)
  await handle(appeal(1, 'm2'), h.config, h.deps)
  await handle(appeal(1, 'm2'), h.config, h.deps)
  assert.deepEqual(
    h.executor.calls.map(c => c.action),
    ['modmail_reply', 'modmail_highlight'],
  )
})
