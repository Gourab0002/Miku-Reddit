// Everything that talks to Reddit: loading items from trigger ids, looking up
// authors and moderators, and running actions. Kept apart from the engine so
// the rule logic stays testable without Devvit.

import {context, reddit} from '@devvit/web/server'
import type {T1, T3} from '@devvit/web/shared'
import type {ActionResult, Executor} from './engine.ts'
import {
  type Action,
  type AuthorInfo,
  BAN_MESSAGE_LIMIT,
  BAN_NOTE_LIMIT,
  type Item,
  MOD_NOTE_LIMIT,
  normalizeDomain,
  REPLY_LIMIT,
  render,
  type Source,
} from './rules.ts'
import {cached} from './store.ts'

/** What a retry job needs to load an item again. Stored as scheduler job data. */
export type ItemRef =
  | {kind: 'submission'; source: Source; id: T3}
  | {kind: 'comment'; source: Source; id: T1}
  | {kind: 'modmail'; conversationId: string}

export const isT3 = (id: string): id is T3 => id.startsWith('t3_')
export const isT1 = (id: string): id is T1 => id.startsWith('t1_')

export function asT3(id: string): T3 {
  return isT3(id) ? id : `t3_${id}`
}
export function asT1(id: string): T1 {
  return isT1(id) ? id : `t1_${id}`
}

