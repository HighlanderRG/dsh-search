import assert from 'node:assert/strict'
import { test } from 'node:test'
import { randomBytes } from 'node:crypto'
import { openSync, readSync, closeSync } from 'node:fs'
import { createServer } from 'node:http'
import { once } from 'node:events'
import { apply, makeProvider, providerId } from '../client/provider.mjs'
import { sharedSearchTools } from '../client/adapter.example.mjs'

const source = {url:'https://example.org/page', title:'Example', snippet:'Sample'}
const response = {sources:[source],truncated:false}

async function fixture(t, callback) {
  const credential = randomBytes(32).toString('hex')
  const s = createServer(async (req,res) => {
    let buf = ''
    for await (const chunk of req) buf += chunk
    assert.ok(req.headers.authorization === 'Bearer ' + credential)
    assert.equal(req.method, 'POST')
    assert.equal(req.url, '/v1/search')
    assert.deepEqual(Object.keys(JSON.parse(buf)),['query','maxResults'])
    res.setHeader('content-type','application/json')
    callback(res)
  })
  s.listen(0,'127.0.0.1')
  await once(s,'listening')
  t.after(() => {s.closeAllConnections();s.close()})
  return makeProvider({readToken:()=>credential,port:s.address().port})
}

test('one dynamic schema for permitted roles, native search disabled', () => {
  const schema = { name:'web_search',parameters:{ type:'object',properties:{queries:{type:'array'}} } }
  for(const tools of [[],[schema],[schema,{name:'web_fetch'}]]) {
    const shared = sharedSearchTools({tools})
    assert.equal(shared.search,false)
    if(tools.length) assert.equal(shared.tools[0],schema)
    assert.equal(shared.tools.length,Math.min(1,tools.length))
  }
  assert.throws(()=>sharedSearchTools({tools:[schema,schema]}))
  let p
  apply({web:{registerSearchProvider(provider){p=provider}}})
  assert.equal(p.id,'dsh-search')
  assert.equal(p.available(),true)
})

test('normalizes DSH result and never forwards role, route or additional fields', async t=>{
  const p=await fixture(t,res=>res.end(JSON.stringify({...response,sources:[source,source]})))
  const result=await p.search({query:'sample',llmProvider:'route',role:'x',maxResults:1})
  assert.deepEqual(result,{...response,truncated:true})
})

test('redirects, bad status, oversized and private URLs fail without disclosure or retry',async t=>{
  for (const cb of [
    r=>{r.writeHead(302,{Location:'http://127.0.0.1:1/'});r.end()},
    r=>{r.writeHead(503);r.end('untrusted')},
    r=>r.end('A'.repeat(8193)),
    r=>r.end(JSON.stringify({...response,sources:[{...source,url:'http://127.1/'}]}))
  ]){
    let attempts=0
    const p=await fixture(t,r=>{attempts++;cb(r)})
    await assert.rejects(p.search({query:'sample'}),{message:'DSH Search unavailable'})
    assert.equal(attempts,1)
  }
})

test('abort and unavailable credentials are terminal',async()=>{
  const p=makeProvider({readToken(){throw Error('fixture')}})
  await assert.rejects(p.search({query:'sample'}),{code:'WEB_SEARCH_UNAVAILABLE'})
  await assert.rejects(p.search({query:'sample'},AbortSignal.abort()),{code:'WEB_CANCELLED'})
})

test('preserves trusted server reasons, limits and HTTP status without echoing response text', async t=>{
  for (const [status,header,reason,retry] of [
    [503,'upstream_timeout','upstream_timeout'],
    [503,'upstream_unavailable','upstream_unavailable'],
    [503,'upstream_invalid_response','upstream_invalid_response'],
    [503,'request_timeout','request_timeout'],
    [429,'queue_busy','queue_busy',1],
    [429,'upstream_limited','upstream_limited',61],
    [400,'invalid_query','invalid_query'],
    [401,'private-information','unauthorized'],
    [503,'private-information',undefined],
    [503,'queue_busy',undefined],
    [503,undefined,undefined]
  ]) {
    const p=await fixture(t,res=>{
      if(header) res.setHeader('X-DSH-Error',header)
      if(retry) res.setHeader('Retry-After',retry)
      res.writeHead(status)
      res.end('private-information')
    })
    await assert.rejects(p.search({query:'private-query'}),e=>{
      assert.equal(e.code,status===429?'WEB_SEARCH_LIMITED':'WEB_SEARCH_UNAVAILABLE')
      assert.equal(e.status,status)
      assert.equal(e.reason,reason)
      assert.equal(e.retryAfter,retry)
      assert.doesNotMatch(e.message+JSON.stringify(e),/private-/)
      return true
    })
  }
})

// Run the installed dsh-web registry and selection implementation in memory.
// Only Cordis lifecycle, decorators and the type/schema dependencies are stubs.
function readRegistry(file){
  const fd=openSync(file,'r')
  function part(offset, length){
    const b=Buffer.alloc(length)
    assert.equal(readSync(fd,b,0,length,offset),length)
    return b
  }
  try{
    const head=part(0,16)
    const start=8+head.readUInt32LE(4)
    let obj=JSON.parse(part(16,head.readUInt32LE(12)))
    for(const child of 'dsh/node_modules/@deepseek-ai/dsh-web/lib/index.js'.split('/')) obj=obj.files[child]
    return part(start+Number(obj.offset),obj.size).toString()
  } finally {closeSync(fd)}
}

test('DSH registry, route pin and disabled paid fallback', {skip:!process.env.DSH_TEST_ASAR}, async t=>{
  const deps = 'const Remote=()=>{},z={object:x=>x,string:()=>({volatile:()=>null})};' +
    'class TypertRemoteService{constructor(ctx){this.ctx=ctx}}class HarnessError extends Error{constructor(m,c){super(m);this.code=c}}\n'
  const code=deps+readRegistry(process.env.DSH_TEST_ASAR).replace(/^import .*$/gm,'')
  const {WebRuntime}=await import('data:text/javascript;base64,'+Buffer.from(code).toString('base64'))
  const ctx={effect:fn=>fn().next().value,events:{dispatch:()=>[]}}
  const registry=new WebRuntime(ctx,{searchProvider:{get:()=>providerId}})
  let paid=0
  for (const id of ['deepseek-official','deepseek-search-api']){
    registry.registerSearchProvider({id,available:()=>true,search:()=>{paid++;throw Error('paid')}})
  }
  const req={query:'sample',maxResults:2}
  await assert.rejects(registry.search(req),{code:'WEB_PROVIDER_CONFIGURED_MISSING'})
  let fail=false
  const p=await fixture(t,res=>{
    if(fail) res.writeHead(503)
    res.end(JSON.stringify(response))
  })
  const unregister=registry.registerSearchProvider(p)
  for(const llmProvider of [undefined,'deepseek-official','deepseek-account','chatgpt','gemini','grok']){
    assert.deepEqual(await registry.search({...req,llmProvider}),response)
  }
  fail=true
  await assert.rejects(registry.search(req),{code:'WEB_SEARCH_UNAVAILABLE'})
  unregister()
  registry.registerSearchProvider({...p,available:()=>false})
  await assert.rejects(registry.search(req),{code:'WEB_PROVIDER_CONFIGURED_UNAVAILABLE'})
  assert.equal(paid,0)
})
