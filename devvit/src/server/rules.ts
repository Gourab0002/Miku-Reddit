// Rule parsing and matching. A port of src/reddit_mod/rules.py.
// Every condition on a rule is combined with AND. Parsing happens once at the
// settings boundary, so the engine only ever sees validated rules.

export type Kind = 'submission' | 'comment' | 'modmail'
export type Source =
  | 'submission'
  | 'comment'
  | 'modqueue'
  | 'reports'
  | 'modmail'
  | 'edited'

const KINDS: ReadonlySet<string> = new Set<Kind>([
  'submission',
  'comment',
  'modmail',
])
const SOURCES: ReadonlySet<string> = new Set<Source>([
  'submission',
  'comment',
  'modqueue',
  'reports',
  'modmail',
  'edited',
])

/** One post, comment, or modmail message, normalised from a trigger. */
export type Item = {
  source: Source
  kind: Kind
  /** t3_/t1_ fullname, or the modmail conversation id. */
  id: string
  /** Key for idempotence. Modmail adds the newest message id. */
  dedupeId: string
  subreddit: string
  /** Username without u/. undefined when the account is deleted. */
  author: string | undefined
  title: string
  body: string
  /** Link domain. Empty for comments, self posts, and modmail. */
  domain: string
  url: string
  permalink: string
  /** Seconds since the epoch. */
  createdUtc: number
  reportCount: number
  isSelf: boolean
  over18: boolean
  linkFlairText: string
  removed: boolean
  approved: boolean
  locked: boolean
  modmailInternal: boolean
  modmailFromParticipant: boolean
}

export type AuthorInfo =
  | {
      kind: 'found'
      createdUtc: number
      commentKarma: number
      linkKarma: number
    }
  /** Deleted, suspended, or shadowbanned. Author conditions never match. */
  | {kind: 'missing'}
  /** The lookup itself failed. The engine retries instead of matching. */
  | {kind: 'failed'}

type TextField =
  | 'title'
  | 'body'
  | 'title_or_body'
  | 'domain'
  | 'modmail_subject'
  | 'modmail_body'
type FlagField =
  | 'author_deleted'
  | 'is_self'
  | 'over_18'
  | 'removed'
  | 'approved'
  | 'locked'
  | 'modmail_is_internal'
  | 'modmail_from_participant'
type AuthorMetric =
  | 'age_days'
  | 'combined_karma'
  | 'comment_karma'
  | 'link_karma'

export type Condition =
  | {kind: 'regex'; field: TextField; patterns: RegExp[]}
  | {kind: 'domain_in'; values: ReadonlySet<string>}
  | {kind: 'link_flair_in'; values: ReadonlySet<string>}
  | {kind: 'author_is'; values: ReadonlySet<string>}
  | {kind: 'flag'; field: FlagField; expected: boolean}
  | {kind: 'report_count_at_least'; value: number}
  | {kind: 'author'; metric: AuthorMetric; cmp: 'lt' | 'gt'; value: number}

export type Action = {index: number; fingerprint: string} & ActionSpec

export type ActionSpec =
  | {name: 'approve'}
  | {name: 'remove'; modNote: string; reasonId: string; spam: boolean}
  | {name: 'lock'}
  | {name: 'unlock'}
  | {name: 'ignore_reports'}
  | {
      name: 'reply'
      text: string
      distinguish: boolean
      sticky: boolean
      lock: boolean
    }
  | {name: 'flair'; text: string; cssClass: string; templateId: string}
  | {name: 'report'; reason: string}
  | {
      name: 'ban'
      /** undefined means permanent. */
      durationDays: number | undefined
      message: string
      note: string
      reason: string
    }
  | {name: 'unban'}
  | {name: 'mute'; days: 3 | 7 | 28}
  | {name: 'unmute'}
  | {
      name: 'modmail_reply'
      body: string
      internal: boolean
      authorHidden: boolean
    }
  | {name: 'modmail_archive'}
  | {name: 'modmail_highlight'}
  | {name: 'modmail_unhighlight'}

export type ActionName = ActionSpec['name']

export type Rule = {
  name: string
  enabled: boolean
  on: ReadonlySet<string>
  stopAfterMatch: boolean
  conditions: Condition[]
  actions: Action[]
}

/** Placeholders that render() fills in. Same set as the Python bot. */
export const PLACEHOLDERS: ReadonlySet<string> = new Set([
  'author',
  'subreddit',
  'permalink',
  'title',
  'url',
  'domain',
  'body',
])

