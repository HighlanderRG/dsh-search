import { X509Certificate } from 'node:crypto'
import { request } from 'node:https'
import { checkServerIdentity } from 'node:tls'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'

export function profilePath() {
  if (process.env.DSH_HTTPS_FILE) return process.env.DSH_HTTPS_FILE
  if (!process.env.LOCALAPPDATA) throw new Error('Missing local profile directory')
  return join(process.env.LOCALAPPDATA, 'dsh-search-https', 'connection')
}

export function parseCode(raw) {
  const match = /^DSH1:([a-z0-9.-]{3,180}):([A-Za-z0-9+/=]{200,1600}):([a-f0-9]{64})$/.exec(raw.trim())
  if (!match) throw new Error('Invalid pairing code')
  const [,hostname,der,token]=match
  if (!/^(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$/.test(hostname)) throw new Error('Invalid hostname')
  const cert=new X509Certificate(Buffer.from(der,'base64'))
  if (!cert.checkHost(hostname,{subject:'never',wildcards:false}) || !cert.verify(cert.publicKey) || cert.ca ||
      Date.now()<Date.parse(cert.validFrom) || Date.now()>=Date.parse(cert.validTo)) throw new Error('Invalid or expired server certificate')
  return { hostname, cert, token }
}

export function localProfile() {
  if (process.env.DSH_SEARCH_TOKEN_FILE && !process.env.DSH_HTTPS_FILE) return null
  if (!process.env.LOCALAPPDATA && !process.env.DSH_HTTPS_FILE) return null
  try { return parseCode(readFileSync(profilePath(),'ascii')) }
  catch (error) {
    if (error.code==='ENOENT' && !process.env.DSH_HTTPS_FILE) return null
    throw new Error('Cannot read HTTPS pairing')
  }
}

export function optionsFor({hostname,cert}) {
  return {
    hostname, port:18764, servername:hostname, family:4, agent:false,
    minVersion:'TLSv1.2', rejectUnauthorized:true, ca:cert.toString(),
    checkServerIdentity(host,peer) {
      return checkServerIdentity(host,peer) ||
        (peer.fingerprint256===cert.fingerprint256 ? undefined : new Error('Server certificate changed'))
    }
  }
}

export function verifyProfile(profile) {
  return new Promise((resolve,reject)=>{
    const req=request({...optionsFor(profile),method:'GET',path:'/health',
      headers:{Authorization:'Bearer '+profile.token},
      signal:AbortSignal.timeout(10000)},res=>{
      const chunks=[]
      let size=0
      res.on('error',reject)
      res.on('data',chunk=>{
        if ((size+=chunk.length)>2048) res.destroy(new Error('Unexpected response'))
        else chunks.push(chunk)
      })
      res.on('end',()=>{
        if (res.statusCode===401) return reject(new Error('Unauthorized'))
        try {
          const info=JSON.parse(Buffer.concat(chunks).toString())
          if (res.statusCode===200 && info.service==='dsh-search') return resolve()
        }catch{}
        reject(new Error('Unexpected response'))
      })
    })
    req.on('error',reject)
    req.end()
  })
}
