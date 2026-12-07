# mac-studio-cluster

Ansible-плейбук для первичной настройки Mac Studio: имена машины, пользователи, ключи SSH и ужесточение sshd.

## Структура

```
ansible/
├── ansible.cfg      # настройки Ansible
├── inventory.ini    # список хостов (mac-studio-1 и т.д.)
├── playbook.yaml    # основной плейбук
└── vault.yml        # пользователи, пароли и публичные ключи (зашифровать!)
```

## Требования

- Управляющая машина с Ansible и `sshpass` (`sudo apt install sshpass`).
- В `~/.ssh/config` управляющей машины описан хост с именем из `inventory.ini`, например:

  ```
  Host mac-studio-1
      HostName 192.168.1.10
      User econdata
  ```

## Настройка нового Mac Studio

Все команды выполняются на самом Mac, в Терминале, под учётной записью `econdata` (администратор). Учётка должна быть создана заранее при первом запуске Mac.

### 1. Command Line Tools (Xcode)

```bash
xcode-select --install
```

Подтвердите установку в появившемся окне. Нужен интернет, около 1–2 ГБ. Команду нельзя запускать по SSH: окно не появится.

Проверка:

```bash
xcode-select -p
python3 --version
```

### 2. Remote Login

```bash
sudo systemsetup -setremotelogin on
sudo systemsetup -getremotelogin
```

Ожидаем: `Remote Login: On`.

Если команда завершается ошибкой, выдайте Terminal доступ к диску: **System Settings → Privacy & Security → Full Disk Access → Terminal**. Затем повторите команду.

## Запуск

Из папки `ansible/`:

```bash
ansible-playbook playbook.yaml --ask-vault-pass
```

Плейбук идёт в три этапа:

1. **Базовая настройка.** Вход по паролю `econdata`: задаются имена машины, создаются пользователи и домашние папки, ключи кладутся в `authorized_keys`.
2. **Проверка входа по ключу.** Если ключ не работает, дальше плейбук не идёт.
3. **Ужесточение SSH.** Вход только по ключу, без root, доступ только для группы `econdata-users`.

Плейбук можно запускать повторно: уже существующие пользователи и настройки не пересоздаются.
