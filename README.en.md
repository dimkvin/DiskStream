<p align="center"><img src="resources/diskstream.svg" width="104" alt="DiskStream logo"></p>
<h1 align="center">DiskStream</h1>
<p align="center">
  <strong>Create and restore compressed disk images on Linux and Windows</strong><br>
  <a href="README.md">Русская версия</a> ·
  <a href="#installation">Installation</a> ·
  <a href="#remote-linux-disks">Remote Linux disks</a> ·
  <a href="https://github.com/dimkvin/DiskStream/issues">Issues</a>
</p>
<p align="center">
  <a href="https://web.tribute.tg/d/X1v"><img src="docs/coffee.svg" width="196" alt="Buy Dmitry a coffee via Tribute"></a>
</p>

DiskStream streams a physical disk or a range of logical sectors directly into a compressed `.img.xz` file. You can back up a single-board computer over SSH without removing its storage, then restore the image to a spare card attached to your PC.

![DiskStream reading a sample USB disk with three partitions into homelab.img.xz](docs/diskstream-en.png)

> [!WARNING]
> **Writing permanently replaces data.** Verify the destination model, serial number, capacity and sector range. Starting at LBA 0 can overwrite the partition table. Use a spare drive with no valuable data for your first test.

## Installation

For automatic environment setup, install the OS tools listed below and use [pyencase](https://github.com/dimkvin/pyencase). The launcher needs Python 3.8+ and prepares the project environment via uv.

```bash
git clone --recurse-submodules https://github.com/dimkvin/DiskStream.git
cd DiskStream
python3 -m tools.pyencase run -- --lang en
```

For an existing checkout initialize the submodule with `git submodule update --init --recursive`. On Windows use `py -3` instead of `python3`. For the Linux terminal add `--tui` after `--`.

Alternatively, run from source with Git and Python 3.11+ including `venv` and `pip`. The manual installation below installs PySide6 and Paramiko in a virtual environment without the submodule.

```bash
git clone https://github.com/dimkvin/DiskStream.git
cd DiskStream
```

### Linux

On Debian with Python 3.11+:

```bash
sudo apt install python3-venv python3-pip coreutils util-linux xz-utils pkexec openssh-client cifs-utils
python3 -m venv .venv
.venv/bin/python -m pip install -e .
.venv/bin/diskstream --lang en
```

On other distributions install equivalent packages. **Run DiskStream as a regular user, without sudo.** Local disk access requires a Polkit authentication agent in your session. Only a separate helper runs with elevated privileges via `pkexec`. Reading a remote disk into a local file does not require local disk access.

### Windows (PowerShell)

```powershell
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e .
.\.venv\Scripts\diskstream.exe --lang en
```

Place [RawWrite `dd.exe` 0.6 beta 3](https://reboottools.com/programs/dd-for-windows/), [XZ Utils `xz.exe` 5.8.5 or later](https://tukaani.org/xz/) and their required DLLs in one folder. Select it in **⚙ Settings**, then verify paths and versions. Check the external DD identity before approving each elevated operation. For key-based SSH install the system [OpenSSH Client](https://learn.microsoft.com/windows-server/administration/openssh/openssh_install_firstuse).

### Language

The default language is Russian. For a permanent change, select **⚙ → Language after restart → English**, save settings to `DiskStream.ini` and restart. For a single session, including when the program directory is read-only, use `--lang en` or `--lang ru`. Some system, remote and privileged helper diagnostics may still appear in Russian.

Choose **⚙ → Theme** for Neon (default), Christmas lights or New Year snowflakes. Press **OK** to apply immediately. In the Linux terminal, press **F5** to cycle themes. The selection lasts until exit unless saving to `DiskStream.ini` is enabled. Try **F1** for a seasonal greeting.

**Sound is off by default.** Enable “Soft sound on successful completion” in ⚙ or press **F7** in the Linux terminal. A brief chime plays on enable and after successful operations. Linux uses `paplay`, `pw-play` or `aplay` when available. DiskStream works without audio.

## Create your first image

1. Press **F2 · Read**. Choose a disk under **From**. Under **To**, choose a directory on a **different physical disk** and enter an `.img.xz` name.
2. Leave the entire disk selected or specify the first and last logical block addresses (LBAs) of a local range. Both endpoints are inclusive. The map enlarges small partitions for visibility; the numeric fields show exact values.
3. Check the size and select **Create image**. Use **F4** to review the log. If replacing an image, DiskStream uses a temporary file until the new image is ready.
4. To check the compressed stream independently, run `xz -t homelab.img.xz`. This cannot establish filesystem consistency or bootability. Test recovery on a spare drive before relying on a backup.

## Restore to a local disk

Press **F3 · Write**, choose an existing image and verify the destination. On Linux, unmount its partitions and disable any swap on them. Windows attempts to lock and dismount volumes during the operation. Red hatching marks overlaps. Review the confirmation carefully: cancelling later cannot undo completed writes.

**GPT handling:** When starting at LBA 0, the backup GPT option can extend the read range to fit the backup table after the last partition. On restore it relocates the backup GPT to the end of the destination disk. Disable it for a byte-for-byte copy without GPT changes. DiskStream does not resize filesystems.

## Remote Linux disks

**Read → Source → Linux over SSH** reads the entire disk with GPT unchanged. The remote host needs SSH, `lsblk`, `dd` and permission to read the device directly or via `sudo`. DiskStream only needs to be installed on your PC.

1. Enter the host and username. Leave the password blank for an SSH key or `ssh-agent`. With password authentication, verify a new host fingerprint independently before accepting it into `~/.ssh/known_hosts`.
2. Select **Connect** and choose a disk. The connection stays open and compression happens on your PC.
3. Choose storage outside the source disk. **A live image may be inconsistent.** Stop applications that write to the disk or boot from separate media for critical backups. The optional `fsfreeze` feature needs `sudo` and `util-linux`. It can block services for the entire read. A lost connection may require a reboot.

### Image storage

Storage is independent of the disk source:

- **Local folder:** any accessible directory, including pre-mounted network shares.
- **SMB:** connect to `//server/share` using a username, password and optional domain. Linux uses `cifs-utils`.
- **SSH:** use key authentication and the system OpenSSH client. Install `xz` on the storage server for image inspection and verification. Enter new names manually or choose an existing image from the remote list.

Passwords are never stored in `DiskStream.ini`.

## Linux terminal

```bash
.venv/bin/diskstream --tui --lang en
```

Use an interactive terminal of at least 80×24 with `curses` and PySide6. Qt runs offscreen for shared validation and operation handling. Local disk access still requires Polkit.

| Keys | Action |
|---|---|
| F2 / F3 | Read / write |
| Tab, ↑↓, Enter | Navigate and edit |
| Ctrl+U / Esc | Clear input / cancel |
| F4 / F6 | Log / request privileges |
| F9 / F10 | Start / exit |
| Y | Confirm after reading the warning; Enter and Esc decline |

## Development and packaging

Run the Linux tests from the project root:

```bash
.venv/bin/python -m pip install -e '.[dev]'
QT_QPA_PLATFORM=offscreen .venv/bin/python -m pytest -q
```

Build on the target OS and architecture with Python 3.11+. On Windows first place the tools described above in `vendor_tools/`. Initialize the [pyencase](https://github.com/dimkvin/pyencase) submodule and check the environment:

```bash
git submodule update --init --recursive
python -m tools.pyencase doctor
```

Choose a build command:

```bash
python -m tools.pyencase build                 # standalone
python -m tools.pyencase make                  # standalone and installer
python -m tools.pyencase make_nuitka_onefile   # portable
```

Copy the entire `output/portable/` directory when moving a portable build. Linux system tools remain external. See [pyproject.toml](pyproject.toml) for configuration and [SPEC.md](SPEC.md) for the detailed Russian specification.

Running `make` at the repository root selects portable builds on Linux and Windows. On macOS it runs `python3 -m tools.pyencase make` for experimental `.app` and `.dmg` packaging with Xcode Command Line Tools. Local physical disk operations on macOS are currently unsupported.

## Contributing and license

We welcome [issues](https://github.com/dimkvin/DiskStream/issues), translations and pull requests in English or Russian. Include the OS, version, steps, expected result and actual behavior. Remove credentials, hostnames, usernames and serial numbers from logs. See [CONTRIBUTING.md](CONTRIBUTING.md).

DiskStream is released under the [MIT License](LICENSE). Third-party libraries and utilities retain their own licenses.

Press F1 in either interface or click the DiskStream logo in the desktop window to see the version and the author's signature.

<p align="center">
  <a href="https://github.com/dimkvin"><img src="resources/dk.svg" width="48" alt="Author’s signature · DK (@dimkvin)"></a>
</p>
