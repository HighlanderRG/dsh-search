#requires -Version 7.0
param([switch]$VM)
$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $true
Set-Location (Join-Path $PSScriptRoot '..')
New-Item -ItemType Directory -Force -Path .lab | Out-Null
function Get-DshVerifiedFile([string]$Url,[string]$FileName,[string]$Expected) {
    $out = Join-Path '.lab' $FileName
    if (-not (Test-Path -LiteralPath $out)) {
        curl.exe -fsSL --proto '=https' --proto-redir '=https' --max-time 600 -o $out $Url
    }
    $algorithm = if ($Expected.Length -eq 128) {'SHA512'} else {'SHA256'}
    if ((Get-FileHash -LiteralPath $out -Algorithm $algorithm).Hash -ne $Expected) {
        throw "Unexpected checksum for $FileName"
    }
}

if ($VM) {
    $sevenZip = Join-Path $env:ProgramFiles '7-Zip\7z.exe'
    Get-DshVerifiedFile 'https://qemu.weilnetz.de/w64/qemu-w64-setup-20261213.exe' 'qemu.exe' 'ab1bfb3038718415ca20fe1243ed5af6cd5aabd9a20884af003a2398361ce57a238e05377b80a1b0e077886bb26d8dbd162f40b9bd582b0c3b0f2b8cbca73bee'
    Get-DshVerifiedFile 'https://cloud-images.ubuntu.com/minimal/releases/noble/release-20261211/ubuntu-24.04-minimal-cloudimg-amd64.img' 'ubuntu.img' '998917f30f02a11770923b651ee0b8526b54096b375981b4b3d1fbf232e59b60'
    & $sevenZip x -y '-o.lab/qemu' .lab/qemu.exe '*.dll' '*x86_64*.exe' 'qemu-img.exe' 'share/*' 'keymaps/*' '*.bin' '*.rom' 'bios*' | Out-Null
    python -m pip --disable-pip-version-check install --target .lab/py --no-cache-dir pycdlib==1.14.0
    exit 0
}

if ((rustc -V) -notmatch '^rustc 1\.99\.1 ') { throw 'Windows cross build requires rustc 1.99.1' }
Get-DshVerifiedFile 'https://static.rust-lang.org/dist/2026-10-15/rust-std-1.99.1-x86_64-unknown-linux-musl.tar.xz' 'rust-musl.tar.xz' '1dd241eaeb19ff3b5180461c77bdee93d6cafc669eda9de834e7c06b0ec3ca95'
Get-DshVerifiedFile 'https://deb.debian.org/debian/pool/main/m/musl/musl-dev_1.2.5-3.1~deb13u1_amd64.deb' 'musl.deb' 'a3f7d47e452129bb65aaE201d6c115abf4d5d3efb136b38b7c6b4fa03ec065e9'
New-Item -ItemType Directory -Path .lab/sysroot -Force | Out-Null
tar.exe xf .lab/rust-musl.tar.xz -C .lab/sysroot --strip-components 2
tar.exe xf .lab/musl.deb -C .lab data.tar.xz
tar.exe xf .lab/data.tar.xz -C .lab/sysroot ./usr/include
