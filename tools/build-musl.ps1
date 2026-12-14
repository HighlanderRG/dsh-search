param([string]$Sysroot = "$PSScriptRoot\..\.lab\sysroot")
$ErrorActionPreference = 'Stop'
$target = 'x86_64-unknown-linux-musl'
$env:CC_x86_64_unknown_linux_musl = 'clang'
$env:AR_x86_64_unknown_linux_musl = 'llvm-ar'
$env:CFLAGS_x86_64_unknown_linux_musl = '--target=x86_64-unknown-linux-musl -isystem' + (Resolve-Path (Join-Path $Sysroot 'usr/include/x86_64-linux-musl')).Path.Replace('\','/')
$env:CARGO_TARGET_X86_64_UNKNOWN_LINUX_MUSL_LINKER = Join-Path (rustc --print sysroot) 'lib\rustlib\x86_64-pc-windows-msvc\bin\rust-lld.exe'
$env:CARGO_TARGET_X86_64_UNKNOWN_LINUX_MUSL_RUSTFLAGS = '--sysroot=' + (Resolve-Path $Sysroot).Path
$env:CARGO_TARGET_X86_64_UNKNOWN_LINUX_MUSL_RUSTFLAGS += " --remap-path-prefix=$env:USERPROFILE=/build/home --remap-path-prefix=$((Get-Location).Path)=/build/dsh-search"
cargo build --locked --release --target $target
exit $LASTEXITCODE
