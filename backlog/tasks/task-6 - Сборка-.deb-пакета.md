---
id: TASK-6
title: Сборка .deb пакета
status: To Do
assignee: []
created_date: '2026-11-29T21:42:38Z'
labels:
  - packaging
dependencies:
  - TASK-1
priority: medium
ordinal: 6000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Установка одной командой на Ubuntu: зависимости через apt (python3-gi gir1.2-adw-1 pulseaudio-utils ffmpeg) файлы в /usr/share/meet-rec ярлык и иконки на системных путях. faster-whisper ставится в venv при первом запуске.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 Скрипт сборки создаёт meet-rec_<версия>_all.deb
- [ ] #2 sudo apt install ./meet-rec_*.deb ставит все системные зависимости
- [ ] #3 После установки приложение есть в меню и запускается без brew
- [ ] #4 При первом запуске venv с faster-whisper создаётся с видимым прогрессом
- [ ] #5 apt remove удаляет пакет без удаления ~/Meetings
<!-- AC:END -->
