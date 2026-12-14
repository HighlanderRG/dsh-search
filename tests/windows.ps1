$ErrorActionPreference = 'Stop'
# In a new pwsh process. The generated test credential is confined to the fixture.
$lab = Join-Path (Get-Location) ('.lab\sim-' + [Guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $lab | Out-Null
$mock = Join-Path $lab 'ssh.exe'
rustc --edition 2024 tests/ssh_fixture.rs -o $mock
if ($LASTEXITCODE) {throw 'fixture build'}
$env:PATH = $lab + ';' + $env:PATH
$env:LOCALAPPDATA = $lab
$env:TEMP = $lab
$env:TMP = $lab
if ((Get-Command ssh.exe -CommandType Application | Select-Object -First 1).Source -ne $mock) {throw 'fixture path'}
& .\client\deploy.ps1 -Target 'fixture@invalid.example' -Action check
& .\client\tunnel.ps1 -Target 'fixture@invalid.example'
& .\client\tunnel.ps1 -Target 'fixture@invalid.example' -PairOnly
if ((Get-Item "$lab\dsh-search\token").Length -ne 64) { throw 'pairing' }
if (-not (Get-Acl "$lab\dsh-search").AreAccessRulesProtected) { throw 'unsafe ACL' }
Remove-Item -LiteralPath "$lab\dsh-search\token"
Write-Output 'Offline upload, SHA-256, token ACL and tunnel arguments OK'