export const REPLY_LIMIT = 10000
export const MOD_NOTE_LIMIT = 100
export const BAN_MESSAGE_LIMIT = 1000
export const BAN_NOTE_LIMIT = 300

const ALLOWED_OPTIONS: Record<ActionName, ReadonlySet<string>> = {
  approve: new Set(),
  remove: new Set(['mod_note', 'reason_id', 'spam']),
  lock: new Set(),
  unlock: new Set(),
  ignore_reports: new Set(),
  reply: new Set(['text', 'distinguish', 'sticky', 'lock']),
  flair: new Set(['text', 'css_class', 'template_id']),
  report: new Set(['reason']),
  ban: new Set([
    'confirm',
    'permanent',
    'duration_days',
    'message',
    'note',
    'reason',
  ]),
  unban: new Set(['confirm']),
  mute: new Set(['days']),
  unmute: new Set(),
  modmail_reply: new Set(['body', 'internal', 'author_hidden']),
  modmail_archive: new Set(),
  modmail_highlight: new Set(),
  modmail_unhighlight: new Set(),
}

/** Python actions that Devvit has no API for, or that this port leaves out. */
const NOT_PORTED: ReadonlySet<string> = new Set([
  'nsfw',
  'sfw',
  'spoiler',
  'unspoiler',
  'sticky',
  'contest_mode',
  'suggested_sort',
])

const CONTENT_ACTIONS: ReadonlySet<ActionName> = new Set<ActionName>([
  'approve',
  'remove',
  'lock',
  'unlock',
  'reply',
  'ignore_reports',
  'flair',
  'report',
])
const SUBMISSION_ONLY: ReadonlySet<ActionName> = new Set<ActionName>(['flair'])
const MODMAIL_ONLY: ReadonlySet<ActionName> = new Set<ActionName>([
  'mute',
  'unmute',
  'modmail_reply',
  'modmail_archive',
  'modmail_highlight',
  'modmail_unhighlight',
])

const REGEX_KEYS: Record<string, TextField> = {
  title_regex: 'title',
  body_regex: 'body',
  title_or_body_regex: 'title_or_body',
  domain_regex: 'domain',
  modmail_subject_regex: 'modmail_subject',
  modmail_body_regex: 'modmail_body',
}
const FLAG_KEYS: ReadonlySet<string> = new Set<FlagField>([
  'author_deleted',
  'is_self',
  'over_18',
  'removed',
  'approved',
  'locked',
  'modmail_is_internal',
  'modmail_from_participant',
])
const AUTHOR_KEYS: Record<
  string,
  {metric: AuthorMetric; cmp: 'lt' | 'gt'; integer: boolean}
> = {
  account_age_less_than_days: {metric: 'age_days', cmp: 'lt', integer: false},
  account_age_greater_than_days: {
    metric: 'age_days',
    cmp: 'gt',
    integer: false,
  },
  combined_karma_less_than: {
    metric: 'combined_karma',
    cmp: 'lt',
    integer: true,
  },
  combined_karma_greater_than: {
    metric: 'combined_karma',
    cmp: 'gt',
    integer: true,
  },
  comment_karma_less_than: {metric: 'comment_karma', cmp: 'lt', integer: true},
  link_karma_less_than: {metric: 'link_karma', cmp: 'lt', integer: true},
}

export function needsAuthor(rule: Rule): boolean {
  return rule.conditions.some(c => c.kind === 'author')
}

export function appliesTo(rule: Rule, item: Item): boolean {
  return rule.on.has(item.kind) || rule.on.has(item.source)
}

export function matches(
  rule: Rule,
  item: Item,
  author: AuthorInfo | undefined,
  nowSeconds: number,
): boolean {
  if (!rule.enabled || !appliesTo(rule, item)) return false
  return rule.conditions.every(c => conditionHolds(c, item, author, nowSeconds))
}

