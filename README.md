# CyberDeck — Lightweight TUI Command Center & Cyber-Deck

> **Proprietary software.** Copyright (c) 2026 Rza (ItzRza). **All Rights
> Reserved.** Viewing and personal execution via the official repository are
> permitted. Copying, modifying, creating derivative works, sublicensing, or
> redistributing the source or binaries is **strictly prohibited** without
> prior written permission. See [LICENSE](LICENSE).

CyberDeck is a keyboard-driven Windows terminal command center: live telemetry,
a real process manager, a dual-environment WSL/host console, a file browser, a
streaming recon pane, and a ready-to-run F4 command deck. It is one Python file
plus a PowerShell bootstrapper — no Electron, no browser runtime, no daemon.

Version **1.4.0**.

---

## One-line install

Open **Windows Terminal** as your normal user and run:

```powershell
irm https://raw.githubusercontent.com/ItzRza/CyberDeck/main/run.ps1 | iex
```

The bootstrapper is hosted at the official repository, so no environment
overrides are needed. It will:

1. detect WSL1 and offer to enable it;
2. show the Kali / Ubuntu / Windows-host menu;
3. install a private Python 3.10+ only if needed;
4. create `%LOCALAPPDATA%\CyberDeck\.venv` and install `textual`, `rich`, `psutil`;
5. install/refresh `cyberdeck.py` and write the `deck` / `cyber` shims;
6. launch the TUI directly in the chosen environment.

On later runs, skip the bootstrap:

```powershell
deck
deck --distro kali
deck --distro Ubuntu
deck --host
deck --doctor
deck --selftest
```

`cyber` and `cyberdeck` are aliases. The generated shims live in
`%LOCALAPPDATA%\CyberDeck\bin` and, when writable, in
`%LOCALAPPDATA%\Microsoft\WindowsApps` (already on `PATH`).

---

## Automatic WSL1 + Kali/Ubuntu setup

The bootstrap runs the environment flow **before** launching the TUI.

### 1. WSL1 detection

CyberDeck checks `Microsoft-Windows-Subsystem-Linux` and `wsl.exe`. If WSL1 is
not available, it asks exactly:

```text
WSL1 is not installed. Would you like to enable WSL1 and install a Linux security distro now? (Y/N)
```

Choosing **Y**:

- elevates with `Start-Process powershell -Verb RunAs` when the current shell is
  not already administrator;
- runs:

  ```powershell
  dism.exe /online /enable-feature /featurename:Microsoft-Windows-Subsystem-Linux /all /norestart
  wsl --set-default-version 1
  ```

- if Windows reports `3010` (reboot required), prints a clear reboot message and
  continues in a safe mode instead of pretending the install succeeded.

Choosing **N** leaves the system untouched and continues to the distro menu,
where Windows-host mode is always available.

### 2. Kali / Ubuntu selector

The bootstrap reads `wsl -l -v` (`wsl -l -q` fallback) and renders a colored
menu:

```text
  +--------------------------------------------------------------+
  |  SELECT ENVIRONMENT                                          |
  +--------------------------------------------------------------+
   [1] Kali Linux (WSL1)   kali-linux | WSL1 | Running
   [2] Ubuntu (WSL1)       Ubuntu | WSL1 | Stopped
   [3] Windows Native Host Only   no WSL required

  Select an environment [1-3]:
```

- If the distro is missing, it offers to install it:
  - Kali: `wsl --install -d kali-linux --no-launch`, then `wsl --set-version kali-linux 1`
  - Ubuntu: `wsl --install -d Ubuntu --no-launch`, then `wsl --set-version Ubuntu 1`
- If the distro exists on WSL2, it offers to convert it to WSL1 (the conversion
  can take several minutes).
- After installation it initializes the distro as root, verifies registration,
  and passes the **exact installed name** to the app.
- Admin-required steps run through a temporary elevated PowerShell helper; the
  UAC prompt is the only interaction.

### 3. No double prompt

The selected environment is passed as:

```powershell
cyberdeck.py --distro kali-linux
cyberdeck.py --distro Ubuntu
cyberdeck.py --distro host
```

