# mac-studio-cluster

Ansible-плейбук для первичной настройки Mac Studio: имена машины, пользователи, ключи SSH и ужесточение sshd.

## Структура

```
ansible/
├── ansible.cfg         # настройки Ansible
├── inventory.ini       # список хостов
├── base-setup.yaml     # базовая настройка (имена, пользователи, SSH, сон, автообновления)
├── exo-cluster.yaml    # настройка RDMA-сети, установка и запуск EXO
├── macos-update.yaml   # обновление macOS до одной сборки на всех узлах
└── vault.yml           # пользователи, пароли и публичные ключи
```

## Требования

- Управляющая машина с Ansible и `sshpass` (`sudo apt install sshpass`).
- В `~/.ssh/config` управляющей машины описан хост с именем из `inventory.ini`, например:

  ```
  Host mac-studio-n
      HostName <ip address>
      User <username>
  ```

## Настройка нового Mac Studio

Все команды выполняются на самом Mac под учётной записью администратора. Учётка должна быть создана заранее при первом запуске Mac.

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

### 2. Remote Login

```bash
sudo systemsetup -setremotelogin on
sudo systemsetup -getremotelogin
```

Ожидаем: `Remote Login: On`.

Если команда завершается ошибкой, выдайте Terminal доступ к диску: **System Settings → Privacy & Security → Full Disk Access → Terminal**. Затем повторите команду.

### 3. Включение RDMA

Нужна macOS 26.2+ (одинаковая версия на всех узлах) и кабели Thunderbolt 5.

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

1. **Базовая настройка.** Вход по паролю: задаются имена машины, создаются пользователи и домашние папки, ключи кладутся в `authorized_keys`, пользователи добавляются в `ssh-users` и в `com.apple.access_ssh`. Отключаются сон и автоустановка обновлений macOS. Если сборки macOS на узлах различаются, плейбук выводит предупреждение.
2. **Проверка входа по ключу.** Если ключ не работает, дальше плейбук не идёт.
3. **Ужесточение SSH.** Вход только по ключу, без root, доступ только для группы.

Плейбук можно запускать повторно: уже существующие пользователи и настройки не пересоздаются.


### 2. Настройка RDMA-сети, установка и запуск EXO

Из папки `ansible/`:

```bash
ansible-playbook exo-cluster.yaml --ask-vault-pass
```

Плейбук идет блоками: preflight → system deps → runtime deps / сборка от пользователя `inference` → RDMA (sudo) → LaunchDaemon. Процесс `io.exo.daemon` работает от `inference`. SSH и sudo по-прежнему от admin.

Чтобы гарантировать одинаковую сборку на всех узлах, зафиксируйте коммит или тег в переменной `exo_version` в `ansible/exo-cluster.yaml`. Если RDMA-сеть пока настраивать не нужно, запускайте с `-e exo_configure_rdma_net=false`.

### 3. Полный запуск

```bash
ansible-playbook base-setup.yaml exo-cluster.yaml --ask-vault-pass
```

### 4. Обновление macOS

RDMA требует одинаковой сборки macOS на всех узлах, поэтому автообновления отключены и macOS обновляется только этим плейбуком. Узлы перезагружаются, поэтому в полный запуск он не входит.

Из папки `ansible/`:

```bash
ansible-playbook macos-update.yaml --ask-vault-pass
```

Плейбук идёт в два этапа:

1. **Выбор сборки.** На всех узлах сразу смотрит доступные обновления и фиксирует самую свежую сборку в пределах текущей крупной версии macOS. Если какой-то узел не может на неё перейти, плейбук останавливается до перезагрузок и пишет, что предлагается каждому узлу.
2. **Обновление.** Узлы обновляются до этой сборки по одному, остальные в это время продолжают работать. Узлы, уже стоящие на ней, пропускаются. После перезагрузки плейбук проверяет сборку и то, что RDMA остался включён. EXO поднимается сам через LaunchDaemon.

Чтобы поставить конкретную сборку, задайте её при запуске: `-e macos_target_build=<сборка>`.
