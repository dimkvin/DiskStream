# Windows vendor tools

EXE и DLL в этой папке исключены из Git. Установщик копирует инструменты рядом
с приложением, а Windows onefile включает их в `DiskStreamTools`.

Подготовленные имена:

- `xz.exe` — из официального Windows ZIP `xz-5.8.5-windows.zip`: [XZ Utils — загрузки](https://tukaani.org/xz/); положить рядом необходимые DLL из архива.
- `dd.exe` — предпочтительный Windows-порт Chrysocome, portable ZIP **0.6 beta 3**: [страница RebootTools](https://reboottools.com/programs/dd-for-windows/) · [прямой ZIP](https://reboottools.com/wp-content/uploads/dd/dd-0.6beta3.zip). Документация параметров: https://uranus.chrysocome.net/linux/rawwrite/dd.htm.

RebootTools распространяет старый Chrysocome-порт (версия 0.6 beta 3), а не GNU coreutils `dd`.
`uu-dd.exe` из MSYS2 не подходит для используемого интерфейса физических дисков.
Перед публикацией сборки проверь лицензии и условия поставки каждого вложенного файла.

XZ Utils 5.8.5 (2026-12-03) — актуальная стабильная версия: исправляет ошибки безопасности
и повреждение данных при сжатии, выявленные в более ранних стабильных выпусках. Официальный
Windows-бинарник собран с UCRT и заявлен для Windows 10 и новее.

OpenSSH Client сюда не копировать: он должен быть установлен системно и доступен через PATH.

- Windows OpenSSH Client — системный компонент Windows: [официальная инструкция Microsoft](https://learn.microsoft.com/en-us/windows-server/administration/openssh/openssh_install_firstuse).

Для резервных копий используй XZ Utils **5.8.5 или новее**. Версия 5.8.5 содержит
исправления безопасности и повреждения данных в кодировщике. После копирования проверь
`xz.exe --version` и пробную упаковку/распаковку.