Because `--distro` is present, the Python TUI boots directly into that
environment and does not show a second selector.

At runtime, switch environments without restarting:

- press **`Ctrl+K`**, or
- type **`env`** at the prompt.

Both open the same Kali / Ubuntu / host selector. `distro <name>` and `host`
remain available as direct commands.

### Manual fallback

If automatic installation is unavailable (older `wsl.exe` without
`--no-launch`, policy restrictions, or a failed UAC prompt), use:

```powershell
# feature (elevated, then reboot)
dism.exe /online /enable-feature /featurename:Microsoft-Windows-Subsystem-Linux /all /norestart

# after reboot
wsl --set-default-version 1
wsl --install -d kali-linux --no-launch
wsl --set-version kali-linux 1

# or
wsl --install -d Ubuntu --no-launch
wsl --set-version Ubuntu 1
```

Then install the security toolchain inside the distro:

```bash
sudo apt update
sudo apt install -y nmap dnsutils whois curl iproute2 openssh-client traceroute
```

CyberDeck's `deps` command performs the same install after a confirmation.

### Non-interactive flags

| Flag | Effect |
| --- | --- |
| `-NoWslSetup` | skip WSL detection and the menu; host mode unless `-Distro` |
| `-Distro NAME` | preselect `kali`, `ubuntu`, `host`, or an exact distro name |
| `-SelectOnly` | print the resolved selection and exit (diagnostic) |
| `-NoLaunch` | install only; skips the WSL menu |
| `-SelfTest` | headless UI test; skips the menu |
| `-NoRegister` | do not modify WindowsApps, PATH, or the PowerShell profile |

Environment equivalents: `CYBERDECK_NO_WSL_SETUP=1`, `CYBERDECK_DISTRO=...`,
`CYBERDECK_SELECT_ONLY=1`.

---

## Keyboard shortcuts

| Key | Action |
| --- | --- |
| `F1` | Full Cyber-Deck: telemetry, files, network/processes, shell |
| `F2` | Full-screen hacker terminal |
| `F3` | Split recon: shell left, live diagnostics right |
| `F4` | CYBER OPS ready-to-run command deck |
| `Ctrl+K` | Environment selector (Kali / Ubuntu / Windows host) |
| `Ctrl+G` | Custom persistent script manager |
| `Ctrl+Q` | Quit, kill child processes, restore the console |
| `Ctrl+C` | Interrupt the running command / process tree |
| `Ctrl+T` | Cycle the live theme |
| `Ctrl+F` | Focus the process filter |
| `Ctrl+L` | Clear the focused console |
| `F5` | Fill recon with a localhost port scan |
| `F6` | Fill recon with a DNS query |
| `F7` | Fill recon with a LAN host-discovery sweep |
| `?` | Help overlay |
| `Tab` | Move focus |

File browser: `n` new file, `Ctrl+N` new folder, `r` rename, `Del` delete,
`z` zip, `o` Explorer, `t` terminal here, `h` show/hide dot entries.

Process table: type to filter, `k`/`Del` to kill, `r` to refresh.

---

## CYBER OPS command deck (F4)

`F4` — or typing `ops` / `commands` — opens the ready-to-run command deck with
**100+ curated commands**. The list is filtered by the selected environment:
Windows entries on the host, WSL entries in Kali/Ubuntu, and shared recon
entries everywhere.

| Key | Action |
| --- | --- |
| `Enter` | Run the selected command in the shell or F3 recon pane |
| `i` | Insert the command into the prompt for editing before running |
| `/` | Filter by category, title, or command text |
| `Esc` | Close the deck |

Categories and examples:

- **RECON** — `nmap` top-100 ports, common ports, service/version probe,
  current-LAN discovery, `dig` A/MX/trace, `whois`, TLS certificate, HTTP
  headers/timing, public IP, ping, traceroute, LAN census, and internet context.
- **NET** — `ss -tulpn`, `ip -brief address`, `ip route`, `/etc/resolv.conf`
  (WSL); `netstat -ano`, `ipconfig /all`, `route print`, `arp -a`,
  `Get-NetTCPConnection` (Windows).
