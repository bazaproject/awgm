# AWGM RC9

RC9 — предрелиз AWG Easy Manager для чистой Ubuntu VPS.

- [6] → [4] настраивает HTTPS панели WG-Easy на своём домене.
- [6] → [5] показывает владельцев портов TCP 80/443 и выдаёт конфиг для существующего Nginx или Caddy.
- Доступ по IPv4 и через SSH-туннель доступен в пунктах [1] и [3].

Для установки скачайте `install-awgm.sh` и запустите `sudo bash install-awgm.sh`. Установщик скачает `awgm-bundle.tar` и сверит SHA-256. Для установки с локальным архивом используйте `sudo bash install-awgm.sh --bundle ./awgm-bundle.tar`.

Прошли 793 проверки и чистая установка на Ubuntu 26.04. Комплект собран из исходного коммита `e8f39d5`.

- [Скачать установщик RC9](https://github.com/bazaproject/awgm/releases/download/v1.0.0-rc.9/install-awgm.sh)
- [Комплект и контрольные суммы](https://github.com/bazaproject/awgm/releases/tag/v1.0.0-rc.9)