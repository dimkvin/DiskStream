# Безопасность DiskStream / Security policy

## Как сообщить об уязвимости

[Отправить приватный отчёт на GitHub](https://github.com/dimkvin/DiskStream/security/advisories/new) · Можно писать на русском или английском.

Исправления выпускаются для актуального кода в `main`. Для старых версий отдельные обновления не гарантированы. Если ошибка может привести к потере данных, прекрати операцию. Не воспроизводи её на дисках с ценными данными.

Укажи версию или коммит, ОС, способ запуска и возможные последствия. Особенно важны ошибки выбора диска и диапазона секторов, обход подтверждений, проблемы с повышением привилегий, SSH и SMB. Если возможно, приложи минимальный пример на искусственных данных. Удали пароли, ключи, сетевые адреса и серийные номера. Не прикладывай реальные образы дисков.

До согласованного раскрытия не публикуй подробности в Issues или pull requests. Обсуждение и уточнения по отчёту останутся в приватном разделе GitHub. Фиксированного срока ответа нет.

## Reporting a vulnerability

[Submit a private GitHub report](https://github.com/dimkvin/DiskStream/security/advisories/new) in English or Russian.

Security fixes target the current `main` branch. Backports to older versions are not guaranteed. Stop any operation that risks data loss. Never reproduce it on a disk containing valuable data.

Include the version or commit, OS, launch method and potential impact. Areas of interest include disk selection, sector ranges, confirmation bypasses, privilege boundaries, SSH and SMB. Use synthetic data where possible. Remove credentials, keys, network addresses and device serial numbers. Do not upload real disk images.

Keep details out of public issues and pull requests until coordinated disclosure. Follow-up takes place in the private GitHub report. There is no guaranteed response time.