function fullUrl(permalink: string): string {
  if (!permalink) return ''
  if (/^https?:\/\//.test(permalink)) return permalink
  return `https://www.reddit.com${permalink.startsWith('/') ? '' : '/'}${permalink}`
}

function authorName(name: string | undefined): string | undefined {
  return !name || name === '[deleted]' ? undefined : name
}

/**
 * Link domain the way Reddit's `domain` field reports it. Self posts have
 * no link domain, and Devvit's Post has no isSelf, so a post whose url is its
 * own permalink counts as a self post.
 */
export function linkDomain(url: string, permalink: string): string {
  let parsed: URL
  try {
    parsed = new URL(url)
  } catch {
    return ''
  }
  const host = normalizeDomain(parsed.hostname)
  const trim = (path: string) => path.replace(/\/+$/, '')
  if (
    (host === 'reddit.com' || host.endsWith('.reddit.com')) &&
    trim(parsed.pathname) === trim(new URL(fullUrl(permalink)).pathname)
  ) {
    return ''
  }
  return host
}

export async function loadItem(ref: ItemRef): Promise<Item | undefined> {
  switch (ref.kind) {
    case 'submission':
      return loadPost(ref.id, ref.source)
    case 'comment':
      return loadComment(ref.id, ref.source)
    case 'modmail':
      return loadModmail(ref.conversationId)
    default: {
      const exhaustive: never = ref
      return exhaustive
    }
  }
}

async function loadPost(id: T3, source: Source): Promise<Item> {
  const post = await reddit.getPostById(id)
  const permalink = fullUrl(post.permalink)
  const domain = linkDomain(post.url, post.permalink)
  return {
    source,
    kind: 'submission',
    id: post.id,
    dedupeId: post.id,
    subreddit: post.subredditName,
    author: authorName(post.authorName),
    title: post.title,
    body: post.body ?? '',
    domain,
    url: post.url,
    permalink,
    createdUtc: post.createdAt.getTime() / 1000,
    reportCount: post.numberOfReports,
    isSelf: domain === '' && post.url === permalink,
    over18: post.nsfw,
    linkFlairText: post.flair?.text ?? '',
    removed: post.removed || post.spam,
    approved: post.approved,
    locked: post.locked,
    modmailInternal: false,
    modmailFromParticipant: false,
  }
}

async function loadComment(id: T1, source: Source): Promise<Item> {
  const comment = await reddit.getCommentById(id)
  const permalink = fullUrl(comment.permalink)
  return {
    source,
    kind: 'comment',
    id: comment.id,
    dedupeId: comment.id,
    subreddit: comment.subredditName,
    author: authorName(comment.authorName),
    title: '',
    body: comment.body,
    domain: '',
    url: permalink,
    permalink,
    createdUtc: comment.createdAt.getTime() / 1000,
    reportCount: comment.numReports,
    isSelf: false,
    over18: false,
    linkFlairText: '',
    removed: comment.removed || comment.spam,
    approved: comment.approved,
    locked: comment.locked,
    modmailInternal: false,
    modmailFromParticipant: false,
  }
}

async function loadModmail(conversationId: string): Promise<Item | undefined> {
  const {conversation} = await reddit.modMail.getConversation({
    conversationId,
    markRead: false,
  })
  if (!conversation) return undefined
  const messages = Object.values(conversation.messages).sort(
    (a, b) => Date.parse(a.date ?? '') - Date.parse(b.date ?? ''),
  )
  const last = messages.at(-1)
  const participant = conversation.participant?.name || undefined
  const lastAuthor = last?.author?.name
  const id = conversation.id ?? conversationId
  const permalink = `https://mod.reddit.com/mail/all/${id}`
  const updated = Date.parse(conversation.lastUpdated ?? last?.date ?? '')
  return {
    source: 'modmail',
    kind: 'modmail',
    id,
    dedupeId: `modmail_${id}_${last?.id || 'none'}`,
    subreddit: conversation.subreddit?.displayName ?? context.subredditName,
    author: participant,
    title: conversation.subject ?? '',
    body: last?.bodyMarkdown ?? last?.body ?? '',
    domain: '',
    url: permalink,
    permalink,
    createdUtc: Number.isFinite(updated) ? updated / 1000 : 0,
    reportCount: 0,
    isSelf: false,
    over18: false,
    linkFlairText: '',
    removed: false,
    approved: false,
    locked: false,
    modmailInternal: conversation.isInternal === true,
    modmailFromParticipant:
      participant !== undefined &&
      lastAuthor !== undefined &&
      participant.toLowerCase() === lastAuthor.toLowerCase(),
  }
}

// ---------------------------------------------------------------------------
// Lookups

const HOUR_MS = 3600 * 1000

type CachedAuthor = {
  createdUtc: number
  commentKarma: number
  linkKarma: number
}

function parseCachedAuthor(value: unknown): CachedAuthor | undefined {
  if (
    typeof value === 'object' &&
    value !== null &&
    'createdUtc' in value &&
    'commentKarma' in value &&
    'linkKarma' in value &&
    typeof value.createdUtc === 'number' &&
    typeof value.commentKarma === 'number' &&
    typeof value.linkKarma === 'number'
  ) {
    return {
      createdUtc: value.createdUtc,
      commentKarma: value.commentKarma,
      linkKarma: value.linkKarma,
    }
  }
  return undefined
}

/** Account age and karma, cached for an hour like the Python bot. */
export async function loadAuthor(
  username: string,
  nowMs: number,
): Promise<AuthorInfo> {
  try {
    const info = await cached(
      `miku:author:${username.toLowerCase()}`,
      HOUR_MS,
      nowMs,
      parseCachedAuthor,
      async () => {
        const user = await reddit.getUserByUsername(username)
        if (!user) return undefined
        return {
          createdUtc: user.createdAt.getTime() / 1000,
          commentKarma: user.commentKarma,
          linkKarma: user.linkKarma,
        }
      },
    )
    return info ? {kind: 'found', ...info} : {kind: 'missing'}
  } catch {
    return {kind: 'failed'}
  }
}

function parseNames(value: unknown): string[] | undefined {
  return Array.isArray(value) && value.every(v => typeof v === 'string')
    ? value
    : undefined
}

/** Lowercase moderator names, cached for an hour. undefined when the read fails. */
export async function loadModerators(
  subreddit: string,
  nowMs: number,
): Promise<ReadonlySet<string> | undefined> {
  try {
    const names = await cached(
      `miku:mods:${subreddit.toLowerCase()}`,
      HOUR_MS,
      nowMs,
      parseNames,
      async () => {
        const mods = await reddit
          .getModerators({subredditName: subreddit})
          .all()
        return mods.map(m => m.username.toLowerCase())
      },
    )
    return names ? new Set(names) : undefined
  } catch {
    return undefined
  }
}

/** The app account's username. Devvit apps act as their own account, u/<app slug>. */
export async function appUsername(nowMs: number): Promise<string> {
  try {
    const name = await cached(
      'miku:me',
      24 * HOUR_MS,
      nowMs,
      v => (typeof v === 'string' && v ? v : undefined),
      async () => (await reddit.getAppUser())?.username,
    )
    return name ?? context.appName
  } catch {
    return context.appName
  }
}

// ---------------------------------------------------------------------------
// Actions

/** Skip actions that do not apply to this item, in dry runs and live runs alike. */
export function precheck(action: Action, item: Item): ActionResult | undefined {
  const skip = (detail: string): ActionResult => ({kind: 'skipped', detail})
  switch (action.name) {
    case 'approve':
    case 'remove':
    case 'lock':
    case 'unlock':
    case 'ignore_reports':
    case 'reply':
    case 'report':
      return item.kind === 'modmail'
        ? skip(`skipped: ${action.name} applies to posts and comments`)
        : undefined
    case 'flair':
      return item.kind !== 'submission'
        ? skip('skipped: flair applies to posts')
        : undefined
    case 'mute':
    case 'unmute':
    case 'modmail_reply':
    case 'modmail_archive':
    case 'modmail_highlight':
    case 'modmail_unhighlight':
      return item.kind !== 'modmail'
        ? skip(`skipped: ${action.name} applies to modmail`)
        : undefined
    case 'ban':
    case 'unban':
      if (!item.author) {
        // A deleted account cannot be banned. Retrying will not change that.
        return skip(
          `skipped: ${action.name} needs an author, and this one is deleted`,
        )
      }
      return item.subreddit
        ? undefined
        : {
            kind: 'failed',
            error: `${action.name} skipped because the subreddit is missing`,
            transient: false,
          }
    default: {
      const exhaustive: never = action
      return exhaustive
    }
  }
}

/** What an action would do, for the dry-run log and the live detail. */
export function describe(action: Action, item: Item): string {
  switch (action.name) {
    case 'remove':
      return `remove spam=${action.spam} note=${action.modNote.slice(0, MOD_NOTE_LIMIT)}`
    case 'reply':
      return `reply: ${render(action.text, item).slice(0, 120)}`
    case 'flair':
      return `flair: ${render(action.text, item)}`
    case 'report':
      return `report: ${render(action.reason, item)}`
    case 'ban':
      return `ban ${item.author} (${action.durationDays === undefined ? 'permanent' : `${action.durationDays} days`})`
    case 'unban':
      return `unban ${item.author}`
    case 'mute':
      return `mute ${action.days} days`
    case 'modmail_reply':
      return `modmail reply: ${render(action.body, item).slice(0, 120)}`
    default:
      return action.name
  }
}

/** Logs what would happen and changes nothing. */
export const dryRunExecutor: Executor = {
  async execute(action, item) {
    return (
      precheck(action, item) ?? {kind: 'ok', detail: describe(action, item)}
    )
  },
}

/** Rate limits, server errors, and timeouts are worth retrying soon. */
export function isTransient(err: unknown): boolean {
  const text = err instanceof Error ? `${err.name} ${err.message}` : String(err)
  return /\b(429|5\d\d)\b|timeout|timed out|deadline|unavailable|rate limit|ECONNRESET|ETIMEDOUT/i.test(
    text,
  )
}

export function liveExecutor(me: string): Executor {
  return {
    async execute(action, item, {retry}) {
      const skipped = precheck(action, item)
      if (skipped) return skipped
      try {
        const detail = await run(action, item, me, retry)
        return {kind: 'ok', detail}
      } catch (err) {
        return {
          kind: 'failed',
          error: err instanceof Error ? err.message : String(err),
          transient: isTransient(err),
        }
      }
    },
  }
}

function contentId(item: Item): T1 | T3 {
  if (isT3(item.id) || isT1(item.id)) return item.id
  throw Error(`not a post or comment id: ${item.id}`)
}

async function thing(item: Item) {
  const id = contentId(item)
  return isT3(id) ? reddit.getPostById(id) : reddit.getCommentById(id)
}

async function run(
  action: Action,
  item: Item,
  me: string,
  retry: boolean,
): Promise<string> {
  const detail = describe(action, item)
  switch (action.name) {
    case 'approve':
      await reddit.approve(contentId(item))
      return detail
    case 'remove': {
      const id = contentId(item)
      await reddit.remove(id, action.spam)
      const note = action.modNote.slice(0, MOD_NOTE_LIMIT)
      if (note || action.reasonId) {
        // The item is already removed. A note failure must not retry the removal.
        try {
          await reddit.addRemovalNote({
            itemIds: [id],
            reasonId: action.reasonId,
            modNote: note,
          })
        } catch (err) {
          return `${detail}; removal note failed: ${err instanceof Error ? err.message : String(err)}`
        }
      }
      return detail
    }
    case 'lock':
      await (await thing(item)).lock()
      return detail
    case 'unlock':
      await (await thing(item)).unlock()
      return detail
    case 'ignore_reports':
      await (await thing(item)).ignoreReports()
      return detail
    case 'reply':
      return reply(action, item, me, retry)
    case 'flair': {
      const id = contentId(item)
      if (!isT3(id)) throw Error('flair needs a post')
      await reddit.setPostFlair({
        subredditName: item.subreddit,
        postId: id,
        ...(action.text ? {text: render(action.text, item)} : {}),
        ...(action.cssClass ? {cssClass: action.cssClass} : {}),
        ...(action.templateId ? {flairTemplateId: action.templateId} : {}),
      })
      return detail
    }
    case 'report':
      await reddit.report(await thing(item), {
        reason: render(action.reason, item).slice(0, 100),
      })
      return detail
    case 'ban':
      await reddit.banUser({
        username: item.author ?? '',
        subredditName: item.subreddit,
        context: item.id,
        reason: action.reason.slice(0, 100),
        message: render(action.message, item).slice(0, BAN_MESSAGE_LIMIT),
        note: render(action.note, item).slice(0, BAN_NOTE_LIMIT),
        ...(action.durationDays === undefined
          ? {}
          : {duration: action.durationDays}),
      })
      return detail
    case 'unban':
      await reddit.unbanUser(item.author ?? '', item.subreddit)
      return detail
    case 'mute': {
      const hours = {3: 72, 7: 168, 28: 672} as const
      await reddit.modMail.muteConversation({
        conversationId: item.id,
        numHours: hours[action.days],
      })
      return detail
    }
    case 'unmute':
      await reddit.modMail.unmuteConversation(item.id)
      return detail
    case 'modmail_reply':
      await reddit.modMail.reply({
        conversationId: item.id,
        body: render(action.body, item).slice(0, REPLY_LIMIT),
        isInternal: action.internal,
        isAuthorHidden: action.authorHidden,
      })
      return detail
    case 'modmail_archive':
      await reddit.modMail.archiveConversation(item.id)
      return detail
    case 'modmail_highlight':
      await reddit.modMail.highlightConversation(item.id)
      return detail
    case 'modmail_unhighlight':
      await reddit.modMail.unhighlightConversation(item.id)
      return detail
    default: {
      const exhaustive: never = action
      return exhaustive
    }
  }
}

async function reply(
  action: Extract<Action, {name: 'reply'}>,
  item: Item,
  me: string,
  retry: boolean,
): Promise<string> {
  const id = contentId(item)
  const detail = describe(action, item)
  // A reply request can time out after Reddit posted it. Look for it first.
  if (retry && (await alreadyReplied(id, me))) {
    return 'reply already posted by an earlier attempt'
  }
  const comment = await reddit.submitComment({
    id,
    text: render(action.text, item).slice(0, REPLY_LIMIT),
    runAs: 'APP',
  })
  // The reply is already public. A later distinguish or lock failure must not
  // make the whole action retry, or the same reply is posted again.
  const problems: string[] = []
  if (action.distinguish || action.sticky) {
    try {
      await comment.distinguish(action.sticky)
    } catch (err) {
      problems.push(
        `distinguish failed: ${err instanceof Error ? err.message : String(err)}`,
      )
    }
  }
  if (action.lock) {
    try {
      await comment.lock()
    } catch (err) {
      problems.push(
        `lock failed: ${err instanceof Error ? err.message : String(err)}`,
      )
    }
  }
  return problems.length > 0 ? `${detail}; ${problems.join('; ')}` : detail
}

async function alreadyReplied(parentId: T1 | T3, me: string): Promise<boolean> {
  const comments = await reddit
    .getCommentsByUser({username: me, sort: 'new', limit: 100})
    .all()
  return comments.some(c => c.parentId === parentId)
}
