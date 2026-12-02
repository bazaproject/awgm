# AWGM

Менеджер AmneziaWG и WG-Easy для Ubuntu VPS. Поддерживает создание VPN, резервные копии и восстановление.

## Установка

AWGM RC3 проверен на Ubuntu 26.04 LTS x86_64. Выполните в SSH-сессии на VPS.

```bash
installer=$(mktemp) && curl -fsSL --proto '=https' --proto-redir '=https' 'https://github.com/bazaproject/awgm/releases/download/v1.0.0-rc.3/install-awgm.sh' -o "$installer" && sudo bash "$installer"
```

Мастер предложит создать новый VPN, восстановить его из резервной копии или открыть главное меню. После установки меню открывается командой `sudo awgm`.

Для проверки комплекта и параметров Ubuntu добавьте `--check` в конец команды.

Комплект, контрольные суммы и соответствующие исходники WG-Easy доступны на [странице выпуска AWGM RC3](https://github.com/bazaproject/awgm/releases/tag/v1.0.0-rc.3).
