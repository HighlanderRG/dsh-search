#requires -Version 5.1
[CmdletBinding()]
param(
    [Parameter(Mandatory=$true)]
    [ValidatePattern('^[a-zA-Z0-9_][a-zA-Z0-9_.@-]*$')]
    [string]$Target,
    [ValidateRange(1,65535)][int]$Port = 22,
    [ValidateSet('install','check','update','rollback','status','uninstall')][string]$Action='install',
    [string]$Bundle = (Join-Path $PSScriptRoot '..\dist\dsh-search-0.2.0-ubuntu24.04-amd64.pyz')
)
$ErrorActionPreference = 'Stop'
$Bundle = (Resolve-Path -LiteralPath $Bundle).Path
$hash = (Get-FileHash -LiteralPath $Bundle -Algorithm SHA256).Hash.ToLowerInvariant()
$expected = (Get-Content -LiteralPath "$Bundle.sha256" -TotalCount 1).Split(' ')[0]
if ($hash -cne $expected) { throw 'Local SHA-256 mismatch.' }
# One SSH connection. The verified temporary package is removed on exit.
# No password input is possible over this stream. Use scp + interactive sudo if needed.
$remote = @'
import hashlib,os,subprocess,sys,tempfile
os.umask(0o077)
with tempfile.TemporaryDirectory() as d:
    name=os.path.join(d,"dsh-search.pyz")
    binary=sys.stdin.buffer.read(80*1024*1024+1)
    if hashlib.sha256(binary).hexdigest()!=sys.argv[1]:
        sys.exit("SHA-256 mismatch")
    with open(name,"xb") as f:
        f.write(binary)
    sys.exit(subprocess.call(["/usr/bin/python3","-I",name,sys.argv[2]]))
'@
$remote = $remote.Replace(([char]13).ToString(),[string]::Empty)
$cmd = "sudo -n /usr/bin/python3 -I -c '$remote' $hash $($Action.ToLowerInvariant())"
$psi = [Diagnostics.ProcessStartInfo]::new()
$psi.FileName = (Get-Command ssh.exe -CommandType Application | Select-Object -First 1).Source
$psi.UseShellExecute = $false
$psi.RedirectStandardInput = $true
$psi.Arguments = "-T -p $Port -o ForwardAgent=no -o ForwardX11=no $Target `"" + $cmd.Replace('"', '\"') + "`""
$session = [Diagnostics.Process]::Start($psi)
$stream = [IO.File]::OpenRead($Bundle)
try {
    $stream.CopyTo($session.StandardInput.BaseStream)
    $session.StandardInput.Close()
    $session.WaitForExit()
    if ($session.ExitCode -ne 0) { throw 'Deployment failed. Check SSH and noninteractive sudo access.' }
} finally {
    $stream.Dispose()
    $session.StandardInput.Close()
    $session.Dispose()
}
