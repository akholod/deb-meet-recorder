---
id: TASK-1
title: Автозапуск в трее при входе в систему
status: Done
assignee:
  - '@claude'
created_date: '2026-11-29T21:42:32Z'
updated_date: '2026-11-29T21:46:47Z'
labels:
  - startup
dependencies: []
priority: high
ordinal: 1000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Нужен для автоопределения звонков: приложение должно уже работать в трее. При входе в систему запускается без окна (флаг --hidden), окно открывается из трея.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 Файл ~/.config/autostart/local.MeetRec.desktop запускает meet-rec --hidden
- [x] #2 С --hidden окно не показывается а значок в трее есть
- [x] #3 Повторный запуск из меню открывает окно уже работающего экземпляра
- [x] #4 Автозапуск включается и выключается переключателем в настройках приложения
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. autostart.py: чистые функции enable/disable/is_enabled для ~/.config/autostart/local.MeetRec.desktop (Exec=<launcher> --hidden) + unit-тесты на временной папке.
2. app.py: флаг HANDLES_COMMAND_LINE; do_command_line показывает окно, если нет --hidden. Без трея --hidden игнорируется, иначе приложение было бы невидимым.
3. Меню настроек (кнопка-гамбургер в боковой панели) со stateful-действием app.autostart (чекбокс). Сюда же позже лягут настройки TASK-2 и TASK-5.
4. По умолчанию автозапуск выключен: приложение не меняет автозапуск без действия пользователя.
5. Проверка: тесты, запуск с --hidden (окна нет, трей есть), повторный запуск открывает окно того же процесса, переключатель создаёт и удаляет файл.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Проверено вживую 2026-11-29:
- test_autostart: 4 теста зелёные; две ручные мутации (без --hidden в Exec и без unlink) дают красный.
- Запуск с --hidden в окружении как при входе в систему (минимальный PATH): окно есть, но невидимо, значок в трее зарегистрирован.
- Повторный ./meet-rec: тот же процесс показал окно за 0.4 с (HANDLES_COMMAND_LINE).
- org.gtk.Actions.SetState autostart true/false (то же, что чекбокс) создаёт и удаляет ~/.config/autostart/local.MeetRec.desktop; меню отрендерено и проверено по скриншоту.
Решения: по умолчанию автозапуск выключен; без трея --hidden игнорируется, чтобы приложение не стало невидимым; Exec указывает на лаунчер meet-rec, потому что ему нужен PATH.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Автозапуск при входе в систему, приложение стартует сразу в трее.
- autostart.py: XDG-ярлык автозапуска ~/.config/autostart/local.MeetRec.desktop (Exec=<лаунчер> --hidden).
- app.py: HANDLES_COMMAND_LINE. С --hidden окно не показывается, повторный запуск открывает окно уже работающего процесса. Без трея --hidden игнорируется.
- Меню ☰ в боковой панели с чекбоксом «Запускать при входе в систему (в трее)». Сюда же лягут настройки TASK-2 и TASK-5.
- README обновлён, добавлен test_autostart (4 теста).
Риски: после переноса папки ярлык автозапуска указывает на старый путь (выключить и включить снова). Для .deb (TASK-6) путь лаунчера станет системным.
<!-- SECTION:FINAL_SUMMARY:END -->
