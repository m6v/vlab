## О проекте
vlab — набор компонентов для создания среды виртуализации (виртуальной лаборатории), предназначенной для обучения администрированию средств защиты информации. Компоненты функционируют в ОС Astra Linux Special Edition 1.7 и разработаны на Python 3.7. В системе отсутствует pip и используются только компоненты стандартной библиотеки Python, за исключением novnc и webscokeps.

## Состав проекта
- base/ — базовая среда для ВМ:
  - vmctl — bash-обертка над qemu-system-x86_64, обеспечивающая получение списка ВМ, запуск ВМ и обычные операции с запущенными ВМ (остановка, перезагрузка, выключение, подключение/отключение USB-образов) с помощью HMP-команд, отправляемых в monitor socket с помощью socat.
  - конфиги ВМ в каталоге base/config/*.conf (параметры QEMU, пути шаблонизируются через $HOME, $USER, $UID, $VM_NAME).
  - snapshoter и snapshoter.service отвечают за  периодическое создание снапшотов qcow2 (auto_<mtime>) с ротацией и минимальным интервалом.
  - пользовательская служба vm@.service обеспечивает автозапуска виртуальных машин.
  - desktop-ярлыки, пиктограммы, bash-completion, ksm.conf, скрипты DEBIAN и Makefile сборки deb-пакета.

- vncsockify/ — транспортный мост VNC/RFB -> WebSocket:
  - vncsockify.py (asyncio) принимает WS-подключения, выбирает целевой VNC по token из query (?token=...), читает маппинг из QEMU-конфигов (-vnc ...), двунаправленно проксирует трафик.
  - есть systemd unit, README и сборка deb-пакета.

- webview/ — веб-доступ к консолям и панель управления:
  - webview-server.py — HTTP-сервер (stdlib ThreadingHTTPServer), раздающий console.html/ статику/noVNC, API (/status, /control, /api/usb, /api/vms, /favicon) и запускаюший команды через vmctl.
  - webview-panel.py — панель инструктора: читает список узлов из webview-panel.conf, опрашивает http://host:port/api/vms и агрегирует состояние.
  - фронтенд: console.html, panel.html/css/js,
  - desktop-файл, systemd units, конфиг, сборка deb-пакета.

- addons/ — вспомогательные сервисы:
  - timemachine.py — кастомный NTP/HTTP-сервер со смещением времени (альтернатива chrony контейнере).
  - timemachine.service, distrohub.service, README с настройкой клиентов chrony.
  - distrohub.service служба запуска python http сервера для доступа из ВМ к дистрибутивам средств защиты.

- 3rdparty/ — сторонние архивы/установочные материалы (noVNC, websockets, INSTALL).

- корень репозитория — Makefile сборки мета-пакета, install.sh, DEBIAN/control, готовые .deb-артефакты, ruff.toml, TODO.

## Взаимосвязь компонентов (общая схема)
1. базовые образы и конфиги ВМ лежат в /srv/qemu/images и /srv/qemu/config; пользовательские overlay/диски — в ~/.local/share/qemu/images.
2. vmctl читает конфиг ВМ и управляет процессом QEMU/монитором; desktop/systemd user unit запускают ВМ через vmctl.
3. vncsockify по токену имени ВМ прокидывает VNC в WebSocket.
4. webview-server дает браузерную noVNC-консоль и REST-управление конкретной ВМ (через vmctl).
5. webview-panel собирает статусы ВМ с нескольких узлов webview-server для обзорной панели.
6. addons/timemachine обеспечивает лабораторное время/раздачу контента для стенда (по сценарию из README).