- **SYS** — `uname -a`, `df -h`, `free -h`, top CPU processes, `who`, `last`,
  `journalctl` (WSL); process/OS/event/account queries and `powercfg`
  battery report (Windows).
- **WIFI** — `wifi status`, `netsh wlan` interfaces/profiles/nearby networks,
  and `Get-NetAdapter`.
- **LAB** — authorized web assessment scanners (`whatweb`, `nikto`, `gobuster`,
  `ffuf`, `wpscan`, `nuclei`). These require a second confirmation, and targets
  must be systems you own or have written permission to test.
- **CUSTOM** — your own persistent scripts (see below).

`{lan}` is replaced with the current LAN `/24`; commands containing `{target}`
prompt for a host/IP before running. `deps` installs missing WSL tools
(`nmap`, `dig`, `whois`, `curl`, `ss`, `ip`, `ssh`, `traceroute`). On Windows,
`nmap`/`openssl` are optional; the Windows-specific entries use built-in
PowerShell tools such as `Test-NetConnection`, `Resolve-DnsName`, and
`Get-NetTCPConnection`. `labdeps` installs the optional WSL web scanners
(`nikto`, `whatweb`, `gobuster`, `ffuf`, `dirb`, `wpscan`); `nuclei` is not in
the distro repositories and can be installed separately.

Everything is real output from real tools — no fake "hacking" animation. Use
scans only on systems and networks you own or are explicitly authorized to
test. Exploit automation, credential brute force, payload generation, and
evasion tooling are intentionally **not** bundled; you can add lab-specific
tooling with the custom script manager at your own responsibility.

---

## LAN census and global internet context

### `lanmap [cidr]`

Scans the **local/private network only** and prints a device table:

```text
LAN CENSUS 192.168.1.0/24
IP             HOST              MAC / VENDOR
192.168.1.1    router            00:11:22:33:44:55 · ...
192.168.1.42   laptop.local      ...
devices up: 12
```

- Default: current LAN `/24`.
- Allowed: RFC1918, loopback, link-local, maximum `/22` (1024 addresses).
- Requires a confirmation every time.
- Uses `nmap -sn` in the selected environment; install nmap with `deps`
  (WSL) or the Windows build on the host.
- Prints a clear refusal for public or oversized ranges.

### `world`

Passive internet context — **no scanning**:

- public IP, ASN, ISP/org, city/country;
- World Bank estimate of global internet users (latest available year,
  percentage of population);
- an explicit note that this is an estimate, not a device census.

### Why not scan the whole internet?

A `0.0.0.0/0` nmap sweep is not a legitimate “count all computers” feature:

- over 4 billion IPv4 addresses (plus IPv6) would be probed; it is abusive,
  extremely slow, and illegal/unauthorized in most jurisdictions;
- NAT, firewalls, rate limits and offline hosts mean the result would be wrong;
- global device counts come from measurement/estimate projects, not a single
  scan.

CyberDeck refuses public/oversized inputs in `lanmap` and `netscan`. For
authorized public targets, use `ports <host>`, `http`, `dns`, or an explicit
`recon` command. Global statistics are provided by `world`.

---

## Custom scripts (persistent)

`Ctrl+G` — or `scripts` at the prompt — opens the custom script manager.

- Scripts are stored under `%LOCALAPPDATA%\CyberDeck\custom` (not `%TEMP%`, so
  they survive reboots).
- `a` creates a new script; `e` edits; `d` deletes; `o` opens the folder.
- `Enter` runs the script; `i` inserts the launch command into the prompt.
- Host scripts use `.ps1`; WSL scripts use `.sh`.
- A filename starting with `recon-` runs in the F3 recon pane.
- Manual drop-in: put a `.ps1` or `.sh` file into the folder yourself; it appears
  the next time you open the manager or the F4 deck.
- Custom scripts also appear as the **CUSTOM** category in `F4`.
- Scripts execute with your user privileges. Only run scripts you trust.

Example manual WSL script `%LOCALAPPDATA%\CyberDeck\custom\recon-lab.sh`:

