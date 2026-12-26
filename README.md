<p align="center"><img src="resources/diskstream.svg" width="104" alt="Логотип DiskStream"></p>
<h1 align="center">DiskStream</h1>
<p align="center">
  <strong>Создание и восстановление сжатых образов дисков</strong><br>
  Create and restore compressed disk images on Linux and Windows.<br>
  <a href="README.en.md"><strong>English guide</strong></a> ·
  <a href="#start">Быстрый старт</a> ·
  <a href="#ssh">Linux по SSH</a> ·
  <a href="https://github.com/dimkvin/DiskStream/issues">Обратная связь / Issues</a>
</p>
<p align="center">
  <a href="https://web.tribute.tg/d/X1v"><img src="docs/coffee.svg" width="196" alt="Угостить Дмитрия кофе · Поддержать через Tribute"></a>
</p>

DiskStream читает физический диск или выбранный диапазон секторов и сразу сжимает данные в `.img.xz`. Образ можно записать обратно на локальный накопитель. Например, можно снять образ карты памяти одноплатного компьютера по SSH, не вынимая её из устройства, а затем восстановить его на запасную карту.

*Back up a whole remote Linux disk over SSH, or select a local sector range. Store images locally, on SMB or over SSH. Restore to a local drive. Start with `diskstream --lang en` for English.*

![Окно DiskStream: чтение диска с тремя разделами в файл homelab.img.xz](docs/diskstream-ru.png)

*Интерфейс с демонстрационным диском / Example disk layout.*

> [!WARNING]
> **Запись безвозвратно заменяет данные.** Сверь модель, серийный номер, размер и диапазон секторов. При старте с LBA 0 можно потерять таблицу разделов. Для первого опыта возьми запасной накопитель без ценных данных.
>
> **Writing permanently overwrites data.** Verify the destination and sector range. Test with a spare drive first.

<a id="start"></a>
## Быстрый старт / Quick start

Для запуска из исходников выбери один из двух вариантов. В обоих случаях PySide6 и Paramiko установятся в виртуальное окружение.

*Choose automatic setup with pyencase or manual installation with Python 3.11+ and pip. [Full instructions in English](README.en.md).*

