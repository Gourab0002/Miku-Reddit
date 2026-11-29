import type {Logger} from './engine.ts'

/** One JSON line per event. Read them with `devvit logs <subreddit>`. */
export const log: Logger = (level, message, fields = {}) => {
  const line = JSON.stringify({level, msg: message, ...fields})
  if (level === 'error') console.error(line)
  else if (level === 'warn') console.warn(line)
  else console.info(line)
}