```bash
#!/usr/bin/env bash
# my authorized lab recon
nmap -sT -Pn --top-ports 100 127.0.0.1
dig +short example.com A
```

Override the folder for a different location:

```powershell
$env:CYBERDECK_SCRIPTS_DIR = "D:\cyberdeck-scripts"
```

---

## Built-in commands

Type at the `host»`, `kali»` or `ubuntu»` prompt. Anything not listed is sent to
the selected environment.

| Command | Action |
| --- | --- |
| `env` | Open the Kali / Ubuntu / host selector (same as `Ctrl+K`) |
| `env vars` | View environment variables (sensitive names masked) |
| `env NAME=VALUE` | Set for this session and persist to the user environment |
| `theme [name]` | List or switch themes |
| `ops` / `commands` | Open the F4 CYBER OPS command deck |
| `scripts` / `custom` | Open the persistent custom script manager (Ctrl+G) |
| `labdeps` | Install optional WSL web scanners (nikto/whatweb/gobuster/ffuf/dirb/wpscan) |
| `netscan [cidr]` | `nmap -sn` host-discovery sweep; private LAN, max `/22` |
| `lanmap [cidr]` | LAN device census with IP/host/MAC table (private, max `/22`) |
| `world` | Public IP/ASN + World Bank global internet-user estimate |
| `ports [host]` | `nmap -sT -Pn --top-ports 100`; defaults to `127.0.0.1` |
| `scan [host]` | Alias for `ports` |
| `dns <domain>` | `dig` (WSL) or `Resolve-DnsName` (host) |
| `http <url>` | `curl -I` headers (`curl.exe` on host) |
| `trace <host>` | `traceroute` (WSL) or `tracert` (host) |
| `wifi [status\|on\|off\|toggle]` | Inspect or switch the wireless adapter |
| `exit` | Close the deck cleanly |
| `deps` | Check/install nmap, dig, whois, curl, ss, ip, ssh, traceroute |
| `recon <cmd>` | Run a command in the F3 recon pane |
| `distro <name>` | Switch WSL distro directly |
| `host` | Switch to Windows PowerShell |
| `ps [filter]` / `kill <pid>` | Process list / instant kill |
| `sysinfo` / `metrics` | Telemetry dump / memory and worker metrics |
| `cd` / `pwd` | Persistent working directory for later commands |
| `!<cmd>` | Suspend the TUI for a real interactive program (`ssh`, `vim`, …) |

`ports` and `netscan` switch to **F3** and stream `nmap` output live. Install
`nmap` in the distro with `deps`. `wifi` changes generally require an elevated
terminal; failures are reported, not hidden.

### Themes

```
theme matrix
theme cyberpunk
theme mr-robot
theme amber-crt
theme stealth
```

`Ctrl+T` cycles. Themes are registered as real Textual themes, so borders,
tables, inputs, and scrollbars follow the palette.

---

## Measured performance

Measured on Windows 11, Python 3.15.2, Textual 8.2.8, 8 logical cores:

| Measurement | Result |
| --- | --- |
| `import cyberdeck` (Textual, Rich, psutil, widgets) | **0.45 s** |
| RSS immediately after import + construct | **48.3 MB** |
| RSS running, 150×48 headless, idle | **67.7 MB / 9 threads** |
| `deck --version` through the shim (warm) | **0.85 s** |
| Bootstrap, second run, menu skipped (version + dependency check) | **1.69 s** |
| First dependency install | dominated by PyPI (typically 15–40 s) |

**The original 35 MB / 0.5 s targets are not achievable with CPython +
Textual.** Importing Textual and Rich alone exceeds 35 MB before a widget
exists, and the import itself is ~0.45 s. CyberDeck stays lean where it can:
no Electron, no browser, no daemon, no database, Pygments loaded only when a
preview opens, public-IP lookup optional with `--no-wan`, and no telemetry polling
in `F2` mode. Reaching the original numbers requires a custom ANSI renderer or
a compiled UI — a different architecture.

## Security and privacy

