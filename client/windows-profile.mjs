import { mkdirSync, renameSync, writeFileSync, rmSync, lstatSync } from 'node:fs'
import { dirname, join } from 'node:path'
import { randomUUID } from 'node:crypto'
import { spawnSync } from 'node:child_process'
import { profilePath } from './https.mjs'

export function storeCode(code){
  const filename=profilePath()
  const directory=dirname(filename)
  mkdirSync(directory,{recursive:true})
  const stat=lstatSync(directory)
  if (stat.isSymbolicLink() || !stat.isDirectory()) throw new Error('Unsafe profile directory')
  const shell=join(process.env.SystemRoot,'System32','WindowsPowerShell','v1.0','powershell.exe')
  const result=spawnSync(shell,['-NoLogo','-NoProfile','-NonInteractive','-Command',[
    "$ErrorActionPreference='Stop'",
    "$me=[System.Security.Principal.WindowsIdentity]::GetCurrent().User",
    "$acl=[System.Security.AccessControl.DirectorySecurity]::new()",
    "$acl.SetOwner($me)",
    "$acl.SetAccessRuleProtection($true,$false)",
    "$acl.AddAccessRule([System.Security.AccessControl.FileSystemAccessRule]::new($me,'FullControl','ContainerInherit,ObjectInherit','None','Allow'))",
    '[System.IO.Directory]::SetAccessControl($env:DSH_PAIR_DIR,$acl)'
  ].join(';')], {stdio:'ignore',windowsHide:true,env:{...process.env,DSH_PAIR_DIR:directory,
    PSModulePath:join(dirname(shell),'Modules')}})
  if(result.status!==0) throw new Error('ACL')
  const temp=join(directory,randomUUID()+'.tmp')
  try {
    writeFileSync(temp,code,{flag:'wx',mode:0o600})
    renameSync(temp,filename)
  } finally {rmSync(temp,{force:true})}
}
