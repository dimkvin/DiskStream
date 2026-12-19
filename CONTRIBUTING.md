# Как помочь DiskStream / Contributing

Можно писать по-русски или по-английски. Особенно полезны отзывы о первом запуске, замечания к переводу и проверки восстановления на запасном носителе.

English and Russian are both welcome. First-run feedback, translation corrections and recovery tests on spare media are especially helpful.

## Ошибки / Bug reports

- [Создай issue](https://github.com/dimkvin/DiskStream/issues/new): ОС, версия, Qt или TUI, шаги, ожидаемый и фактический результат. Удали из журнала и скриншотов секреты, адреса, имена и серийные номера. Не прикладывай образы дисков.
- Include your OS, version, Qt or TUI, reproduction steps and expected vs. actual behavior. Redact secrets, addresses, names and serial numbers. Never attach disk images.

## Изменения / Pull requests

1. Для крупного изменения сначала обсуди идею в Issues. Для исправления достаточно отдельной ветки в своём форке и pull request в `main`.
2. Опиши, что изменилось и как это проверялось. [Запусти тесты](README.md#разработка-и-сборка--development). Проверяй запись только на одноразовых тестовых устройствах.
3. Сохраняй проверки физических устройств, точные границы LBA и подтверждения записи.

Discuss major changes in an issue first. For a fix, open a pull request from a branch in your fork to `main`. Explain how you [tested it](README.en.md#development-and-packaging). Use disposable devices for write tests. Preserve device checks, exact LBA boundaries and write confirmations.

## Перевод / Translation

Русский текст передаётся в `tr()` и служит запасным вариантом. Для нового языка скопируй [английский каталог](src/diskstream/english.py), переведи значения, сохрани поля `{0}`, `{1}` и переносы строк. Подключи модуль в `LANGUAGES` и `CATALOGS` в [i18n.py](src/diskstream/i18n.py). Проверь Qt и TUI через `--lang` и отдельно перечитай предупреждения о записи.

Russian is the source and fallback language. Copy the [English catalog](src/diskstream/english.py), translate values only, preserve placeholders and line breaks, and register the language in both dictionaries in [i18n.py](src/diskstream/i18n.py). Check both interfaces with `--lang`, especially destructive write warnings.