**Быстрый вариант с [pyencase](https://github.com/dimkvin/pyencase)** — Git и Python 3.8+ для загрузчика. Он сам подготовит `.venv` через `uv`. Системные зависимости для своей ОС установи по инструкции ниже. Для обычного запуска через `pip` пропусти этот блок.

```bash
git clone --recurse-submodules https://github.com/dimkvin/DiskStream.git
cd DiskStream
python3 -m tools.pyencase run
```

Если проект уже клонирован, выполни `git submodule update --init --recursive` в его корне. Для терминала Linux: `python3 -m tools.pyencase run -- --tui`. В Windows вместо `python3` можно использовать `py -3`.

**Вариант с pip / Manual installation:** нужны Git и Python 3.11+ с `venv` и `pip`.

```bash
git clone https://github.com/dimkvin/DiskStream.git
cd DiskStream
```

### Linux

На Debian с Python 3.11+ установи зависимости. Для других дистрибутивов нужны аналогичные пакеты. Для локальных дисков требуется работающий агент Polkit в пользовательской сессии.

```bash
sudo apt install python3-venv python3-pip coreutils util-linux xz-utils pkexec openssh-client cifs-utils
python3 -m venv .venv
.venv/bin/python -m pip install -e .
.venv/bin/diskstream
```

Запускай приложение **без `sudo`**. Повышенные права через `pkexec` получает отдельный помощник. Для чтения удалённого диска в локальный файл доступ к местным дискам через Polkit не нужен.

### Windows (PowerShell)

```powershell
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e .
.\.venv\Scripts\diskstream.exe
```

Подготовь в одной папке [RawWrite `dd.exe` 0.6 beta 3](https://reboottools.com/programs/dd-for-windows/), [XZ Utils `xz.exe` 5.8.5 или новее](https://tukaani.org/xz/) и необходимые DLL. Выбери папку в **⚙ Настройки**, проверь пути и версии. Перед каждой операцией с внешним DD сверь данные в окне подтверждения. Для SSH с ключом установи системный [OpenSSH Client](https://learn.microsoft.com/windows-server/administration/openssh/openssh_install_firstuse).

### Язык / Language

По умолчанию интерфейс русский. В **⚙ → Язык после перезапуска** выбери English, сохрани `DiskStream.ini` и перезапусти приложение. Если каталог недоступен для записи, укажи язык при запуске.

В **⚙ → Оформление** доступны «Неон» (по умолчанию), «Рождество» с гирляндой и «Новый год» со снежинками. Нажми **ОК**, чтобы сменить тему без перезапуска. В терминале Linux темы переключаются по **F5**. Без сохранения в `DiskStream.ini` выбор действует до выхода. В праздничных темах загляни в **F1**.

**Звук выключен по умолчанию.** Включи «Тихий звук при успешном завершении» в ⚙ или нажми **F7** в терминале Linux. Короткий перезвон прозвучит для пробы и после успешной операции. В Linux нужен `paplay`, `pw-play` или `aplay`. Если звук недоступен, программа продолжит работу без него.

*Russian is the default. Choose English under ⚙ → Language after restart, save and reopen the app. Use `--lang en` or `--lang ru` for one session. Some system and helper diagnostics may remain in Russian.*

```bash
.venv/bin/diskstream --lang en
```

```powershell
.\.venv\Scripts\diskstream.exe --lang en
```

## Первый образ / First backup

1. Нажми **F2 · Чтение**. В «Откуда» выбери источник и диск. В «Куда» укажи папку **на другом физическом диске** и имя `.img.xz`.
2. Для полного образа оставь весь диск. Для части локального диска укажи первый и последний логические секторы (LBA), **включая обе границы**. Карта увеличивает маленькие разделы для наглядности. Точные значения видны в полях.
3. Проверь объём, нажми **Создать образ** и дождись завершения. **F4** открывает журнал. Проверить поток отдельно можно командой `xz -t homelab.img.xz`. Эта проверка не гарантирует, что система загрузится.
4. Для восстановления выбери **F3 · Запись**, существующий образ и локальный целевой диск. В Linux размонтируй его разделы и отключи swap на них. Красная штриховка показывает пересечения. Проверь предупреждение перед подтверждением. Отмена не возвращает уже записанные данные.

**GPT.** При старте с LBA 0 опция резервной GPT может увеличить диапазон чтения, чтобы разместить таблицу после последнего раздела. При восстановлении резервная GPT переносится в конец целевого диска. Для побайтовой копии без перестройки GPT отключи эту опцию. DiskStream не изменяет размер файловых систем.

*F2 creates an image; F3 writes it to a local disk. LBA endpoints are inclusive. Check the GPT option if you need an exact copy: relocation can change metadata and extend the range.*

<a id="ssh"></a>
## Удалённый источник и хранилища / SSH and storage

**Источник Linux по SSH** — чтение всего диска без изменений GPT. На удалённую машину не нужно устанавливать DiskStream. Нужны SSH, `lsblk`, `dd` и доступ к устройству напрямую или через `sudo`.

- В **Чтение → Источник → Linux по SSH** введи адрес и логин. Для ключа или `ssh-agent` оставь пароль пустым. Для входа с паролем сверь отпечаток ключа хоста по независимому каналу. После подтверждения ключ сохраняется в `~/.ssh/known_hosts`.
- Нажми **Подключить** и выбери диск. Сеанс остаётся открытым. Данные сжимаются на компьютере с DiskStream.
- На работающей системе данные могут измениться во время чтения. Для важной копии лучше остановить запись или загрузиться с другого носителя. `fsfreeze` требует `sudo` и `util-linux`, блокирует запись на время чтения и может надолго остановить службы. При обрыве связи может понадобиться перезагрузка.

**Хранилище образов** выбирается отдельно: локальная папка (включая уже смонтированный ресурс), SMB `//server/share` с логином и паролем или каталог по SSH с ключом и системным OpenSSH. Для работы с удалёнными образами установи `xz` на сервере. Пароли в INI не сохраняются.

*SSH disk sources are read-only. Live backups can be inconsistent. SSH storage is a separate setting and requires key authentication.*

## Терминал Linux / Linux terminal

```bash
.venv/bin/diskstream --tui
.venv/bin/diskstream --tui --lang en
```

Нужны терминал от 80×24, `curses` и PySide6 с `offscreen`. Графическое окно не открывается. Для локальных операций по-прежнему нужен Polkit.

| Клавиши | Действие / Action |
|---|---|
| F2 / F3 | Чтение / запись · Read / write |
| Tab, ↑↓, Enter | Выбор и изменение поля · Navigate and edit |
| Ctrl+U, Esc | Очистить поле, отменить · Clear, cancel |
| F4 / F6 | Журнал / запрос прав · Log / request access |
| F9 / F10 | Начать / выйти · Start / quit |
| Y | Подтвердить после просмотра предупреждения · Confirm after reviewing the warning |

## Разработка и сборка / Development

Для тестов в Linux из корня проекта:

```bash
.venv/bin/python -m pip install -e '.[dev]'
QT_QPA_PLATFORM=offscreen .venv/bin/python -m pytest -q
```

Для сборки инициализируй уже подключённый подмодуль [pyencase](https://github.com/dimkvin/pyencase). Выполняй команды на целевой ОС и архитектуре с Python 3.11+. Для Windows сначала подготовь [vendor_tools](vendor_tools/README.md).

```bash
git submodule update --init --recursive
python -m tools.pyencase doctor
python -m tools.pyencase build
python -m tools.pyencase make
python -m tools.pyencase make_nuitka_onefile
```

`build` создаёт standalone, `make` — сборку и установщик, `make_nuitka_onefile` — вариант в `output/portable/`. На флешку нужно копировать весь каталог `output/portable/`. Системные утилиты Linux устанавливаются отдельно. Конфигурация: [pyproject.toml](pyproject.toml). Подробнее: [спецификация](SPEC.md) · [Windows](docs/windows-backend.md) · [пакет зависимостей Debian](packaging/system-deps/README.md).

Команда `make` в корне репозитория выбирает portable на Linux и Windows. На macOS она запускает `python3 -m tools.pyencase make` для экспериментальной сборки `.app` и `.dmg` с Xcode Command Line Tools. Операции с локальными физическими дисками macOS пока не поддерживаются.

## Как помочь / Contributing

Полезны отзывы о первом запуске, переводы и результаты проверок на запасных носителях. В [Issues](https://github.com/dimkvin/DiskStream/issues) укажи ОС, версию, шаги и ожидаемый результат. Удали из журнала пароли, адреса, имена пользователей и серийные номера. Для изменений кода открой pull request с описанием проверки. [Как добавить язык](CONTRIBUTING.md).

*Issues and pull requests are welcome in Russian or English. Remove sensitive information before posting.*

**Лицензия / License:** [MIT](LICENSE). Внешние инструменты и библиотеки распространяются на собственных условиях. *Third-party components retain their own licenses.*

Версию и подпись автора можно увидеть по F1 в обоих интерфейсах или щелчком по логотипу в окне DiskStream.

<p align="center">
  <a href="https://github.com/dimkvin"><img src="resources/dk.svg" width="48" alt="Подпись автора · DK (@dimkvin)"></a>
</p>
