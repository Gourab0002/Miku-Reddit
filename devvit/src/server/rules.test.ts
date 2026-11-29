import assert from 'node:assert/strict'
import {readFileSync} from 'node:fs'
import {test} from 'node:test'
import {item, NOW, rules} from '../test/fixtures.ts'
import {
  type AuthorInfo,
  compilePythonRegex,
  DEFAULT_RULES,
  matches,
  parseRules,
  type Rule,
  render,
  templateErrors,
} from './rules.ts'
import {DEFAULT_RULES_JSON} from './settings.ts'

const byName = (name: string): Rule => {
  const rule = rules().find(r => r.name === name)
  if (!rule) throw Error(`no rule ${name}`)
  return rule
}
const nowSeconds = NOW / 1000
const oldAccount: AuthorInfo = {
  kind: 'found',
  createdUtc: nowSeconds - 365 * 86400,
  commentKarma: 100,
  linkKarma: 100,
}

test('the default rules parse, six enabled and the ban rule off', () => {
  const parsed = parseRules(DEFAULT_RULES)
  assert.deepEqual(parsed.errors, [])
  assert.deepEqual(
    parsed.rules.filter(r => r.enabled).map(r => r.name),
    [
      'blocked-domain',
      'brand-new-account',
      'blocked-phrase',
      'many-reports',
      'flair-question',
      'acknowledge-ban-appeal',
    ],
  )
  assert.equal(byName('short-ban-for-known-account').enabled, false)
})

test('devvit.json ships the default rules and dry run on', () => {
  const config = JSON.parse(
    readFileSync(new URL('../../devvit.json', import.meta.url), 'utf8'),
  )
  assert.equal(config.name, 'miku01-bot')
  assert.equal(config.settings.subreddit.dryRun.defaultValue, true)
  assert.equal(config.settings.subreddit.rules.defaultValue, DEFAULT_RULES_JSON)
})

test('blocked-domain matches link posts on a blocked domain only', () => {
  const rule = byName('blocked-domain')
  assert.ok(
    matches(
      rule,
      item({domain: 'bit.ly', isSelf: false}),
      undefined,
      nowSeconds,
    ),
  )
  assert.ok(
    !matches(rule, item({domain: 'example.com'}), undefined, nowSeconds),
  )
  // Self posts and comments have no link domain.
  assert.ok(!matches(rule, item({domain: ''}), undefined, nowSeconds))
  assert.ok(
    !matches(
      rule,
      item({kind: 'comment', source: 'comment', domain: ''}),
      undefined,
      nowSeconds,
    ),
  )
})

test('brand-new-account needs both a young account and low karma', () => {
  const rule = byName('brand-new-account')
  const young = (karma: number): AuthorInfo => ({
    kind: 'found',
    createdUtc: nowSeconds - 3600,
    commentKarma: karma,
    linkKarma: 0,
  })
  assert.ok(matches(rule, item(), young(4), nowSeconds))
  assert.ok(!matches(rule, item(), young(5), nowSeconds))
  assert.ok(!matches(rule, item(), oldAccount, nowSeconds))
  assert.ok(!matches(rule, item(), {kind: 'missing'}, nowSeconds))
  assert.ok(
    matches(
      rule,
      item({kind: 'comment', source: 'comment'}),
      young(0),
      nowSeconds,
    ),
  )
})

test('blocked-phrase is case-insensitive and respects word boundaries', () => {
  const rule = byName('blocked-phrase')
  const comment = (body: string) =>
    item({kind: 'comment', source: 'comment', body})
  assert.ok(
    matches(rule, comment('want to BUY Followers?'), undefined, nowSeconds),
  )
  assert.ok(
    matches(rule, item({title: 'buy followers here'}), undefined, nowSeconds),
  )
  assert.ok(!matches(rule, comment('buyfollowers'), undefined, nowSeconds))
})

test('many-reports counts reports from the report and modqueue sources', () => {
  const rule = byName('many-reports')
  assert.ok(
    matches(
      rule,
      item({source: 'reports', reportCount: 3}),
      undefined,
      nowSeconds,
    ),
  )
  assert.ok(
    matches(
      rule,
      item({source: 'modqueue', reportCount: 4}),
      undefined,
      nowSeconds,
    ),
  )
  assert.ok(
    !matches(
      rule,
      item({source: 'reports', reportCount: 2}),
      undefined,
      nowSeconds,
    ),
  )
  // A new post with reports is not a report event.
  assert.ok(
    !matches(
      rule,
      item({source: 'submission', reportCount: 9}),
      undefined,
      nowSeconds,
    ),
  )
})

