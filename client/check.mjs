import { diagnostic, makeProvider } from './provider.mjs'
try {
  const result = await makeProvider().search({ query: 'web: PostgreSQL EXPLAIN ANALYZE', maxResults: 1 })
  if (!result.sources[0]?.url) throw new Error()
  console.log('DSH Search OK', result.sources[0].url)
} catch (error) {
  console.error('DSH Search unavailable.', diagnostic(error) || 'Check HTTPS pairing or the local tunnel.')
  process.exitCode = 1
}
