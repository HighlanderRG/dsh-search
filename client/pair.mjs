import { storeCode } from './windows-profile.mjs'
import { createInterface } from 'node:readline/promises'
import { Writable } from 'node:stream'
import { parseCode, verifyProfile } from './https.mjs'

async function readCode(){
  if(!process.stdin.isTTY) throw new Error('Interactive terminal required')
  const quiet=new Writable({write(_chunk,_encoding,done){done()}})
  const rl=createInterface({input:process.stdin,output:quiet,terminal:true,historySize:0})
  console.log('Вставьте одну строку DSH1:… и нажмите Enter. Ввод скрыт.')
  try { return (await rl.question('')).trim() }
  finally {rl.close()}
}

async function pair(){
  if(process.platform!=='win32' || process.env.DSH_HTTPS_FILE || process.env.DSH_SEARCH_TOKEN_FILE){
    console.error('Для привязки используйте Windows без переопределений DSH_HTTPS_FILE и DSH_SEARCH_TOKEN_FILE.')
    process.exitCode=1
    return
  }
  let stage='code'
  try {
    const code=await readCode()
    const profile=parseCode(code)
    stage='network'
    await verifyProfile(profile)
    stage='save'
    storeCode(code)
    console.log('DSH Search HTTPS OK. Доступ сохранён для текущего пользователя Windows.')
  }catch(error){
    if (stage==='code') console.error('Проверьте код привязки и срок действия сертификата.')
    else if (stage==='save') console.error('Не удалось сохранить доступ в защищённый каталог Windows.')
    else if (error.message==='Unauthorized') console.error('Сервер отклонил код. Проверьте, не отозван ли доступ.')
    else if (['ENOTFOUND','EAI_AGAIN'].includes(error.code)) console.error('Имя сервера не разрешается в DNS.')
    else if (/CERT|TLS|SSL/.test(error.code||'') || error.message==='Server certificate changed')
      console.error('Сертификат не совпал или истёк. Проверьте код и часы на компьютере.')
    else console.error('Сервер недоступен. Проверьте доступность входящего TCP 18764 и работу службы.')
    process.exitCode=1
  }
}
await pair()