test('flair-question matches titles ending in a question mark', () => {
  const rule = byName('flair-question')
  assert.ok(
    matches(rule, item({title: 'Is this canon?  '}), undefined, nowSeconds),
  )
  assert.ok(
    !matches(rule, item({title: 'Why? Because.'}), undefined, nowSeconds),
  )
})

test('acknowledge-ban-appeal answers only the participant', () => {
  const rule = byName('acknowledge-ban-appeal')
  const mail = (fromParticipant: boolean) =>
    item({
      kind: 'modmail',
      source: 'modmail',
      id: 'abc',
      title: 'Ban Appeal for r/FC2_fans',
      modmailFromParticipant: fromParticipant,
    })
  assert.ok(matches(rule, mail(true), undefined, nowSeconds))
  assert.ok(!matches(rule, mail(false), undefined, nowSeconds))
})

test('render fills every placeholder and keeps literal braces', () => {
  const it = item({
    author: undefined,
    domain: 'bit.ly',
    body: 'x'.repeat(600),
  })
  assert.equal(
    render('{author} r/{subreddit} {domain} {{ok}}', it),
    '[deleted] r/FC2_fans bit.ly {ok}',
  )
  assert.equal(render('{body}', it).length, 500)
})

test('templates are checked when the rules load', () => {
  assert.deepEqual(templateErrors('Hi {author}, see {permalink}'), [])
  assert.match(
    templateErrors('Hi {user}')[0] ?? '',
    /unsupported placeholder \{user\}/,
  )
  assert.match(templateErrors('Hi {author')[0] ?? '', /broken placeholder/)
  assert.match(templateErrors('Hi }')[0] ?? '', /broken placeholder/)
})

test('invalid rules are rejected with readable errors', () => {
  const base = {name: 'r', on: ['submission'], when: {title_regex: 'x'}}
  const errors = (rule: object) => parseRules([{...base, ...rule}]).errors
  assert.match(
    errors({actions: [{remove: {spam: 'false'}}]})[0] ?? '',
    /spam must be true or false/,
  )
  assert.match(
    errors({actions: [{ban: {permanent: true}}]})[0] ?? '',
    /ban requires confirm: true/,
  )
  assert.match(
    errors({actions: [{sticky: {}}]})[0] ?? '',
    /not supported in the Devvit port/,
  )
  assert.match(
    errors({actions: [{remove: {}}], on: ['modmail']}).join(),
    /needs on to include submission/,
  )
  assert.match(
    errors({on: ['modmail'], actions: [{modmail_reply: {body: 'hi'}}]}).join(),
    /modmail_from_participant: true/,
  )
  assert.match(
    errors({when: {}, actions: ['lock']}).join(),
    /add a when condition/,
  )
  assert.match(
    errors({when: {nope: 1}, actions: ['lock']}).join(),
    /unknown condition nope/,
  )
  assert.match(
    parseRules([
      {...base, actions: ['lock']},
      {...base, actions: ['lock']},
    ]).errors.join(),
    /duplicate rule name/,
  )
})

test('Python regex flags are translated or rejected', () => {
  const re = compilePythonRegex('(?i)^hello')
  assert.ok(re instanceof RegExp && re.test('HELLO there'))
  const named = compilePythonRegex('(?P<w>a)(?P=w)')
  assert.ok(named instanceof RegExp && named.test('aa'))
  assert.equal(typeof compilePythonRegex('(?x) a b'), 'string')
  assert.equal(typeof compilePythonRegex('('), 'string')
  assert.equal(typeof compilePythonRegex('\\Aspam\\Z'), 'string')
  assert.ok(compilePythonRegex('\\\\A') instanceof RegExp)
})

test('changing an action changes its fingerprint', () => {
  const [a] = rules([
    {
      name: 'r',
      on: ['submission'],
      when: {title_regex: 'x'},
      actions: [{remove: {mod_note: 'a'}}],
    },
  ])
  const [b] = rules([
    {
      name: 'r',
      on: ['submission'],
      when: {title_regex: 'x'},
      actions: [{remove: {mod_note: 'b'}}],
    },
  ])
  assert.notEqual(a?.actions[0]?.fingerprint, b?.actions[0]?.fingerprint)
})
