#!/usr/bin/bash
# Поис и (пере)установка всех deb-пакетов в текущем каталоге и подкаталогах
find . -type f -name "*.deb" -print0 | xargs -0 -o sudo apt install --reinstall
# Установка зависимым пакетам статуса 'auto' для автоматического удаления вместе с метапакетом
dpkg-deb -f ./vlab-full*.deb Depends | tr ',' '\n' | sed -E 's/^[[:space:]]+//; s/[[:space:]].*//' | xargs sudo apt-mark auto

# Установка стороннего ПО
tar -xzf 3rdparty/noVNC-*.tar.gz -C /usr/share
ln -s /usr/share/noVNC-1.7.0 /usr/share/novnc

# Определить первый из путей к каталогам c библиотеками Python3
sitepackages=$(python3 -c "import site; print(site.getsitepackages()[0])")
# Распаковать архив с websockets по найденному пути
tar -xzf websockets-*.tar.gz -C $sitepackages --strip-components=2 --wildcards "*/src/websockets"
