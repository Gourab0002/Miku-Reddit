import assert from 'node:assert/strict'
import {test} from 'node:test'
import {item, rules} from '../test/fixtures.ts'
import {dryRunExecutor, isTransient, linkDomain} from './reddit.ts'

const permalink = '/r/FC2_fans/comments/abc/hello/'

test('link domains match what the Python bot read from Reddit', () => {
  assert.equal(linkDomain('https://www.bit.ly/x', permalink), 'bit.ly')
  assert.equal(linkDomain('https://i.redd.it/a.png', permalink), 'i.redd.it')
  // A self post's url is its own permalink, so it has no link domain.
  assert.equal(linkDomain(`https://www.reddit.com${permalink}`, permalink), '')
  // A link to another Reddit thread keeps reddit.com.
  assert.equal(
    linkDomain('https://www.reddit.com/r/other/comments/zzz/x/', permalink),
    'reddit.com',
  )
  assert.equal(linkDomain('not a url', permalink), '')
})

test('a ban on a deleted account is skipped, not retried', async () => {
  const ban = rules([
    {
      name: 'b',
      on: ['comment'],
      when: {author_deleted: true},
      actions: [{ban: {confirm: true, permanent: true}}],
    },
  ])[0]?.actions[0]
  assert.ok(ban)
  const result = await dryRunExecutor.execute(
    ban,
    item({kind: 'comment', author: undefined}),
    {retry: false},
  )
  assert.equal(result.kind, 'skipped')
})

test('server errors and rate limits are transient, permission errors are not', () => {
  assert.ok(isTransient(Error('503 Service Unavailable')))
  assert.ok(isTransient(Error('429 Too Many Requests')))
  assert.ok(isTransient(Error('request timed out')))
  assert.ok(!isTransient(Error('403 Forbidden')))
  assert.ok(!isTransient(Error('USER_DOESNT_EXIST')))
})
