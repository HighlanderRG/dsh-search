# Сборка и повторение проверок

В сборке используются Rust 1.99.1, цель `x86_64-unknown-linux-musl`, Python 3.12+ для создания установщика и системный Python 3.12 для управления установкой на Ubuntu. В работающем процессе поиска Python не используется. Клиент Node.js использует только встроенные модули. Точные версии зависимостей Rust и контрольные суммы записаны в `Cargo.lock`. Лицензии собираются в `RUST-NOTICES.txt` внутри пакета.

## Сборка под Ubuntu

Из корня проекта в Linux при наличии Rust с целью musl, musl-gcc и Python 3.12+.

```bash
cargo test --locked
cargo build --release --locked --target x86_64-unknown-linux-musl
python3 tools/build.py
python3 tests/bundle.py dist/dsh-search-0.3.1-ubuntu24.04-amd64.pyz
```

Фактическая сборка этой версии выполнена на Windows с Rust MSVC 1.99.1, clang и LLVM 21.1.4, Python 3.14. Скрипт подготовки распаковывает стандартную библиотеку Rust для musl и заголовки Debian musl-dev только в `.lab`. Требуется PowerShell 7.3+.

```powershell
pwsh -NoProfile -File tools/prepare-windows.ps1
pwsh -NoProfile -File tools/build-musl.ps1
python tools/build.py
python tools/client.py
python tests/bundle.py dist/dsh-search-0.3.1-ubuntu24.04-amd64.pyz
```

Сборка создаёт пакет и файл `.sha256` в `dist`. Временная метка сжатия и метаданные среды могут изменить контрольную сумму следующей сборки. Идентификатор установленного релиза включает хеш полезной нагрузки. При выпуске новой версии замените номер версии и контрольную сумму в `install.sh`, инструкции, скрипте Windows и метаданных клиента.

## Локальные проверки

```powershell
cargo fmt --check
cargo clippy --locked --all-targets -- -D warnings
cargo test --locked
cargo build --locked
python tests/http_smoke.py target/debug/dsh-search.exe
python tests/http_smoke.py target/debug/dsh-search.exe --online
node --test tests/provider.test.mjs
$env:TEST_OPENSSL = 'C:\Program Files\Git\usr\bin\openssl.exe'
node --test tests/https-client.mjs
pwsh -NoProfile -File tests/windows.ps1
python tests/compat.py
```

Для проверки реализации реестра DSH задайте в отдельном процессе PowerShell путь к установленному приложению. Из ASAR в память читается только код `@deepseek-ai/dsh-web/lib/index.js` и каталог архива. Настройки и сессии не читаются. Без переменной этот дополнительный тест пропускается.

```powershell
$env:DSH_TEST_ASAR = "$env:LOCALAPPDATA\Programs\DeepSeek Harness\resources\app.asar"
node --test tests/provider.test.mjs
```

`tests/compat.py` читает пять публичных файлов через HTTPS и сверяет текущий commit GitHub. Он остановится при изменении upstream. `tests/windows.ps1` запускается отдельным процессом и подменяет SSH тестовой программой только в этом процессе. Программа проверяет передачу пакета, вычисление хеша и параметры туннеля.

## Изолированная Ubuntu на Windows

Тестовая машина использует QEMU TCG, сверенный образ [Ubuntu 24.04 minimal amd64](https://cloud-images.ubuntu.com/minimal/releases/noble/release-20261211/) и временный диск с `snapshot=on`. Подготовка требует 7-Zip, curl, Python и несколько гигабайт свободного места. Она не устанавливает QEMU в систему. Не запускайте `guest.sh`, `upgrade-guest.sh` и `online-guest.sh` непосредственно на сервере.

```powershell
pwsh -NoProfile -File tools/prepare-windows.ps1 -VM
python tests/vm.py dist/dsh-search-0.3.1-ubuntu24.04-amd64.pyz
python tests/vm.py dist/dsh-search-0.3.1-ubuntu24.04-amd64.pyz 4 --reboot
python tests/vm.py dist/dsh-search-0.3.1-ubuntu24.04-amd64.pyz 32 --upgrade-https
python tests/vm.py dist/dsh-search-0.3.1-ubuntu24.04-amd64.pyz --online
python tests/vm.py dist/dsh-search-0.3.1-ubuntu24.04-amd64.pyz --online --published
python tests/vm.py dist/dsh-search-0.3.1-ubuntu24.04-amd64.pyz 9 --upgrade --online --published
python tests/vm.py dist/dsh-search-0.3.1-ubuntu24.04-amd64.pyz 33 --upgrade-https --online --published
```

Первая проверка проходит без сетевого адаптера. Она создаёт конфликт порта, каталог и контрольные файлы VPN, выполняет установку, повтор, обновление, оба сценария отката и перезагрузку. Отдельный режим `--reboot` сокращает сценарий до установки, перезагрузки и удаления. В режиме `--online` используется изолированная сеть QEMU с пользовательским NAT без публикации портов на хосте. Отправляются только публичные тестовые фразы. Флаг `--published` вместе с `--online` запускает установку с GitHub. Для этого нужны curl и доступ к GitHub. Проверки не подключаются к пользовательскому VPS.

Для `--upgrade` положите в `dist` [предыдущий пакет](https://github.com/HighlanderRG/dsh-search/releases/download/v0.2.0/dsh-search-0.2.0-ubuntu24.04-amd64.pyz). Проверяются его SHA-256, обновление с 0.2.0, выдача кодов в псевдотерминале, разделение прав и отзыв, поиск по HTTPS, откат, возврат к локальному режиму и удаление. Для проверки Windows можно установить `TEST_CLIENT_DIR` в путь к распакованному клиенту перед запуском `tests/https-client.mjs`. Используется временная папка, сервер только на 127.0.0.1, тестовый сертификат и имитация терминала.

Без интерфейсов Ubuntu может ждать сеть при загрузке. В проверенном прогоне для ускорения использовано ядро `vmlinuz-6.8.0-155-generic` из раздела BOOT этого же образа. Если копия ядра помещена в `.lab`, сценарий проверяет хеш и пропускает ожидание сети только при загрузке тестовой ВМ. При обычной загрузке используется штатный загрузчик образа.

Для `--upgrade-https` добавьте в `dist` опубликованный пакет Ubuntu 0.3.0. Тест сверяет SHA-256, создаёт два тестовых подключения, обновляет службу, проверяет доступ к `/v1/status` по HTTPS с обоих устройств и откат с сохранением настроек. По умолчанию тест выполняется без сети с локальным пакетом 0.3.1. Флаги `--online --published` проверяют команды `update` и `status` с GitHub. Скрипт `upgrade-https-guest.sh` запускает только тестовая машина.

В `.lab` остаются исключительно локальные артефакты воспроизведения. В распространяемый комплект их не включайте.
