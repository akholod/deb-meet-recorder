---
id: TASK-4
title: Словарь терминов для распознавания
status: To Do
assignee: []
created_date: '2026-11-29T21:42:36Z'
labels:
  - transcription
dependencies:
  - TASK-3
priority: medium
ordinal: 4000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Имена коллег названия продуктов и жаргон передаются в Whisper как initial_prompt чтобы он их не коверкал (в старом transcribe.py это работало через --prompt). Общий словарь + дополнительный словарь в каждом шаблоне встречи.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 В настройках есть общий список терминов
- [ ] #2 У шаблона встречи есть свой список терминов который добавляется к общему
- [ ] #3 Термины передаются в transcribe.py и попадают в initial_prompt faster-whisper
- [ ] #4 Слишком длинный словарь обрезается до лимита prompt Whisper (224 токена) с предупреждением
<!-- AC:END -->