- **No telemetry, analytics, or accounts.** The app's only outbound request is
  the public-IP lookup (`api.ipify.org`, fallbacks `ifconfig.me`,
  `icanhazip.com`) once at startup and every 10 minutes. Disable with
  `--no-wan` or `"wan": false` in `config.json`.
- **Admin-gated actions fail loudly** — Wi-Fi/Bluetooth toggles and WSL feature
  changes surface the PowerShell/UAC error.
- **Kill guard** — refuses PID ≤ 4 and its own PID; the table asks for
  confirmation.
- **Permanent delete** — `Del` does not use the Recycle Bin; the confirmation
  shows the exact path.
- **Masked environment viewer** — names containing `KEY`, `TOKEN`, `SECRET`,
  `PASS`, `CRED`, `AUTH`, or `SESSION` are masked.
- **WSL apt install** runs as root only after an explicit confirmation and only
  inside the selected distro.

## Troubleshooting

**`run.ps1 cannot be loaded because running scripts is disabled`**
Use `powershell -NoProfile -ExecutionPolicy Bypass -File .\run.ps1`, or use the
`irm | iex` form (no file is loaded).

**WSL1 prompt appears on every new machine / reboot required**
Enabling `Microsoft-Windows-Subsystem-Linux` commonly requires a reboot. The
bootstrap reports `3010` and asks you to reboot; re-run the one-liner afterward.
Use `-NoWslSetup` while you only want the Windows host.

**Automatic distro install failed**
Update WSL (`wsl --update`) or install manually with the commands in the manual
fallback section. Automatic installation requires `wsl --install --no-launch`.

**`wsl --set-version` takes a long time**
Converting a distro's filesystem can take several minutes. Do not close the
elevated window.

**`deck` is not found**
Open a new terminal, or use
`%LOCALAPPDATA%\CyberDeck\bin\deck.cmd`. Re-run without `-NoRegister` to add the
shim directory to PATH when WindowsApps is not writable.

**`nmap: command not found`**
Run `deps` in the selected environment, or install it inside the distro.

**Wi-Fi command says access denied**
Run Windows Terminal as administrator for adapter toggles.

**Colors or borders look broken**
Use Windows Terminal and a font with box-drawing/block coverage (Cascadia Mono,
JetBrains Mono, Consolas). Try `theme stealth`.

**Crash logs**
`%LOCALAPPDATA%\CyberDeck\crash.log`. `deck --doctor` prints versions, WSL
status, host tools, and active paths. Set `CYBERDECK_DEBUG=1` for bootstrap
stack traces.

---

## License & Copyright Notice

**CyberDeck is proprietary software, not open source.**

**Copyright (c) 2026 Rza (ItzRza). All Rights Reserved.**

Viewing the source and personally executing CyberDeck through the official
repository are permitted. **However**, copying, cloning for redistribution,
modifying, creating derivative works, sublicensing, or commercial/public
redistribution of the source code, binaries, installers, or any part of the
project is **strictly prohibited** without explicit prior written permission
from the copyright holder.

You may not remove or alter copyright, license, or proprietary notices. The
software is provided **"AS IS"**, without warranty of any kind, and the
copyright holder is not liable for any damages arising from its use.

See [LICENSE](LICENSE) for the complete terms. Permission requests:
<https://github.com/ItzRza>.

---

## Repository layout

```text
run.ps1           WSL1 setup, distro menu, Python/venv bootstrap, shims, launch
cyberdeck.py      the entire Textual TUI (single file)
requirements.txt  textual / rich / psutil
version.txt       update check
README.md
LICENSE           proprietary, All Rights Reserved
.gitignore
```

## Development

Development and testing are permitted only for the copyright holder and
authorized contributors.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe cyberdeck.py --selftest
.\.venv\Scripts\python.exe cyberdeck.py --doctor
.\.venv\Scripts\python.exe cyberdeck.py --host
```

Bootstrap from the working tree without touching your profile or PATH:

```powershell
$env:CYBERDECK_NO_REGISTER='1'
powershell -ExecutionPolicy Bypass -File .\run.ps1 -NoWslSetup -NoLaunch
```
