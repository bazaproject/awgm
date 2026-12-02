# AWGM

Менеджер AmneziaWG и WG-Easy для Ubuntu VPS. Поддерживает создание VPN, резервные копии и восстановление.

## Установка

На чистой Ubuntu 26.04 LTS x86_64 выполните в SSH-сессии VPS.

```bash
installer=$(mktemp) && curl -fsSL --proto '=https' --proto-redir '=https' 'https://raw.githubusercontent.com/bazaproject/awgm/main/install-awgm.sh' -o "$installer" && sudo bash "$installer"
```

Эта команда использует постоянный адрес установщика. Текущий комплект — `1.0.0-rc.5`.

Введите `INSTALL`, чтобы подтвердить установку. Мастер предложит создать новый VPN, восстановить его из резервной копии или открыть главное меню. Чтобы проверить комплект и параметры Ubuntu, добавьте `--check` в конец команды.

После установки запустите `sudo awgm`. Пункт **6. Веб-панель WG-Easy** показывает команду SSH-туннеля и адрес панели в браузере.

Комплект, контрольные суммы и соответствующие исходники WG-Easy доступны в [файлах GitHub](https://github.com/bazaproject/awgm/releases/tag/v1.0.0-rc.4).