function conditionHolds(
  condition: Condition,
  item: Item,
  author: AuthorInfo | undefined,
  nowSeconds: number,
): boolean {
  switch (condition.kind) {
    case 'regex': {
      const text = textFor(condition.field, item)
      // A comment or self post has no link domain. An empty value must not match.
      if (condition.field === 'domain' && !text) return false
      return condition.patterns.some(p => p.test(text))
    }
    case 'domain_in':
      return item.domain !== '' && condition.values.has(item.domain)
    case 'link_flair_in':
      return condition.values.has(item.linkFlairText.toLowerCase())
    case 'author_is':
      return (
        item.author !== undefined &&
        condition.values.has(item.author.toLowerCase())
      )
    case 'flag':
      return flagValue(condition.field, item) === condition.expected
    case 'report_count_at_least':
      return item.reportCount >= condition.value
    case 'author': {
      const value = authorMetric(condition.metric, author, nowSeconds)
      if (value === undefined) return false
      return condition.cmp === 'lt'
        ? value < condition.value
        : value > condition.value
    }
    default: {
      const exhaustive: never = condition
      return exhaustive
    }
  }
}

function textFor(field: TextField, item: Item): string {
  switch (field) {
    case 'title':
    case 'modmail_subject':
      return item.title
    case 'body':
    case 'modmail_body':
      return item.body
    case 'title_or_body':
      return `${item.title}\n${item.body}`
    case 'domain':
      return item.domain
    default: {
      const exhaustive: never = field
      return exhaustive
    }
  }
}

function flagValue(field: FlagField, item: Item): boolean {
  switch (field) {
    case 'author_deleted':
      return item.author === undefined
    case 'is_self':
      return item.isSelf
    case 'over_18':
      return item.over18
    case 'removed':
      return item.removed
    case 'approved':
      return item.approved
    case 'locked':
      return item.locked
    case 'modmail_is_internal':
      return item.modmailInternal
    case 'modmail_from_participant':
      return item.modmailFromParticipant
    default: {
      const exhaustive: never = field
      return exhaustive
    }
  }
}

function authorMetric(
  metric: AuthorMetric,
  author: AuthorInfo | undefined,
  nowSeconds: number,
): number | undefined {
  if (author?.kind !== 'found') return undefined
  switch (metric) {
    case 'age_days':
      return (nowSeconds - author.createdUtc) / 86400
    case 'combined_karma':
      return author.commentKarma + author.linkKarma
    case 'comment_karma':
      return author.commentKarma
    case 'link_karma':
      return author.linkKarma
    default: {
      const exhaustive: never = metric
      return exhaustive
    }
  }
}

export function normalizeDomain(value: string): string {
  let domain = value.toLowerCase().trim().replace(/\.+$/, '')
  if (domain.startsWith('www.')) domain = domain.slice(4)
  return domain
}

// ---------------------------------------------------------------------------
// Templates

type TemplatePart = {literal: string} | {field: string}

/** Parse a Python str.format template. Returns an error string on bad syntax. */
function parseTemplate(template: string): TemplatePart[] | string {
  const parts: TemplatePart[] = []
  let literal = ''
  let i = 0
  while (i < template.length) {
    const ch = template[i]
    const next = template[i + 1]
    if (ch === '{' && next === '{') {
      literal += '{'
      i += 2
    } else if (ch === '}' && next === '}') {
      literal += '}'
      i += 2
    } else if (ch === '{') {
      const end = template.indexOf('}', i)
      if (end === -1) return "expected '}' before end of string"
      if (literal) parts.push({literal})
      literal = ''
      parts.push({field: template.slice(i + 1, end)})
      i = end + 1
    } else if (ch === '}') {
      return "single '}' encountered in format string"
    } else {
      literal += ch
      i += 1
    }
  }
  if (literal) parts.push({literal})
  return parts
}

/** Problems with a reply template. Only the documented placeholders are allowed. */
export function templateErrors(template: string): string[] {
  const parts = parseTemplate(template)
  if (typeof parts === 'string') {
    return [
      `has a broken placeholder (${parts}); write {{ or }} for a literal brace`,
    ]
  }
  const allowed = [...PLACEHOLDERS]
    .sort()
    .map(p => `{${p}}`)
    .join(', ')
  const problems: string[] = []
  for (const part of parts) {
    if ('field' in part && !PLACEHOLDERS.has(part.field)) {
      problems.push(
        `has an unsupported placeholder {${part.field}}; use ${allowed}`,
      )
    }
  }
  return problems
}

/** Fill placeholders. Templates are validated at load, so a bad one renders as-is. */
export function render(template: string, item: Item): string {
  const parts = parseTemplate(template)
  if (typeof parts === 'string') return template
  const values: Record<string, string> = {
    author: item.author ?? '[deleted]',
    subreddit: item.subreddit,
    permalink: item.permalink,
    title: item.title,
    url: item.url,
    domain: item.domain,
    body: item.body.slice(0, 500),
  }
  return parts
    .map(part =>
      'literal' in part
        ? part.literal
        : (values[part.field] ?? `{${part.field}}`),
    )
    .join('')
}

