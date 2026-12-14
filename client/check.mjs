import { makeProvider } from './provider.mjs'
try {
  const result = await makeProvider().search({ query: 'web: PostgreSQL EXPLAIN ANALYZE', maxResults: 1 })
  if (!result.sources[0]?.url) throw new Error()
  console.log('DSH Search OK', result.sources[0].url)
} catch {
  console.error('DSH Search unavailable. Check the tunnel and pairing.')
  process.exitCode = 1
}
