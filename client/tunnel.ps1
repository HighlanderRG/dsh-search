#requires -Version 5.1
[CmdletBinding()]
param(
    [Parameter(Mandatory=$true)]
    [ValidatePattern('^[a-zA-Z0-9_][a-zA-Z0-9_.@-]*$')]
    [string]$Target,
    [ValidateRange(1,65535)][int]$Port = 22,
    [switch]$PairOnly
)
$ErrorActionPreference = 'Stop'
$root = Join-Path $env:LOCALAPPDATA 'dsh-search'
$tokenPath = Join-Path $root 'token'
$peerPath = Join-Path $root 'peer'
$peer = "${Target}:$Port"
$ssh = (Get-Command ssh.exe -CommandType Application | Select-Object -First 1).Source
$baseArgs = @('-T', '-p', "$Port", '-o', 'ForwardAgent=no', '-o', 'ForwardX11=no', '-o', 'ControlMaster=no')
if (-not (Test-Path -LiteralPath $tokenPath -PathType Leaf)) {
    if (Test-Path -LiteralPath $root) { throw "Refusing to reuse a directory without a paired token: $root" }
    $value = & $ssh @baseArgs $Target 'sudo -n /usr/bin/cat /etc/dsh-search/token'
    if ($LASTEXITCODE -ne 0 -or $value -isnot [string] -or $value -cnotmatch '^[0-9a-f]{64}$') {
        throw 'Pairing requires an existing SSH account with noninteractive read access through sudo.'
    }
    $dir = New-Item -ItemType Directory -Path $root
    $me = [System.Security.Principal.WindowsIdentity]::GetCurrent().User
    $acl = [System.Security.AccessControl.DirectorySecurity]::new()
    $acl.SetOwner($me)
    $acl.SetAccessRuleProtection($true, $false)
    $acl.AddAccessRule([System.Security.AccessControl.FileSystemAccessRule]::new($me,'FullControl','ContainerInherit,ObjectInherit','None','Allow'))
    Set-Acl -LiteralPath $dir.FullName -AclObject $acl
    $stream = [System.IO.File]::Open($tokenPath,'CreateNew','Write','None')
    try { $stream.Write([System.Text.Encoding]::ASCII.GetBytes($value),0,64) }
    finally { $stream.Dispose(); $value = $null }
    [System.IO.File]::WriteAllText($peerPath, $peer)
} elseif (-not (Test-Path -LiteralPath $peerPath -PathType Leaf) -or [System.IO.File]::ReadAllText($peerPath) -cne $peer) {
    throw 'The local credential belongs to a different SSH destination. See the pairing instructions.'
}
if (-not $PairOnly) {
    & $ssh @baseArgs '-o' 'ExitOnForwardFailure=yes' '-o' 'ServerAliveInterval=30' '-o' 'ServerAliveCountMax=3' '-N' '-L' '127.0.0.1:18763:127.0.0.1:18763' $Target
    if ($LASTEXITCODE -ne 0) { throw 'SSH tunnel closed. Check the SSH account, forwarding permissions and local port 18763.' }
}
