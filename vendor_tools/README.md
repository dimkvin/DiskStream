# Windows vendor tools

Эта папка находится под `.gitignore`. Положи сюда только внешние исполняемые файлы и DLL,
которые нужны будущему Windows backend DiskStream. `pyencase` копирует её содержимое рядом
с приложением при упаковке.

Подготовленные имена:

- `xz.exe` — из официального Windows ZIP `xz-5.8.5-windows.zip`: [XZ Utils — загрузки](https://tukaani.org/xz/); положить рядом необходимые DLL из архива.
- `dd.exe` — предпочтительный Windows-порт Chrysocome, portable ZIP **0.6 beta 3**: [страница RebootTools](https://reboottools.com/programs/dd-for-windows/) · [прямой ZIP](https://reboottools.com/wp-content/uploads/dd/dd-0.6beta3.zip). Документация параметров: https://uranus.chrysocome.net/linux/rawwrite/dd.htm.
- `uu-dd.exe` — необязательный запасной вариант из MSYS2 UCRT64 пакета `mingw-w64-ucrt-x86_64-uutils-coreutils`:
  https://packages.msys2.org/packages/mingw-w64-ucrt-x86_64-uutils-coreutils
- DLL-зависимости `uu-dd.exe` — скопировать из MSYS2 UCRT64 согласно `ldd`.

RebootTools распространяет старый Chrysocome-порт (версия 0.6 beta 3), а не GNU coreutils `dd`.
Перед включением его в Windows backend нужно отдельно проверить совместимость ключей и единицы
измерения смещений. Linux backend использует GNU-расширения byte-offset, которые нельзя
автоматически считать поддерживаемыми этим портом.

XZ Utils 5.8.5 (2026-12-03) — актуальная стабильная версия: исправляет ошибки безопасности
и повреждение данных при сжатии, выявленные в более ранних стабильных выпусках. Официальный
Windows-бинарник собран с UCRT и заявлен для Windows 10 и новее.

OpenSSH Client сюда не копировать: он должен быть установлен системно и доступен через PATH.

- Windows OpenSSH Client — системный компонент Windows: [официальная инструкция Microsoft](https://learn.microsoft.com/en-us/windows-server/administration/openssh/openssh_install_firstuse).

Для резервных копий используй XZ Utils **5.8.5 или новее**. Версия 5.8.5 содержит
исправления безопасности и повреждения данных в кодировщике. После копирования проверь
`xz.exe --version` и пробную упаковку/распаковку.
