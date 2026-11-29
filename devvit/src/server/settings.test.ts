import assert from 'node:assert/strict'
import {test} from 'node:test'
import {countError, parseSettings, rulesError} from './settings.ts'

const unset = {
  dryRun: undefined,
  maxActionsPerHour: undefined,
  modmailMaxAgeHours: undefined,
  rules: undefined,
}

test('unset settings fall back to dry run and the default rules', () => {
  const result = parseSettings(unset)
  assert.ok(result.ok)
  assert.equal(result.settings.dryRun, true)
  assert.equal(result.settings.maxActionsPerHour, 120)
  assert.equal(result.settings.modmailMaxAgeHours, 48)
  assert.equal(result.settings.rules.length, 7)
})

test('blank rules use the defaults and [] means no rules', () => {
  const blank = parseSettings({...unset, rules: '  '})
  assert.ok(blank.ok && blank.settings.rules.length === 7)
  const none = parseSettings({...unset, rules: '[]'})
  assert.ok(none.ok && none.settings.rules.length === 0)
})

test('bad settings are rejected as a whole', () => {
  const result = parseSettings({
    ...unset,
    dryRun: 'false',
    maxActionsPerHour: -1,
    rules: '{not json',
  })
  assert.ok(!result.ok)
  assert.equal(result.errors.length, 3)
})

test('validation endpoints report the first problems', () => {
  assert.equal(rulesError(undefined), undefined)
  assert.match(
    rulesError('[{"name": "x"}]') ?? '',
    /on must be a non-empty list/,
  )
  assert.equal(countError(0, 'cap'), undefined)
  assert.match(countError(1.5, 'cap') ?? '', /whole number/)
})
