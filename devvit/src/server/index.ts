import {createServer, getServerPort} from '@devvit/web/server'
import {log} from './log.ts'
import {onReq} from './server.ts'

const server = createServer(onReq)
const port: number = getServerPort()

server.on('error', err => log('error', 'server error', {error: err.stack}))
server.listen(port)
