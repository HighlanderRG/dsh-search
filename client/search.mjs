import { createInterface } from 'node:readline/promises'
import { diagnostic, makeProvider } from './provider.mjs'
import { localProfile, verifyProfile } from './https.mjs'

const plain = text => text.replace(/[\x00-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]/g, ' ')

async function run(){
  if(!process.stdin.isTTY || !process.stdout.isTTY) throw new Error()
  const profile=localProfile()
  if(!profile) throw new Error()
  await verifyProfile(profile)
  const provider=makeProvider({httpsOnly:true})
  const terminal=createInterface({input:process.stdin,output:process.stdout,historySize:0})
  console.log('DSH Search · '+profile.hostname)
  console.log('Поисковые системы увидят текст запроса. Вводите только публичные данные.')
  console.log('Для выхода нажмите Enter в пустой строке.')
  try{
    while(true){
      const query=(await terminal.question('\nПоиск > ')).trim()
      if(!query) break
      if([...query].length>256){console.log('Запрос длиннее 256 символов.');continue}
      try{
        const {sources}=await provider.search({query})
        if(!sources.length) console.log('Ничего не найдено.')
        for(const [i,s] of sources.entries()){
          console.log('\n'+(i+1)+'. '+plain(s.title))
          console.log(plain(s.url))
          if(s.snippet) console.log(plain(s.snippet))
        }
      }catch(error){
        const detail = diagnostic(error)
        console.error(error.code==='WEB_SEARCH_LIMITED' ? 'Поиск занят. Повторите позже.' :
          'Не удалось выполнить поиск.', detail || 'Проверьте подключение и текст запроса.')
      }
    }
  }finally{ terminal.close() }
}
try{ await run() }
catch{console.error('Не удалось подключиться по HTTPS. Запустите Connect.cmd и проверьте доступ.');process.exitCode=1}
