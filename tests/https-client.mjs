// Isolated HTTPS fixture. Never contacts a real server. All credentials are ephemeral.
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { createServer } from 'node:https'
import { randomBytes,X509Certificate } from 'node:crypto'
import { execFileSync, spawn } from 'node:child_process'
import { once } from 'node:events'
import { mkdtempSync,readFileSync,rmSync,writeFileSync } from 'node:fs'
import { join } from 'node:path'
import { tmpdir } from 'node:os'
import dns from 'node:dns'
import { storeCode } from '../client/windows-profile.mjs'
import { parseCode, verifyProfile, localProfile, profilePath } from '../client/https.mjs'
import { makeProvider } from '../client/provider.mjs'

test('pinned HTTPS, reject a second certificate before sending a bearer token, no downgrade',async t=>{
  const dir=mkdtempSync(join(tmpdir(),'dsh-https-fixture-'))
  t.after(()=>rmSync(dir,{recursive:true,force:true}))
  const host='lab.example.org'
  const token=randomBytes(32).toString('hex')
  function makeCert(){
    execFileSync(process.env.TEST_OPENSSL||'openssl',['req','-x509','-noenc','-newkey','ec','-pkeyopt','ec_paramgen_curve:prime256v1','-sha256','-days','1',
      '-subj','/CN=DSH Search','-addext','subjectAltName=DNS:'+host,'-addext','basicConstraints=critical,CA:FALSE',
      '-addext','extendedKeyUsage=serverAuth','-keyout','key.pem','-out','cert.pem'],{cwd:dir,stdio:'ignore'})
    const key=readFileSync(join(dir,'key.pem'))
    const cert=readFileSync(join(dir,'cert.pem'))
    const der=new X509Certificate(cert).raw.toString('base64')
    return {options:{key,cert},code:['DSH1',host,der,token].join(':')}
  }
  const first=makeCert(), second=makeCert()
  let calls=0
  const server=createServer(first.options,(req,res)=>{
    calls++
    if (req.headers.host!==host+':18764'||req.headers.authorization!=='Bearer '+token) {res.writeHead(401);res.end();return}
    res.writeHead(200,{'Content-Type':'application/json'})
    res.end(JSON.stringify(req.url==='/health'?{service:'dsh-search'}:{sources:[{url:'https://example.org/',title:'Test',snippet:'Sample'}],truncated:false}))
  })
  server.listen(18764,'127.0.0.1')
  await once(server,'listening')
  t.mock.method(dns,'lookup',(target,options,callback)=>{
    assert.equal(target,host)
    process.nextTick(callback,null,'127.0.0.1',4)
  })
  t.after(()=>{server.closeAllConnections();server.close()})
  if(process.platform==='win32'){
    process.env.LOCALAPPDATA=dir
    delete process.env.DSH_HTTPS_FILE
    delete process.env.DSH_SEARCH_TOKEN_FILE
    storeCode(second.code)
    storeCode(first.code)
    execFileSync('powershell.exe',['-NoProfile','-NonInteractive','-Command',[
      "$ErrorActionPreference='Stop'",
      "$me=[System.Security.Principal.WindowsIdentity]::GetCurrent().User",
      "$rules=[System.IO.File]::GetAccessControl($env:FIXTURE).GetAccessRules($true,$true,[System.Security.Principal.SecurityIdentifier])",
      "if ($rules.Count -ne 1 -or $rules[0].IdentityReference -ne $me) {exit 1}"
    ].join(';')], {stdio:'ignore',env:{...process.env,FIXTURE:profilePath()}})
    await verifyProfile(localProfile())
  } else await verifyProfile(parseCode(first.code))
  assert.equal(calls,1)
  await assert.rejects(verifyProfile(parseCode(second.code)))
  assert.equal(calls,1)
  assert.throws(()=>parseCode(first.code.replace(host,'other.example.org')))
  if(process.platform==='win32'){
    // Drive the interactive scripts through pipes. Simulate terminal flags and DNS only here.
    const clientDir=process.env.TEST_CLIENT_DIR||'client'
    async function run(script,steps,expected) {
      const code=`
        import dns from 'node:dns'
        dns.lookup=(host,options,cb)=>process.nextTick(cb,null,'127.0.0.1',4)
        process.stdin.isTTY=true
        process.stdout.isTTY=true
        await import('./${script}.mjs')
      `
      const child=spawn(process.execPath,['--input-type=module','-e',code],{
        cwd:clientDir,stdio:['pipe','pipe','pipe'],windowsHide:true,timeout:12000
      })
      let output=''
      child.stdout.setEncoding('utf8').on('data',chunk=>{
        output+=chunk
        if(steps.length && output.includes(steps[0][0])){
          const [prompt,line]=steps.shift()
          output=output.slice(output.indexOf(prompt)+prompt.length)
          child.stdin.write(line+'\r')
        }
      })
      child.stderr.resume()
      const [exit]=await once(child,'close')
      assert.equal(exit,0,script+' exited with error')
      assert.ok(!output.includes(token))
      assert.ok(output.includes(expected),script+' missing expected response')
      assert.equal(steps.length,0)
    }
    await run('pair',[['Ввод скрыт.',first.code]],'HTTPS OK')
    await run('check',[],'DSH Search OK')
    await run('search',[['Поиск > ', 'sample'],['https://example.org/', '']],'Sample')
    assert.equal(calls,5)
    calls=1
  }
  process.env.DSH_HTTPS_FILE=join(dir,'connection')
  writeFileSync(process.env.DSH_HTTPS_FILE,first.code)
  const p=makeProvider()
  const result=await p.search({query:'sample'})
  assert.equal(result.sources[0].url,'https://example.org/')
  assert.equal(calls,2)
  writeFileSync(process.env.DSH_HTTPS_FILE,second.code)
  await assert.rejects(p.search({query:'sample'}),{code:'WEB_SEARCH_UNAVAILABLE'})
  assert.equal(calls,2)
})
