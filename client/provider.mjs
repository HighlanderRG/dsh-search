import { readFileSync } from 'node:fs'
import { request } from 'node:http'
import { request as secureRequest } from 'node:https'
import { localProfile, optionsFor } from './https.mjs'
import { join } from 'node:path'
import { isIP } from 'node:net'

export const name = 'dsh-search'
export const inject = ['web']
export const providerId = 'dsh-search'

function localToken() {
  const file = process.env.DSH_SEARCH_TOKEN_FILE || join(process.env.LOCALAPPDATA, 'dsh-search', 'token')
  const token = readFileSync(file, 'ascii').trim()
  if (!/^[a-f0-9]{64}$/.test(token)) throw new Error('Invalid local credential')
  return token
}

function failure(code = 'WEB_SEARCH_UNAVAILABLE') {
  return Object.assign(new Error('DSH Search unavailable'), { code })
}

function post(body, token, signal, port, profile) {
  return new Promise((resolve, reject) => {
    const send = profile ? secureRequest : request
    const options = profile ? optionsFor(profile) : {hostname:'127.0.0.1',port,agent:false}
    const req = send({
      ...options, method: 'POST', path: '/v1/search',
      headers: { Host: profile ? profile.hostname+':18764' : '127.0.0.1:18763', 'Content-Type': 'application/json',
        Authorization: 'Bearer ' + token, 'Content-Length': Buffer.byteLength(body) },
      signal
    }, res => {
      res.on('error', () => reject(failure()))
      if (res.statusCode !== 200 || !res.headers['content-type']?.startsWith('application/json')) {
        res.destroy()
        return reject(failure(res.statusCode === 429 ? 'WEB_SEARCH_LIMITED' : undefined))
      }
      const chunks = []
      let size = 0
      res.on('data', chunk => {
        size += chunk.length
        if (size > 8192) {
          res.destroy()
          return reject(failure())
        }
        chunks.push(chunk)
      })
      res.on('end', () => {
        try {
          resolve(JSON.parse(Buffer.concat(chunks).toString('utf8')))
        } catch {
          reject(failure())
        }
      })
    })
    req.on('error', () => reject(failure()))
    req.end(body)
  })
}

function checkedSource(source) {
  if (typeof source?.url !== 'string' || source.url.length > 512 || typeof source.title !== 'string' ||
      typeof source.snippet !== 'string') throw failure()
  const u = new URL(source.url)
  const host = u.hostname.replace(/\.$/, '')
  if (!['http:', 'https:'].includes(u.protocol) || u.username || u.password || u.port ||
      !host.includes('.') || isIP(host) || host.startsWith('[') ||
      /(?:^|\.)(?:localhost|local|internal|lan|home|arpa|onion|nip\.io|sslip\.io)$/.test(host)) throw failure()
  return { url: u.href, title: [...source.title].slice(0, 110).join(''),
    snippet: [...source.snippet].slice(0, 180).join('') }
}

// The id and schema are constant across models, roles, reconnects and cache hits.
export function makeProvider({ readToken = localToken, port = 18763, httpsOnly = false } = {}) {
  return {
    id: providerId,
    title: 'DSH Search',
    description: { en: 'Private online search for developers.', ru: 'Поиск в интернете для разработчиков.' },
    available() { return true },
    async search({ query, maxResults }, signal) {
      try {
        signal?.throwIfAborted()
        if (typeof query !== 'string' || !query.trim() || [...query].length > 256) throw failure()
        const limit = Number.isSafeInteger(maxResults) && maxResults > 0 ? Math.min(6, maxResults) : 4
        const body = JSON.stringify({ query, maxResults: limit })
        const deadline = AbortSignal.timeout(14000)
        const profile = readToken===localToken ? localProfile() : null
        if (httpsOnly && !profile) throw failure()
        const result = await post(body, profile?.token ?? readToken(), signal ? AbortSignal.any([signal, deadline]) : deadline, port, profile)
        if (!Array.isArray(result?.sources) || typeof result.truncated !== 'boolean') throw failure()
        return { sources: result.sources.slice(0, limit).map(checkedSource),
          truncated: result.truncated || result.sources.length > limit }
      } catch (error) {
        if (signal?.aborted) throw failure('WEB_CANCELLED')
        throw failure(error?.code === 'WEB_SEARCH_LIMITED' ? error.code : undefined)
      }
    }
  }
}

export function apply(ctx) {
  return ctx.web.registerSearchProvider(makeProvider())
}