// ---------------------------------------------------------------------------
// Parsing

type Json = Record<string, unknown>

function isObject(value: unknown): value is Json {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

/** Accept only a real JSON boolean. A quoted "false" is rejected, as in the Python bot. */
function flag(
  value: unknown,
  fallback: boolean,
  label: string,
  errors: string[],
): boolean {
  if (value === undefined) return fallback
  if (typeof value === 'boolean') return value
  errors.push(`${label} must be true or false, not ${JSON.stringify(value)}`)
  return fallback
}

function str(value: unknown): string {
  if (value === undefined || value === null) return ''
  return typeof value === 'string' ? value : String(value)
}

/**
 * Compile a Python regex. Python's leading inline flags such as (?i) are moved
 * to JavaScript flags, and (?P<name>...) becomes (?<name>...). Anything else
 * must already be valid JavaScript regex syntax.
 */
export function compilePythonRegex(pattern: string): RegExp | string {
  let source = pattern
  let flags = ''
  const inline = /^\(\?([a-zA-Z]+)\)/.exec(source)
  if (inline?.[1] !== undefined) {
    for (const f of inline[1]) {
      if (f === 'i' || f === 'm' || f === 's') {
        if (!flags.includes(f)) flags += f
      } else {
        return `uses the inline flag (?${f}), which this port does not support`
      }
    }
    source = source.slice(inline[0].length)
  }
  // JavaScript reads \A and \Z as the letters A and Z, which would silently change the rule.
  if (/(^|[^\\])(\\\\)*\\[AZ]/.test(source)) {
    return 'uses \\A or \\Z, which JavaScript does not support; use ^ or $'
  }
  source = source.replace(/\(\?P</g, '(?<').replace(/\(\?P=(\w+)\)/g, '\\k<$1>')
  try {
    return new RegExp(source, flags)
  } catch (err) {
    return `is not a valid regex (${err instanceof Error ? err.message : String(err)})`
  }
}

function compile(
  label: string,
  key: string,
  value: unknown,
  errors: string[],
): RegExp | undefined {
  if (typeof value !== 'string' || !value) {
    errors.push(`${label}: ${key} must be a regex string`)
    return undefined
  }
  const compiled = compilePythonRegex(value)
  if (typeof compiled === 'string') {
    errors.push(`${label}: ${key} ${compiled}`)
    return undefined
  }
  return compiled
}

function stringList(
  label: string,
  key: string,
  value: unknown,
  errors: string[],
): string[] | undefined {
  if (!Array.isArray(value) || value.length === 0) {
    errors.push(`${label}: ${key} must be a non-empty list`)
    return undefined
  }
  return value.map(v => str(v))
}

function isInteger(value: unknown): value is number {
  return typeof value === 'number' && Number.isInteger(value)
}

function parseConditions(
  label: string,
  raw: Json,
  errors: string[],
): Condition[] {
  const conditions: Condition[] = []
  for (const [key, value] of Object.entries(raw)) {
    const regexField = REGEX_KEYS[key]
    const authorKey = AUTHOR_KEYS[key]
    if (regexField !== undefined) {
      const re = compile(label, key, value, errors)
      if (re)
        conditions.push({kind: 'regex', field: regexField, patterns: [re]})
    } else if (key === 'any_regex') {
      if (!Array.isArray(value) || value.length === 0) {
        errors.push(`${label}: any_regex must be a non-empty list`)
        continue
      }
      const patterns = value
        .map(v => compile(label, 'any_regex', v, errors))
        .filter((re): re is RegExp => re !== undefined)
      conditions.push({kind: 'regex', field: 'title_or_body', patterns})
    } else if (key === 'domain_in') {
      const values = stringList(label, key, value, errors)
      if (values) {
        conditions.push({
          kind: 'domain_in',
          values: new Set(values.map(normalizeDomain).filter(Boolean)),
        })
      }
    } else if (key === 'link_flair_in' || key === 'author_is') {
      const values = stringList(label, key, value, errors)
      if (values) {
        conditions.push({
          kind: key,
          values: new Set(values.map(v => v.toLowerCase())),
        })
      }
    } else if (FLAG_KEYS.has(key)) {
      if (typeof value !== 'boolean') {
        errors.push(
          `${label}: ${key} must be true or false, not ${JSON.stringify(value)}`,
        )
        continue
      }
      // FLAG_KEYS holds exactly the FlagField names.
      conditions.push({kind: 'flag', field: key as FlagField, expected: value})
    } else if (key === 'report_count_at_least') {
      if (!isInteger(value)) {
        errors.push(`${label}: ${key} must be an integer`)
        continue
      }
      conditions.push({kind: 'report_count_at_least', value})
    } else if (authorKey !== undefined) {
      const ok = authorKey.integer
        ? isInteger(value)
        : typeof value === 'number' && Number.isFinite(value)
      if (!ok || typeof value !== 'number') {
        errors.push(
          `${label}: ${key} must be ${authorKey.integer ? 'an integer' : 'a number'}`,
        )
        continue
      }
      conditions.push({
        kind: 'author',
        metric: authorKey.metric,
        cmp: authorKey.cmp,
        value,
      })
    } else {
      errors.push(`${label}: unknown condition ${key}`)
    }
  }
  return conditions
}

function isActionName(name: string): name is ActionName {
  return Object.hasOwn(ALLOWED_OPTIONS, name)
}

function parseActionSpec(
  label: string,
  name: ActionName,
  spec: Json,
  errors: string[],
): ActionSpec | undefined {
  const at = `${label}: ${name}`
  const bool = (key: string, fallback = false) =>
    flag(spec[key], fallback, `${at}.${key}`, errors)
  const template = (key: string): string => {
    const value = str(spec[key])
    for (const problem of templateErrors(value)) {
      errors.push(`${at}.${key} ${problem}`)
    }
    return value
  }
  switch (name) {
    case 'approve':
    case 'lock':
    case 'unlock':
    case 'ignore_reports':
    case 'unmute':
    case 'modmail_archive':
    case 'modmail_highlight':
    case 'modmail_unhighlight':
      return {name}
    case 'remove': {
      const modNote = str(spec.mod_note)
      if (modNote.length > MOD_NOTE_LIMIT) {
        errors.push(`${at}.mod_note must be 100 characters or fewer`)
      }
      return {
        name,
        modNote,
        reasonId: str(spec.reason_id),
        spam: bool('spam'),
      }
    }
    case 'reply': {
      const text = template('text')
      if (!text.trim()) errors.push(`${label}: reply needs text`)
      return {
        name,
        text,
        distinguish: bool('distinguish'),
        sticky: bool('sticky'),
        lock: bool('lock'),
      }
    }
    case 'flair': {
      const text = template('text')
      const templateId = str(spec.template_id)
      if (!text.trim() && !templateId) {
        errors.push(`${label}: flair needs text or template_id`)
      }
      return {name, text, cssClass: str(spec.css_class), templateId}
    }
    case 'report': {
      const reason = template('reason')
      if (!reason.trim()) errors.push(`${label}: report needs reason`)
      return {name, reason}
    }
    case 'ban': {
      if (spec.confirm !== true) {
        errors.push(`${label}: ban requires confirm: true`)
      }
      const message = template('message')
      const note = template('note')
      const reason = str(spec.reason)
      if (spec.permanent === true) {
        return {name, durationDays: undefined, message, note, reason}
      }
      if (spec.permanent !== false) {
        errors.push(
          `${label}: ban requires permanent: true or permanent: false`,
        )
        return undefined
      }
      const days = spec.duration_days
      if (!isInteger(days) || days < 1 || days > 999) {
        errors.push(
          `${label}: a temporary ban needs duration_days between 1 and 999`,
        )
        return undefined
      }
      return {name, durationDays: days, message, note, reason}
    }
    case 'unban':
      if (spec.confirm !== true) {
        errors.push(`${label}: unban requires confirm: true`)
      }
      return {name}
    case 'mute': {
      const days = spec.days ?? 3
      if (days !== 3 && days !== 7 && days !== 28) {
        errors.push(`${label}: mute days must be 3, 7, or 28`)
        return undefined
      }
      return {name, days}
    }
    case 'modmail_reply': {
      const body = template('body')
      if (!body.trim()) errors.push(`${label}: modmail_reply needs body`)
      return {
        name,
        body,
        internal: bool('internal'),
        authorHidden: bool('author_hidden'),
      }
    }
    default: {
      const exhaustive: never = name
      return exhaustive
    }
  }
}

function parseActions(
  label: string,
  raw: unknown,
  on: ReadonlySet<string>,
  conditions: Json,
  errors: string[],
): Action[] {
  const actions: Action[] = []
  if (!Array.isArray(raw) || raw.length === 0) {
    errors.push(`${label}: actions must be a non-empty list`)
    return actions
  }
  const targetsContent = [
    'submission',
    'comment',
    'modqueue',
    'reports',
    'edited',
  ].some(t => on.has(t))
  const targetsSubmission = [
    'submission',
    'modqueue',
    'reports',
    'edited',
  ].some(t => on.has(t))
  const targetsModmail = on.has('modmail')
  raw.forEach((entry: unknown, index) => {
    let name: string
    let spec: unknown
    if (typeof entry === 'string') {
      name = entry
      spec = {}
    } else if (isObject(entry) && Object.keys(entry).length === 1) {
      const [key, value] = Object.entries(entry)[0] ?? ['', {}]
      name = key
      spec = value ?? {}
    } else {
      errors.push(
        `${label}: action ${index + 1} must be a name or a single-key mapping`,
      )
      return
    }
    if (NOT_PORTED.has(name)) {
      errors.push(
        `${label}: action ${name} is not supported in the Devvit port`,
      )
      return
    }
    if (!isActionName(name)) {
      errors.push(`${label}: unknown action ${name}`)
      return
    }
    if (!isObject(spec)) {
      errors.push(`${label}: ${name} options must be a mapping`)
      return
    }
    const unknown = Object.keys(spec)
      .filter(k => !ALLOWED_OPTIONS[name].has(k))
      .sort()
    if (unknown.length > 0) {
      errors.push(`${label}: ${name} has unknown option ${unknown.join(', ')}`)
    }
    if (CONTENT_ACTIONS.has(name) && !targetsContent) {
      errors.push(
        `${label}: ${name} needs on to include submission, comment, modqueue, reports, or edited`,
      )
    }
    if (SUBMISSION_ONLY.has(name) && !targetsSubmission) {
      errors.push(`${label}: ${name} only applies to submissions`)
    }
    if (MODMAIL_ONLY.has(name) && !targetsModmail) {
      errors.push(`${label}: ${name} needs on to include modmail`)
    }
    const parsed = parseActionSpec(label, name, spec, errors)
    if (parsed) {
      actions.push({
        ...parsed,
        index,
        fingerprint: fingerprint(name, spec),
      })
    }
  })
  const answers = actions.some(
    a => a.name === 'modmail_reply' || a.name === 'mute',
  )
  if (answers && conditions.modmail_from_participant !== true) {
    errors.push(
      `${label}: modmail_reply and mute require when.modmail_from_participant: true so a reply cannot answer itself`,
    )
  }
  return actions
}

/** Stable short hash of an action's settings. Changing the settings re-runs the action. */
export function fingerprint(name: string, spec: unknown): string {
  const text = stableJson({name, spec})
  // FNV-1a, 64-bit, as two 32-bit halves. Only stability matters here.
  let h1 = 0x811c9dc5
  let h2 = 0x01000193
  for (let i = 0; i < text.length; i++) {
    const c = text.charCodeAt(i)
    h1 = Math.imul(h1 ^ c, 0x01000193) >>> 0
    h2 = Math.imul(h2 ^ c, 0x811c9dc5) >>> 0
  }
  return h1.toString(16).padStart(8, '0') + h2.toString(16).padStart(8, '0')
}

function stableJson(value: unknown): string {
  if (Array.isArray(value)) return `[${value.map(stableJson).join(',')}]`
  if (isObject(value)) {
    return `{${Object.keys(value)
      .sort()
      .map(k => `${JSON.stringify(k)}:${stableJson(value[k])}`)
      .join(',')}}`
  }
  return JSON.stringify(value) ?? 'null'
}

export type ParsedRules = {rules: Rule[]; errors: string[]}

/** Parse the rules JSON setting. Any error means the whole set is rejected. */
export function parseRules(raw: unknown): ParsedRules {
  const errors: string[] = []
  const rules: Rule[] = []
  if (!Array.isArray(raw)) {
    return {rules, errors: ['rules must be a list']}
  }
  const seen = new Set<string>()
  raw.forEach((entry: unknown, i) => {
    let label = `rules[${i + 1}]`
    if (!isObject(entry)) {
      errors.push(`${label} must be a mapping`)
      return
    }
    const name = str(entry.name).trim()
    if (!name) {
      errors.push(`${label} needs a name`)
      label = `${label} (unnamed)`
    } else if (seen.has(name)) {
      errors.push(`duplicate rule name: ${name}`)
    } else {
      seen.add(name)
      label = `rule ${name}`
    }
    const known = new Set([
      'name',
      'enabled',
      'on',
      'when',
      'actions',
      'match_all',
      'stop_after_match',
    ])
    for (const key of Object.keys(entry)) {
      if (!known.has(key)) errors.push(`${label}: unknown key ${key}`)
    }
    let on: ReadonlySet<string> = new Set()
    if (!Array.isArray(entry.on) || entry.on.length === 0) {
      errors.push(`${label}: on must be a non-empty list`)
    } else {
      on = new Set(entry.on.map(v => str(v)))
      const unknown = [...on]
        .filter(t => !KINDS.has(t) && !SOURCES.has(t))
        .sort()
      if (unknown.length > 0) {
        errors.push(`${label}: unknown target ${unknown.join(', ')}`)
      }
    }
    let when: Json = {}
    if (entry.when !== undefined && entry.when !== null) {
      if (isObject(entry.when)) when = entry.when
      else errors.push(`${label}: when must be a mapping`)
    }
    const matchAll = flag(entry.match_all, false, `${label}: match_all`, errors)
    const enabled = flag(entry.enabled, true, `${label}: enabled`, errors)
    const stopAfterMatch = flag(
      entry.stop_after_match,
      true,
      `${label}: stop_after_match`,
      errors,
    )
    if (Object.keys(when).length === 0 && !matchAll) {
      errors.push(`${label}: add a when condition, or set match_all: true`)
    }
    const conditions = parseConditions(label, when, errors)
    const actions = parseActions(label, entry.actions, on, when, errors)
    rules.push({
      name: name || label,
      enabled,
      on,
      stopAfterMatch,
      conditions,
      actions,
    })
  })
  return {rules, errors}
}

/** The example rules from config.example.yaml. Six enabled, the ban rule off. */
export const DEFAULT_RULES = [
  {
    name: 'blocked-domain',
    enabled: true,
    on: ['submission'],
    when: {domain_in: ['bit.ly', 'tinyurl.com']},
    actions: [
      {remove: {mod_note: 'blocked domain'}},
      {lock: {}},
      {
        reply: {
          text: 'Removed: links from {domain} are not allowed in r/{subreddit}.',
          distinguish: true,
        },
      },
    ],
  },
  {
    name: 'brand-new-account',
    enabled: true,
    on: ['submission', 'comment'],
    when: {account_age_less_than_days: 1, combined_karma_less_than: 5},
    actions: [
      {remove: {mod_note: 'new account'}},
      {
        reply: {
          text: 'Removed: accounts less than a day old need more history before posting here.',
          distinguish: true,
          lock: true,
        },
      },
    ],
  },
  {
    name: 'blocked-phrase',
    enabled: true,
    on: ['submission', 'comment'],
    when: {any_regex: ['(?i)\\bbuy followers\\b']},
    actions: [{remove: {mod_note: 'blocked phrase'}}],
  },
  {
    name: 'many-reports',
    enabled: true,
    on: ['modqueue', 'reports'],
    when: {report_count_at_least: 3},
    actions: [{remove: {mod_note: 'report threshold'}}],
  },
  {
    name: 'flair-question',
    enabled: true,
    on: ['submission'],
    when: {title_regex: '(?i)\\?\\s*$'},
    actions: [{flair: {text: 'Question'}}],
  },
  {
    name: 'acknowledge-ban-appeal',
    enabled: true,
    on: ['modmail'],
    when: {
      modmail_from_participant: true,
      modmail_subject_regex: '(?i)ban appeal',
    },
    actions: [
      {
        modmail_reply: {
          body: 'Thanks u/{author}. A moderator will review this appeal.',
        },
      },
      {modmail_highlight: {}},
    ],
  },
  {
    name: 'short-ban-for-known-account',
    enabled: false,
    on: ['submission', 'comment'],
    when: {author_is: ['example_spammer']},
    actions: [
      {remove: {mod_note: 'known spam account'}},
      {
        ban: {
          confirm: true,
          permanent: false,
          duration_days: 7,
          reason: 'spam',
          note: 'known spam account',
          message: 'You are banned from r/{subreddit} for 7 days.',
        },
      },
    ],
  },
] as const
