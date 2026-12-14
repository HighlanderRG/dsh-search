// For vendor/dsh-connect/src/adapter.js, at the beginning of stream().
// Only use after pinning the common provider in dsh-web for all routes.
export function sharedSearchTools(options, directFetch) {
  const tools = (options.tools ?? []).filter(t => t.name !== 'web_fetch' || directFetch?.())
  if (tools.filter(t => t.name === 'web_search').length > 1) throw new Error('Duplicate web_search')
  // search=false makes fresh() use config.web_search='disabled'.
  // The actual web_search is kept among DSH's dynamic tools, when the role has it.
  return { search: false, tools }
}
