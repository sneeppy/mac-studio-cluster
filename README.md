# mac-studio-cluster

Ansible-плейбук для первичной настройки Mac Studio: имена машины, пользователи, ключи SSH и ужесточение sshd.

## Структура

```
ansible/
├── ansible.cfg         # настройки Ansible
├── inventory.ini       # список хостов
├── base-setup.yaml     # базовая настройка (имена, пользователи, SSH)
├── exo-cluster.yaml    # настройка RDMA-сети, установка и запуск EXO 
└── vault.yml           # пользователи, пароли и публичные ключи
```

## Требования

- Управляющая машина с Ansible и `sshpass` (`sudo apt install sshpass`).
- В `~/.ssh/config` управляющей машины описан хост с именем из `inventory.ini`, например:

  ```
  Host mac-studio-1
      HostName <ip address>
      User <username>
  ```

## Настройка нового Mac Studio

Все команды выполняются на самом Mac, в Терминале, под учётной записью администратора. Учётка должна быть создана заранее при первом запуске Mac.

### 1. Xcode

1. Установите Xcode из App Store.
2. Выберите его как активный набор инструментов:

   ```bash
   sudo xcode-select -s /Applications/Xcode.app/Contents/Developer
   ```

3. Примите лицензию и доустановите системные компоненты:

   ```bash
   sudo xcodebuild -license accept
   sudo xcodebuild -runFirstLaunch
   ```

Проверка:

```bash
xcrun -find metal
python3 --version
```

Команда `xcrun -find metal` должна вывести путь к компилятору Metal. Если Xcode просит отдельный компонент, выполните `xcodebuild -downloadComponent MetalToolchain` и повторите проверку.

### 2. Remote Login

```bash
sudo systemsetup -setremotelogin on
sudo systemsetup -getremotelogin
```

Ожидаем: `Remote Login: On`.

Если команда завершается ошибкой, выдайте Terminal доступ к диску: **System Settings → Privacy & Security → Full Disk Access → Terminal**. Затем повторите команду.

### 3. Включение RDMA

Нужна macOS 26.2+ (одинаковая версия на всех узлах) и кабели Thunderbolt 5 (не используйте порт TB5 рядом с Ethernet).

1. Выключите Mac, затем зажмите кнопку питания на 10 секунд → **Options** (Recovery Mode).
2. Откройте **Utilities → Terminal** и выполните:
   ```bash
   rdma_ctl enable
   ```
3. Перезагрузите Mac.

## Запуск Ansible

### 1. Базовая настройка

Из папки `ansible/`:

```bash
ansible-playbook base-setup.yaml --ask-vault-pass
```

Плейбук идёт в три этапа:

1. **Базовая настройка.** Вход по паролю: задаются имена машины, создаются пользователи и домашние папки, ключи кладутся в `authorized_keys`, пользователи добавляются в `econdata-users` и в `com.apple.access_ssh` (ACL Remote Login на macOS).
2. **Проверка входа по ключу.** Если ключ не работает, дальше плейбук не идёт.
3. **Ужесточение SSH.** Вход только по ключу, без root, доступ только для группы.

Плейбук можно запускать повторно: уже существующие пользователи и настройки не пересоздаются.


### 2. Настройка RDMA-сети, установка и запуск EXO

Из папки `ansible/`:

```bash
ansible-playbook exo-cluster.yaml --ask-vault-pass
```

Плейбук идет блоками: preflight → system deps (Homebrew) → runtime deps / сборка от пользователя `inference` → RDMA (sudo) → LaunchDaemon. Процесс `io.exo.daemon` работает от `inference`. SSH и sudo по-прежнему от admin.

Чтобы гарантировать одинаковую сборку на всех узлах, зафиксируйте коммит или тег в переменной `exo_version` в `ansible/exo-cluster.yaml`. Если RDMA-сеть пока настраивать не нужно, запускайте с `-e exo_configure_rdma_net=false`.
