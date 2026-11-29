// Per-subreddit settings, parsed once at the boundary into typed values.

import {DEFAULT_RULES, parseRules, type Rule} from './rules.ts'

export const DEFAULT_RULES_JSON = JSON.stringify(DEFAULT_RULES, null, 2)

export type AppSettings = {
  dryRun: boolean
  maxActionsPerHour: number
  modmailMaxAgeHours: number
  rules: Rule[]
}

export type RawSettings = {
  dryRun: unknown
  maxActionsPerHour: unknown
  modmailMaxAgeHours: unknown
  rules: unknown
}

export type SettingsResult =
  | {ok: true; settings: AppSettings}
  | {ok: false; errors: string[]}

/**
 * Turn raw setting values into AppSettings. Unset values take the defaults.
 * dryRun defaults to true, so a missing value can never switch the app live.
 */
export function parseSettings(raw: RawSettings): SettingsResult {
  const errors: string[] = []
  let dryRun = true
  if (raw.dryRun !== undefined) {
    if (typeof raw.dryRun === 'boolean') dryRun = raw.dryRun
    else errors.push('dryRun must be true or false')
  }
  const maxActionsPerHour = count(
    raw.maxActionsPerHour,
    120,
    'maxActionsPerHour',
    errors,
  )
  const modmailMaxAgeHours = count(
    raw.modmailMaxAgeHours,
    48,
    'modmailMaxAgeHours',
    errors,
  )
  const rules = rulesFrom(raw.rules, errors)
  if (errors.length > 0) return {ok: false, errors}
  return {
    ok: true,
    settings: {dryRun, maxActionsPerHour, modmailMaxAgeHours, rules},
  }
}

function count(
  value: unknown,
  fallback: number,
  label: string,
  errors: string[],
): number {
  if (value === undefined) return fallback
  if (typeof value !== 'number' || !Number.isInteger(value) || value < 0) {
    errors.push(`${label} must be a whole number, 0 or more`)
    return fallback
  }
  return value
}

function rulesFrom(value: unknown, errors: string[]): Rule[] {
  const text =
    value === undefined || (typeof value === 'string' && !value.trim())
      ? DEFAULT_RULES_JSON
      : value
  if (typeof text !== 'string') {
    errors.push('rules must be JSON text')
    return []
  }
  let json: unknown
  try {
    json = JSON.parse(text)
  } catch (err) {
    errors.push(
      `rules is not valid JSON (${err instanceof Error ? err.message : String(err)})`,
    )
    return []
  }
  const parsed = parseRules(json)
  errors.push(...parsed.errors)
  return parsed.rules
}

/** Error text for the rules setting's validation endpoint, or undefined when valid. */
export function rulesError(value: unknown): string | undefined {
  const errors: string[] = []
  rulesFrom(value, errors)
  return errors.length > 0 ? errors.slice(0, 5).join('; ') : undefined
}

/** Error text for a whole-number setting, or undefined when valid. */
export function countError(value: unknown, label: string): string | undefined {
  const errors: string[] = []
  count(value, 0, label, errors)
  return errors[0]
}
