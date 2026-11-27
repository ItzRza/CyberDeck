#!/usr/bin/env python3
"""
CyberDeck - a terminal command center for Windows, WSL and the local host.

Copyright (c) 2026 Rza (ItzRza) - All Rights Reserved.
This file is proprietary source-available software. See LICENSE.

Single-file Textual application. Launched by run.ps1, but also runnable directly:

    python cyberdeck.py --help

Design rules:
  * every panel shows real data from psutil / subprocesses, never fake animation;
  * long-running commands stream through an asyncio pipe so the UI never blocks;
  * child processes are tracked and killed when the deck exits;
  * WSL, host and file-system access are explicit - nothing is written outside
    %LOCALAPPDATA%\\CyberDeck unless the user asks for it.
"""

from __future__ import annotations

import argparse
import asyncio
import ipaddress
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import traceback
import urllib.request
import zipfile
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Iterable, Optional

import psutil
import textual
from rich.markup import escape
from rich.table import Table
from rich.text import Text
from textual import work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.theme import Theme
from textual.widgets import (
    Button,
    Checkbox,
    DataTable,
    DirectoryTree,
    Footer,
    Header,
    Input,
    Label,
    ListItem,
    ListView,
    RichLog,
    Static,
    TextArea,
)

APP_NAME = "CyberDeck"
APP_VERSION = "1.4.0"
IS_WINDOWS = os.name == "nt"
HOME = Path.home()
LOCALAPPDATA = Path(
    os.environ.get("LOCALAPPDATA") or (HOME / "AppData" / "Local")
)
DATA_DIR = LOCALAPPDATA / "CyberDeck"
CONFIG_PATH = DATA_DIR / "config.json"
CRASH_LOG = DATA_DIR / "crash.log"
SCRIPTS_DIR = Path(
    os.environ.get("CYBERDECK_SCRIPTS_DIR") or (DATA_DIR / "custom")
)

CREATE_NO_WINDOW = 0x08000000 if IS_WINDOWS else 0
TOOLS = ("nmap", "dig", "whois", "curl", "ss", "ip", "ssh", "traceroute")
TOOL_PACKAGES = (
    "nmap",
    "dnsutils",
    "whois",
    "curl",
    "iproute2",
    "openssh-client",
    "traceroute",
)
HOST_TOOLS = ("powershell", "taskkill", "netsh", "powercfg", "explorer")
INTERACTIVE_COMMANDS = {
    "ssh",
    "vim",
    "vi",
    "nano",
    "htop",
    "top",
    "less",
    "more",
    "tmux",
    "screen",
    "man",
}


# --------------------------------------------------------------------------- #
# Themes
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class ThemeSpec:
    key: str
    label: str
    primary: str
    secondary: str
    accent: str
    bg: str
    surface: str
    panel: str
    fg: str
    success: str
    warning: str
    error: str

    def to_textual(self) -> Theme:
        return Theme(
            name=self.key,
            primary=self.primary,
            secondary=self.secondary,
            accent=self.accent,
            foreground=self.fg,
            background=self.bg,
            surface=self.surface,
            panel=self.panel,
            success=self.success,
            warning=self.warning,
            error=self.error,
            dark=True,
        )


THEMES: dict[str, ThemeSpec] = {
    "matrix": ThemeSpec(
        key="matrix",
        label="Matrix",
        primary="#00ff41",
        secondary="#00b32c",
        accent="#9dffb0",
        bg="#020803",
        surface="#05130a",
        panel="#071b0d",
        fg="#b9ffc7",
        success="#39ff14",
        warning="#ffd166",
        error="#ff3b3b",
    ),
    "cyberpunk": ThemeSpec(
        key="cyberpunk",
        label="Cyberpunk",
        primary="#ff2a6d",
        secondary="#05d9e8",
        accent="#d1f7ff",
        bg="#0a0118",
        surface="#160a2b",
        panel="#1b0f33",
        fg="#f8f0ff",
        success="#00ff9f",
        warning="#f9c80e",
        error="#ff3864",
    ),
    "mr-robot": ThemeSpec(
        key="mr-robot",
        label="Mr. Robot",
        primary="#ff003c",
        secondary="#8d8d8d",
        accent="#f2f2f2",
        bg="#060606",
        surface="#0e0e0e",
        panel="#141414",
        fg="#d6d6d6",
        success="#8bff9e",
        warning="#ffb000",
        error="#ff2d55",
    ),
    "amber-crt": ThemeSpec(
        key="amber-crt",
        label="Amber CRT",
        primary="#ffb000",
        secondary="#b87a00",
        accent="#ffe0a3",
        bg="#0d0800",
        surface="#171000",
        panel="#211700",
        fg="#ffd98a",
        success="#ffd166",
        warning="#ff9e00",
        error="#ff5a00",
    ),
    "stealth": ThemeSpec(
        key="stealth",
        label="Stealth",
        primary="#8fa1b3",
        secondary="#5c6b7a",
        accent="#e2ecf6",
        bg="#07090c",
        surface="#0d1117",
        panel="#11161d",
        fg="#c9d4e0",
        success="#6ee7a8",
        warning="#e5c07b",
        error="#ff6b81",
    ),
}
THEME_ORDER = tuple(THEMES)


# --------------------------------------------------------------------------- #
# Ready-to-run command deck (F4)
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class OpCommand:
    category: str
    title: str
    command: str
    channel: str = "shell"
    platform: str = "any"
    target_default: str = "127.0.0.1"
    active: bool = False


@dataclass(frozen=True)
class OpSelection:
    action: str
    command: str
    channel: str
    target_default: str
    active: bool = False


@dataclass(frozen=True)
class CustomScript:
    name: str
    path: Path
    channel: str
    platform: str


def sanitize_script_name(name: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "-", name.strip()).strip(".-")
    return cleaned[:64]


def script_extension(env_name: str) -> str:
    return ".ps1" if env_name == "host" else ".sh"


def read_custom_script(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8-sig")
    except Exception:
        return ""


def list_custom_scripts(env_name: str) -> list[CustomScript]:
    extension = script_extension(env_name)
    if not SCRIPTS_DIR.exists():
        return []
    result: list[CustomScript] = []
    platform = "host" if extension == ".ps1" else "wsl"
    try:
        paths = sorted(SCRIPTS_DIR.glob(f"*{extension}"))
    except OSError:
        return []
    for path in paths:
        try:
            if not path.is_file():
                continue
        except OSError:
            continue
        stem = path.stem
        channel = (
            "recon"
            if stem.lower().startswith(("recon-", "recon_"))
            else "shell"
        )
        display = re.sub(r"^recon[-_]", "", stem, flags=re.IGNORECASE) or stem
        result.append(
            CustomScript(
                name=display,
                path=path,
                channel=channel,
                platform=platform,
            )
        )
    return result


def save_custom_script(
    env_name: str,
    name: str,
    body: str,
    channel: str,
    old_path: Optional[Path] = None,
) -> tuple[bool, str, Optional[Path]]:
    safe = sanitize_script_name(name)
    if not safe:
        return False, "script name is empty or invalid", None
    extension = script_extension(env_name)
    prefix = "recon-" if channel == "recon" else ""
    target = SCRIPTS_DIR / f"{prefix}{safe}{extension}"
    try:
        SCRIPTS_DIR.mkdir(parents=True, exist_ok=True)
        if target.exists() and (
            old_path is None or target.resolve() != old_path.resolve()
        ):
            return False, f"{target.name} already exists", None
        if not body.endswith("\n"):
            body += "\n"
        if extension == ".sh":
            body = body.replace("\r\n", "\n").replace("\r", "\n")
        encoding = "utf-8-sig" if extension == ".ps1" else "utf-8"
        target.write_text(body, encoding=encoding)
        if (
            old_path is not None
            and old_path.exists()
            and old_path.resolve() != target.resolve()
        ):
            old_path.unlink()
    except Exception as exc:
        return False, f"{type(exc).__name__}: {exc}", None
    return True, f"saved {target.name}", target


def script_launch_command(env_name: str, path: Path) -> str:
    if env_name == "host":
        return f"& {ps_quote(str(path))}"
    drive = path.drive[:1].lower()
    if drive:
        rest = str(path)[2:].replace("\\", "/")
        wsl_path = f"/mnt/{drive}{rest}"
    else:
        wsl_path = str(path).replace("\\", "/")
    return f"bash {sh_quote(wsl_path)}"


OPS_COMMANDS: tuple[OpCommand, ...] = (
    # -- RECON ------------------------------------------------------------- #
    OpCommand(
        "RECON",
        "Top 100 TCP ports on localhost",
        "nmap -sT -Pn --top-ports 100 127.0.0.1",
        "recon",
    ),
    OpCommand(
        "RECON",
        "Common service ports",
        "nmap -sT -Pn -p 22,80,443,3389,8080 127.0.0.1",
        "recon",
    ),
    OpCommand(
        "RECON",
        "Service / version probe (authorized target)",
        "nmap -sT -sV -Pn -p 22,80,443 {target}",
        "recon",
        target_default="127.0.0.1",
    ),
    OpCommand(
        "RECON",
        "Test a TCP port (Windows)",
        "Test-NetConnection -ComputerName {target} -Port 443 | "
        "Select-Object ComputerName,RemotePort,TcpTestSucceeded",
        "recon",
        platform="host",
        target_default="127.0.0.1",
    ),
    OpCommand(
        "RECON",
        "Discover hosts on the current LAN",
        "nmap -sn {lan}",
        "recon",
    ),
    OpCommand(
        "RECON",
        "LAN census with device table (current /24)",
        "lanmap",
        "shell",
    ),
    OpCommand(
        "RECON",
        "Internet context + global user estimate",
        "world",
        "shell",
    ),
    OpCommand(
        "RECON",
        "DNS A record",
        "dig +short example.com A",
        "recon",
    ),
    OpCommand(
        "RECON",
        "DNS MX records",
        "dig +short example.com MX",
        "recon",
    ),
    OpCommand(
        "RECON",
        "DNS delegation trace",
        "dig +trace example.com",
        "recon",
    ),
    OpCommand(
        "RECON",
        "WHOIS registration",
        "whois example.com",
        "recon",
    ),
    OpCommand(
        "RECON",
        "TLS certificate (WSL)",
        "echo | openssl s_client -connect example.com:443 "
        "-servername example.com 2>/dev/null | "
        "openssl x509 -noout -subject -issuer -dates",
        "recon",
        platform="wsl",
    ),
    OpCommand(
        "RECON",
        "HTTP headers (WSL)",
        "curl -sS -I https://example.com",
        "recon",
        platform="wsl",
    ),
    OpCommand(
        "RECON",
        "HTTP headers (Windows)",
        "curl.exe -sS -I https://example.com",
        "recon",
        platform="host",
    ),
    OpCommand(
        "RECON",
        "Public IP (WSL)",
        "curl -sS https://ifconfig.me",
        "recon",
        platform="wsl",
    ),
    OpCommand(
        "RECON",
        "Public IP (Windows)",
        "curl.exe -sS https://ifconfig.me",
        "recon",
        platform="host",
    ),
    OpCommand(
        "RECON",
        "HTTP status + timing (WSL)",
        'curl -sS -o /dev/null -w "%{http_code} %{time_total}s\\n" '
        "https://example.com",
        "recon",
        platform="wsl",
    ),
    OpCommand(
        "RECON",
        "HTTP status + timing (Windows)",
        'curl.exe -sS -o NUL -w "%{http_code} %{time_total}s" '
        "https://example.com",
        "recon",
        platform="host",
    ),
    OpCommand(
        "RECON",
        "Ping target (WSL)",
        "ping -c 4 example.com",
        "recon",
        platform="wsl",
    ),
    OpCommand(
        "RECON",
        "Ping target (Windows)",
        "ping -n 4 example.com",
        "recon",
        platform="host",
    ),
    OpCommand(
        "RECON",
        "Traceroute (WSL)",
        "traceroute example.com",
        "recon",
        platform="wsl",
    ),
    OpCommand(
        "RECON",
        "Trace route (Windows)",
        "tracert example.com",
        "recon",
        platform="host",
    ),
    OpCommand(
        "RECON",
        "DNS query (Windows)",
        "Resolve-DnsName example.com | Format-Table -AutoSize",
        "shell",
        platform="host",
    ),
    OpCommand(
        "RECON",
        "Nslookup (Windows)",
        "nslookup example.com",
        "shell",
        platform="host",
    ),
    # -- NET --------------------------------------------------------------- #
    OpCommand(
        "NET",
        "Listening sockets (WSL)",
        "ss -tulpn",
        "recon",
        platform="wsl",
    ),
    OpCommand(
        "NET",
        "Established connections (WSL)",
        "ss -tunp state established",
        "recon",
        platform="wsl",
    ),
    OpCommand(
        "NET",
        "Interface addresses (WSL)",
        "ip -brief address",
        "shell",
        platform="wsl",
    ),
    OpCommand(
        "NET",
        "Routing table (WSL)",
        "ip route",
        "shell",
        platform="wsl",
    ),
    OpCommand(
        "NET",
        "Resolver configuration (WSL)",
        "cat /etc/resolv.conf",
        "shell",
        platform="wsl",
    ),
    OpCommand(
        "NET",
        "Listening ports (Windows)",
        'netstat -ano | Select-String "LISTENING"',
        "recon",
        platform="host",
    ),
    OpCommand(
        "NET",
        "Full IP configuration (Windows)",
        "ipconfig /all",
        "shell",
        platform="host",
    ),
    OpCommand(
        "NET",
        "Routing table (Windows)",
        "route print",
        "shell",
        platform="host",
    ),
    OpCommand(
        "NET",
        "ARP cache (Windows)",
        "arp -a",
        "shell",
        platform="host",
    ),
    OpCommand(
        "NET",
        "TCP listeners (Windows)",
        "Get-NetTCPConnection -State Listen | "
        "Sort-Object LocalPort | Format-Table -AutoSize",
        "shell",
        platform="host",
    ),
    # -- SYS --------------------------------------------------------------- #
    OpCommand(
        "SYS",
        "Kernel / OS identity (WSL)",
        "uname -a",
        "shell",
        platform="wsl",
    ),
    OpCommand(
        "SYS",
        "Disk usage (WSL)",
        "df -h",
        "shell",
        platform="wsl",
    ),
    OpCommand(
        "SYS",
        "Memory usage (WSL)",
        "free -h",
        "shell",
        platform="wsl",
    ),
    OpCommand(
        "SYS",
        "Top CPU processes (WSL)",
        "ps aux --sort=-%cpu | head -15",
        "shell",
        platform="wsl",
    ),
    OpCommand(
        "SYS",
        "Logged-in users (WSL)",
        "who",
        "shell",
        platform="wsl",
    ),
    OpCommand(
        "SYS",
        "Recent logins (WSL)",
        "last -n 10",
        "shell",
        platform="wsl",
    ),
    OpCommand(
        "SYS",
        "Recent journal (WSL)",
        "journalctl -n 20 --no-pager",
        "shell",
        platform="wsl",
    ),
    OpCommand(
        "SYS",
        "Top CPU processes (Windows)",
        "Get-Process | Sort-Object CPU -Descending | "
        "Select-Object -First 15 Name,CPU,WorkingSet64",
        "shell",
        platform="host",
    ),
    OpCommand(
        "SYS",
        "Operating system info (Windows)",
        "Get-CimInstance Win32_OperatingSystem | "
        "Select-Object Caption,Version,LastBootUpTime",
        "shell",
        platform="host",
    ),
    OpCommand(
        "SYS",
        "Recent system events (Windows)",
        "Get-WinEvent -LogName System -MaxEvents 10 | "
        "Format-Table TimeCreated,Id,ProviderName",
        "shell",
        platform="host",
    ),
    OpCommand(
        "SYS",
        "Local accounts (Windows)",
        "Get-LocalUser | Format-Table Name,Enabled,LastLogon",
        "shell",
        platform="host",
    ),
    OpCommand(
        "SYS",
        "Battery report (Windows)",
        'powercfg /batteryreport /output "$env:TEMP\\battery-report.html"',
        "shell",
        platform="host",
    ),
    # -- WIFI -------------------------------------------------------------- #
    OpCommand(
        "WIFI",
        "Wi-Fi status (CyberDeck)",
        "wifi status",
        "shell",
        platform="host",
    ),
    OpCommand(
        "WIFI",
        "Wireless interfaces",
        "netsh wlan show interfaces",
        "shell",
        platform="host",
    ),
    OpCommand(
        "WIFI",
        "Saved Wi-Fi profiles",
        "netsh wlan show profiles",
        "shell",
        platform="host",
    ),
    OpCommand(
        "WIFI",
        "Nearby Wi-Fi networks",
        "netsh wlan show networks mode=bssid",
        "shell",
        platform="host",
    ),
    OpCommand(
        "WIFI",
        "Network adapters",
        "Get-NetAdapter | "
        "Format-Table Name,InterfaceDescription,Status,LinkSpeed",
        "shell",
        platform="host",
    ),
    # -- RECON extended ---------------------------------------------------- #
    OpCommand(
        "RECON",
        "Full TCP port sweep on localhost (slow)",
        "nmap -sT -Pn -p- 127.0.0.1",
        "recon",
    ),
    OpCommand(
        "RECON",
        "Top 1000 TCP ports on localhost",
        "nmap -sT -Pn --top-ports 1000 127.0.0.1",
        "recon",
    ),
    OpCommand(
        "RECON",
        "HTTP title + headers via NSE",
        "nmap -sT --script http-title,http-headers -p 80,443,8080 127.0.0.1",
        "recon",
    ),
    OpCommand(
        "RECON",
        "TLS cipher enumeration via NSE",
        "nmap -sT --script ssl-enum-ciphers -p 443 127.0.0.1",
        "recon",
    ),
    OpCommand(
        "RECON",
        "DNS brute force via NSE (authorized domain)",
        "nmap -sT --script dns-brute example.com",
        "recon",
    ),
    OpCommand(
        "RECON",
        "DNS AAAA record",
        "dig +short example.com AAAA",
        "recon",
    ),
    OpCommand(
        "RECON",
        "DNS name servers",
        "dig +short example.com NS",
        "recon",
    ),
    OpCommand(
        "RECON",
        "DNS TXT records",
        "dig +short example.com TXT",
        "recon",
    ),
    OpCommand(
        "RECON",
        "DNS SOA record",
        "dig +short example.com SOA",
        "recon",
    ),
    OpCommand(
        "RECON",
        "DNS CAA record",
        "dig +short example.com CAA",
        "recon",
    ),
    OpCommand(
        "RECON",
        "DMARC policy",
        "dig +short _dmarc.example.com TXT",
        "recon",
    ),
    OpCommand(
        "RECON",
        "Reverse DNS for 8.8.8.8",
        "dig +short -x 8.8.8.8",
        "recon",
    ),
    OpCommand(
        "RECON",
        "IP WHOIS for 8.8.8.8",
        "whois 8.8.8.8",
        "recon",
    ),
    OpCommand(
        "RECON",
        "Follow redirect chain (WSL)",
        'curl -sS -L -o /dev/null -w "%{url_effective} %{http_code}\\n" '
        "https://example.com",
        "recon",
        platform="wsl",
    ),
    OpCommand(
        "RECON",
        "Fetch robots.txt (WSL)",
        "curl -sS https://example.com/robots.txt",
        "recon",
        platform="wsl",
    ),
    OpCommand(
        "RECON",
        "Fetch sitemap.xml (WSL)",
        "curl -sS https://example.com/sitemap.xml",
        "recon",
        platform="wsl",
    ),
    OpCommand(
        "RECON",
        "HTTP OPTIONS response (WSL)",
        "curl -sS -X OPTIONS -i https://example.com",
        "recon",
        platform="wsl",
    ),
    OpCommand(
        "RECON",
        "TLS connection summary (WSL)",
        "openssl s_client -connect example.com:443 "
        "-servername example.com -brief </dev/null",
        "recon",
        platform="wsl",
    ),
    OpCommand(
        "RECON",
        "TLS 1.2 handshake (WSL)",
        "openssl s_client -connect example.com:443 "
        "-servername example.com -tls1_2 -brief </dev/null",
        "recon",
        platform="wsl",
    ),
    OpCommand(
        "RECON",
        "Follow redirect chain (Windows)",
        'curl.exe -sS -L -o NUL -w "%{url_effective} %{http_code}" '
        "https://example.com",
        "recon",
        platform="host",
    ),
    OpCommand(
        "RECON",
        "Fetch robots.txt (Windows)",
        "curl.exe -sS https://example.com/robots.txt",
        "recon",
        platform="host",
    ),
    OpCommand(
        "RECON",
        "Fetch sitemap.xml (Windows)",
        "curl.exe -sS https://example.com/sitemap.xml",
        "recon",
        platform="host",
    ),
    OpCommand(
        "RECON",
        "HTTP OPTIONS response (Windows)",
        "curl.exe -sS -X OPTIONS -i https://example.com",
        "recon",
        platform="host",
    ),
    OpCommand(
        "RECON",
        "DNS MX query (Windows)",
        "Resolve-DnsName example.com -Type MX | Format-Table -AutoSize",
        "shell",
        platform="host",
    ),
    OpCommand(
        "RECON",
        "DNS TXT query (Windows)",
        "Resolve-DnsName example.com -Type TXT | Format-Table -AutoSize",
        "shell",
        platform="host",
    ),
    OpCommand(
        "RECON",
        "NSLOOKUP MX (Windows)",
        "nslookup -type=MX example.com",
        "shell",
        platform="host",
    ),
    OpCommand(
        "RECON",
        "NSLOOKUP TXT (Windows)",
        "nslookup -type=TXT example.com",
        "shell",
        platform="host",
    ),
    OpCommand(
        "RECON",
        "DNS client cache (Windows)",
        "Get-DnsClientCache",
        "shell",
        platform="host",
    ),
    OpCommand(
        "RECON",
        "DNS server addresses (Windows)",
        "Get-DnsClientServerAddress",
        "shell",
        platform="host",
    ),
    OpCommand(
        "RECON",
        "ICMP connectivity (Windows)",
        "Test-Connection example.com -Count 4",
        "recon",
        platform="host",
    ),
    # -- LAB (authorized web assessment) ----------------------------------- #
    OpCommand(
        "LAB",
        "Web fingerprint (whatweb)",
        "whatweb -a 3 https://{target}",
        "recon",
        platform="wsl",
        target_default="127.0.0.1",
        active=True,
    ),
    OpCommand(
        "LAB",
        "Web server scan (nikto)",
        "nikto -h https://{target} -nointeractive",
        "recon",
        platform="wsl",
        target_default="127.0.0.1",
        active=True,
    ),
    OpCommand(
        "LAB",
        "Directory discovery (gobuster)",
        "gobuster dir -u https://{target} "
        "-w /usr/share/wordlists/dirb/common.txt -q",
        "recon",
        platform="wsl",
        target_default="127.0.0.1",
        active=True,
    ),
    OpCommand(
        "LAB",
        "Fuzz paths (ffuf)",
        "ffuf -u https://{target}/FUZZ "
        "-w /usr/share/wordlists/dirb/common.txt "
        "-mc 200,204,301,302,401,403",
        "recon",
        platform="wsl",
        target_default="127.0.0.1",
        active=True,
    ),
    OpCommand(
        "LAB",
        "WordPress scan (wpscan)",
        "wpscan --url https://{target} --enumerate vp --no-banner",
        "recon",
        platform="wsl",
        target_default="127.0.0.1",
        active=True,
    ),
    OpCommand(
        "LAB",
        "Template scan (nuclei)",
        "nuclei -u https://{target} "
        "-severity low,medium,high,critical",
        "recon",
        platform="wsl",
        target_default="127.0.0.1",
        active=True,
    ),
    OpCommand(
        "LAB",
        "Web fingerprint HTTP (whatweb)",
        "whatweb -a 3 http://{target}",
        "recon",
        platform="wsl",
        target_default="127.0.0.1",
        active=True,
    ),
    # -- NET extended ------------------------------------------------------- #
    OpCommand(
        "NET",
        "Socket summary (WSL)",
        "ss -s",
        "recon",
        platform="wsl",
    ),
    OpCommand(
        "NET",
        "TIME-WAIT sockets (WSL)",
        "ss -tan state time-wait",
        "recon",
        platform="wsl",
    ),
    OpCommand(
        "NET",
        "ARP / neighbor table (WSL)",
        "ip neigh",
        "shell",
        platform="wsl",
    ),
    OpCommand(
        "NET",
        "Interface statistics (WSL)",
        "ip -s link",
        "shell",
        platform="wsl",
    ),
    OpCommand(
        "NET",
        "Hosts file (WSL)",
        "cat /etc/hosts",
        "shell",
        platform="wsl",
    ),
    OpCommand(
        "NET",
        "Resolver lookup (WSL)",
        "getent hosts example.com",
        "shell",
        platform="wsl",
    ),
    OpCommand(
        "NET",
        "All sockets (WSL)",
        "netstat -an",
        "recon",
        platform="wsl",
    ),
    OpCommand(
        "NET",
        "Interface counters (WSL)",
        "nstat -az",
        "shell",
        platform="wsl",
    ),
    OpCommand(
        "NET",
        "IP configuration (Windows)",
        "Get-NetIPConfiguration",
        "shell",
        platform="host",
    ),
    OpCommand(
        "NET",
        "IPv4 routes (Windows)",
        "Get-NetRoute -AddressFamily IPv4 | "
        "Sort-Object RouteMetric | Format-Table -AutoSize",
        "shell",
        platform="host",
    ),
    OpCommand(
        "NET",
        "Neighbor table (Windows)",
        "Get-NetNeighbor | Format-Table ifIndex,IPAddress,LinkLayerAddress,State",
        "shell",
        platform="host",
    ),
    OpCommand(
        "NET",
        "Adapter statistics (Windows)",
        "Get-NetAdapterStatistics | Format-Table Name,ReceivedBytes,SentBytes",
        "shell",
        platform="host",
    ),
    OpCommand(
        "NET",
        "UDP endpoints (Windows)",
        "Get-NetUDPEndpoint | "
        "Format-Table LocalAddress,LocalPort,OwningProcess",
        "shell",
        platform="host",
    ),
    OpCommand(
        "NET",
        "Firewall profiles (Windows)",
        "netsh advfirewall show allprofiles",
        "shell",
        platform="host",
    ),
    OpCommand(
        "NET",
        "IP stack configuration (Windows)",
        "netsh int ip show config",
        "shell",
        platform="host",
    ),
    OpCommand(
        "NET",
        "Interface error counters (Windows)",
        "netstat -e",
        "shell",
        platform="host",
    ),
    OpCommand(
        "NET",
        "Established TCP sessions (Windows)",
        "Get-NetTCPConnection -State Established | "
        "Select-Object -First 30 LocalAddress,LocalPort,"
        "RemoteAddress,RemotePort,OwningProcess | Format-Table",
        "shell",
        platform="host",
    ),
    # -- SYS extended ------------------------------------------------------- #
    OpCommand(
        "SYS",
        "CPU topology (WSL)",
        "lscpu",
        "shell",
        platform="wsl",
    ),
    OpCommand(
        "SYS",
        "Block devices (WSL)",
        "lsblk",
        "shell",
        platform="wsl",
    ),
    OpCommand(
        "SYS",
        "Uptime (WSL)",
        "uptime",
        "shell",
        platform="wsl",
    ),
    OpCommand(
        "SYS",
        "OS release (WSL)",
        "cat /etc/os-release",
        "shell",
        platform="wsl",
    ),
    OpCommand(
        "SYS",
        "Identity (WSL)",
        "id",
        "shell",
        platform="wsl",
    ),
    OpCommand(
        "SYS",
        "Active users (WSL)",
        "w",
        "shell",
        platform="wsl",
    ),
    OpCommand(
        "SYS",
        "Inode usage (WSL)",
        "df -i",
        "shell",
        platform="wsl",
    ),
    OpCommand(
        "SYS",
        "Mounts (WSL)",
        "mount | head -20",
        "shell",
        platform="wsl",
    ),
    OpCommand(
        "SYS",
        "Kernel ring buffer (WSL)",
        "dmesg | tail -30",
        "shell",
        platform="wsl",
    ),
    OpCommand(
        "SYS",
        "Error journal (WSL)",
        "journalctl -p err -n 20 --no-pager",
        "shell",
        platform="wsl",
    ),
    OpCommand(
        "SYS",
        "Environment snapshot (WSL)",
        "printenv | sort | head -40",
        "shell",
        platform="wsl",
    ),
    OpCommand(
        "SYS",
        "Local accounts (WSL)",
        "getent passwd",
        "shell",
        platform="wsl",
    ),
    OpCommand(
        "SYS",
        "Local groups (WSL)",
        "getent group",
        "shell",
        platform="wsl",
    ),
    OpCommand(
        "SYS",
        "Running services (Windows)",
        "Get-Service | Where-Object Status -eq Running | "
        "Select-Object -First 30 Name,DisplayName",
        "shell",
        platform="host",
    ),
    OpCommand(
        "SYS",
        "Installed hotfixes (Windows)",
        "Get-HotFix | Sort-Object InstalledOn -Descending | "
        "Select-Object -First 10",
        "shell",
        platform="host",
    ),
    OpCommand(
        "SYS",
        "Volumes (Windows)",
        "Get-Volume | Format-Table DriveLetter,FileSystemLabel,"
        "SizeRemaining,Size",
        "shell",
        platform="host",
    ),
    OpCommand(
        "SYS",
        "Physical disks (Windows)",
        "Get-PhysicalDisk | Format-Table FriendlyName,MediaType,"
        "Size,HealthStatus",
        "shell",
        platform="host",
    ),
    OpCommand(
        "SYS",
        "CPU details (Windows)",
        "Get-CimInstance Win32_Processor | Select-Object Name,"
        "NumberOfCores,NumberOfLogicalProcessors",
        "shell",
        platform="host",
    ),
    OpCommand(
        "SYS",
        "RAM modules (Windows)",
        "Get-CimInstance Win32_PhysicalMemory | Select-Object "
        "BankLabel,Capacity,Speed",
        "shell",
        platform="host",
    ),
    OpCommand(
        "SYS",
        "Startup commands (Windows)",
        "Get-CimInstance Win32_StartupCommand | "
        "Select-Object Name,Command,Location",
        "shell",
        platform="host",
    ),
    OpCommand(
        "SYS",
        "Scheduled tasks (Windows)",
        "Get-ScheduledTask | Where-Object State -eq Ready | "
        "Select-Object -First 20 TaskName,TaskPath",
        "shell",
        platform="host",
    ),
    OpCommand(
        "SYS",
        "Administrators group (Windows)",
        "Get-LocalGroupMember -Group Administrators",
        "shell",
        platform="host",
    ),
    OpCommand(
        "SYS",
        "Defender status (Windows)",
        "Get-MpComputerStatus | Select-Object AMServiceEnabled,"
        "RealTimeProtectionEnabled,AntivirusSignatureVersion",
        "shell",
        platform="host",
    ),
    OpCommand(
        "SYS",
        "Defender detections (Windows)",
        "Get-MpThreatDetection | Select-Object -First 10",
        "shell",
        platform="host",
    ),
    OpCommand(
        "SYS",
        "BitLocker volumes (Windows, admin)",
        "Get-BitLockerVolume | Select-Object MountPoint,"
        "VolumeStatus,ProtectionStatus",
        "shell",
        platform="host",
    ),
    OpCommand(
        "SYS",
        "SMB shares (Windows)",
        "Get-SmbShare | Select-Object Name,Path,Description",
        "shell",
        platform="host",
    ),
    OpCommand(
        "SYS",
        "SMB sessions (Windows, admin)",
        "Get-SmbSession | Select-Object ClientComputerName,NumOpens",
        "shell",
        platform="host",
    ),
    OpCommand(
        "SYS",
        "Security logons (Windows, admin)",
        "Get-WinEvent -FilterHashtable @{LogName='Security'; Id=4624} "
        "-MaxEvents 10 | Format-Table TimeCreated,Id",
        "shell",
        platform="host",
    ),
    OpCommand(
        "SYS",
        "Application log (Windows)",
        "Get-EventLog -LogName Application -Newest 10 | "
        "Format-Table TimeGenerated,EntryType,Source",
        "shell",
        platform="host",
    ),
    OpCommand(
        "SYS",
        "Logged-on sessions (Windows)",
        "quser",
        "shell",
        platform="host",
    ),
    OpCommand(
        "SYS",
        "Local administrators (net)",
        "net localgroup administrators",
        "shell",
        platform="host",
    ),
    OpCommand(
        "SYS",
        "System summary (Windows)",
        "systeminfo",
        "shell",
        platform="host",
    ),
    OpCommand(
        "SYS",
        "Installed drivers (Windows)",
        "driverquery",
        "shell",
        platform="host",
    ),
    OpCommand(
        "SYS",
        "Computer information (Windows)",
        "Get-ComputerInfo | Select-Object WindowsProductName,"
        "WindowsVersion,CsName,CsProcessors",
        "shell",
        platform="host",
    ),
    OpCommand(
        "WIFI",
        "Wireless driver details",
        "netsh wlan show drivers",
        "shell",
        platform="host",
    ),
    OpCommand(
        "WIFI",
        "Wireless settings",
        "netsh wlan show settings",
        "shell",
        platform="host",
    ),
)


# --------------------------------------------------------------------------- #
# Configuration
# --------------------------------------------------------------------------- #


@dataclass
class Config:
    theme: str = "matrix"
    env: str = "host"
    mode: str = "f1"
    wan: bool = True
    selector: bool = True

    @classmethod
    def load(cls) -> "Config":
        cfg = cls()
        try:
            data = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        except Exception:
            return cfg
        if not isinstance(data, dict):
            return cfg
        if data.get("theme") in THEMES:
            cfg.theme = str(data["theme"])
        if isinstance(data.get("env"), str):
            cfg.env = data["env"]
        if data.get("mode") in ("f1", "f2", "f3"):
            cfg.mode = str(data["mode"])
        if isinstance(data.get("wan"), bool):
            cfg.wan = data["wan"]
        if isinstance(data.get("selector"), bool):
            cfg.selector = data["selector"]
        return cfg

    def save(self) -> None:
        if os.environ.get("CYBERDECK_NO_CONFIG") == "1":
            return
        try:
            DATA_DIR.mkdir(parents=True, exist_ok=True)
            tmp = CONFIG_PATH.with_suffix(".tmp")
            tmp.write_text(json.dumps(asdict(self), indent=2), encoding="utf-8")
            tmp.replace(CONFIG_PATH)
        except Exception:
            pass


# --------------------------------------------------------------------------- #
# Formatting helpers
# --------------------------------------------------------------------------- #


def human_bytes(value: float) -> str:
    value = max(0.0, float(value))
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024 or unit == "TB":
            if unit == "B":
                return f"{int(value)} B"
            return f"{value:.1f} {unit}"
        value /= 1024.0
    return f"{value:.1f} TB"


def human_rate(value: float) -> str:
    return f"{human_bytes(value).replace(' ', '')}/s"


def bar(pct: float, width: int = 10, fill: str = "█", empty: str = "░") -> str:
    try:
        pct = max(0.0, min(100.0, float(pct)))
    except Exception:
        pct = 0.0
    filled = int(round(width * pct / 100.0))
    filled = max(0, min(width, filled))
    return fill * filled + empty * (width - filled)


def fmt_uptime(seconds: float) -> str:
    seconds = max(0, int(seconds))
    days, rem = divmod(seconds, 86400)
    hours, rem = divmod(rem, 3600)
    minutes, _ = divmod(rem, 60)
    if days:
        return f"{days}d {hours:02d}:{minutes:02d}"
    return f"{hours:02d}:{minutes:02d}"


def shorten(text: str, width: int) -> str:
    if width <= 1:
        return text[:width]
    if len(text) <= width:
        return text
    return "…" + text[-(width - 1) :]


def clip(text: str, width: int) -> str:
    """Truncate at the end, preserving the recognizable start of a name."""
    if width <= 1:
        return text[:width]
    if len(text) <= width:
        return text
    return text[: width - 1] + "…"


def ps_quote(value: str) -> str:
    return "'" + str(value).replace("'", "''") + "'"


def sh_quote(value: str) -> str:
    return "'" + str(value).replace("'", "'\"'\"'") + "'"


def resolve_powershell() -> str:
    found = shutil.which("powershell") or shutil.which("pwsh")
    if found:
        return found
    candidate = (
        Path(os.environ.get("SystemRoot", r"C:\Windows"))
        / "System32"
        / "WindowsPowerShell"
        / "v1.0"
        / "powershell.exe"
    )
    return str(candidate)


POWERSHELL = resolve_powershell()


def run_powershell(script: str, timeout: int = 30) -> tuple[bool, str]:
    """Run a PowerShell snippet and return (ok, stdout-or-error)."""
    if not IS_WINDOWS:
        return False, "Windows host controls are only available on Windows."
    if not Path(POWERSHELL).exists():
        return False, "powershell.exe was not found."
    wrapped = (
        "[Console]::OutputEncoding=[System.Text.UTF8Encoding]::new($false);"
        "$ProgressPreference='SilentlyContinue';" + script
    )
    try:
        result = subprocess.run(
            [
                POWERSHELL,
                "-NoLogo",
                "-NoProfile",
                "-NonInteractive",
                "-ExecutionPolicy",
                "Bypass",
                "-Command",
                wrapped,
            ],
            capture_output=True,
            timeout=timeout,
            creationflags=CREATE_NO_WINDOW,
        )
    except subprocess.TimeoutExpired:
        return False, f"PowerShell timed out after {timeout}s."
    except Exception as exc:
        return False, f"{type(exc).__name__}: {exc}"
    out = (result.stdout or b"").decode("utf-8", "replace").strip()
    err = (result.stderr or b"").decode("utf-8", "replace").strip()
    if result.returncode != 0:
        return False, (err or out or f"PowerShell exited with {result.returncode}")[:600]
    return True, out[:1200]


# --------------------------------------------------------------------------- #
# WSL discovery
# --------------------------------------------------------------------------- #


@dataclass
class Distro:
    name: str
    state: str
    version: int
    default: bool = False

    @property
    def running(self) -> bool:
        return self.state.lower() in ("running", "installing")

    @property
    def tag(self) -> str:
        return f"WSL{self.version}" if self.version else "WSL?"


def wsl_exe() -> Optional[str]:
    found = shutil.which("wsl")
    if found:
        return found
    candidate = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "wsl.exe"
    return str(candidate) if candidate.exists() else None


def _clean_wsl_text(raw: bytes) -> str:
    if raw.startswith(b"\xff\xfe") or raw.startswith(b"\xfe\xff") or b"\x00" in raw[:200]:
        text = raw.decode("utf-16", "replace")
    else:
        text = raw.decode("utf-8", "replace")
    return text.replace("\x00", "").replace("\r", "")


def _wsl_run(args: list[str], timeout: float = 8.0) -> Optional[subprocess.CompletedProcess]:
    exe = wsl_exe()
    if not exe:
        return None
    env = dict(os.environ)
    env["WSL_UTF8"] = "1"
    try:
        return subprocess.run(
            [exe, *args],
            capture_output=True,
            timeout=timeout,
            env=env,
            creationflags=CREATE_NO_WINDOW,
        )
    except Exception:
        return None


def scan_wsl() -> list[Distro]:
    """Return installed WSL distributions. Never raises."""
    result = _wsl_run(["-l", "-v"], timeout=6.0)
    text = _clean_wsl_text(result.stdout or b"") if result else ""
    distros: list[Distro] = []
    for line in text.splitlines():
        raw = line.rstrip()
        if not raw.strip():
            continue
        if raw.lstrip().lower().startswith("name"):
            continue
        default = raw.lstrip().startswith("*")
        raw = raw.lstrip("* ").strip()
        parts = raw.rsplit(None, 2)
        if len(parts) != 3 or not parts[2].isdigit():
            continue
        name, state, version = parts[0].strip(), parts[1].strip(), int(parts[2])
        if not name:
            continue
        distros.append(Distro(name=name, state=state, version=version, default=default))
    if not distros and result is not None:
        result = _wsl_run(["-l", "-q"], timeout=6.0)
        if result is not None:
            for line in _clean_wsl_text(result.stdout or b"").splitlines():
                name = line.strip().lstrip("* ")
                if name:
                    distros.append(Distro(name=name, state="Unknown", version=0))
    return distros


def resolve_distro(alias: str, distros: Iterable[Distro]) -> Optional[Distro]:
    distro_list = list(distros)
    wanted = alias.strip().lower()
    for distro in distro_list:
        if distro.name.lower() == wanted:
            return distro
    keyword = {"kali": "kali", "ubuntu": "ubuntu", "debian": "debian"}.get(wanted, wanted)
    for distro in distro_list:
        if keyword and keyword in distro.name.lower():
            return distro
    return None


# --------------------------------------------------------------------------- #
# Telemetry
# --------------------------------------------------------------------------- #


class Monitor:
    """Collects psutil data, keeping previous counters for rate calculations."""

    def __init__(self) -> None:
        self._last_net: Optional[tuple[int, int]] = None
        self._last_disk: Optional[tuple[int, int]] = None
        self._last_time = time.monotonic()
        self._sockets: tuple[int, int, float] = (0, 0, 0.0)
        self._ip: tuple[str, float] = ("", 0.0)
        self._freq: tuple[float, float] = (0.0, 0.0)
        self._battery: tuple[Any, float] = (None, 0.0)
        self.hostname = socket.gethostname()
        try:
            psutil.cpu_percent(None)
            psutil.cpu_percent(None, percpu=True)
        except Exception:
            pass

    def lan_ip(self) -> str:
        now = time.monotonic()
        if self._ip[0] and now - self._ip[1] < 30:
            return self._ip[0]
        ip = ""
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
                sock.settimeout(0.4)
                sock.connect(("1.1.1.1", 80))
                ip = sock.getsockname()[0]
        except Exception:
            ip = ""
        if not ip:
            try:
                for addrs in psutil.net_if_addrs().values():
                    for addr in addrs:
                        if addr.family == socket.AF_INET and not addr.address.startswith("127."):
                            ip = addr.address
                            break
                    if ip:
                        break
            except Exception:
                ip = ""
        self._ip = (ip, now)
        return ip

    def _cpu_freq(self) -> float:
        now = time.monotonic()
        if now - self._freq[1] > 5:
            value = 0.0
            try:
                freq = psutil.cpu_freq()
                if freq:
                    value = float(freq.current)
            except Exception:
                value = 0.0
            self._freq = (value, now)
        return self._freq[0]

    def _battery_info(self) -> Optional[dict[str, Any]]:
        now = time.monotonic()
        if now - self._battery[1] > 5:
            try:
                self._battery = (psutil.sensors_battery(), now)
            except Exception:
                self._battery = (None, now)
        battery = self._battery[0]
        if battery is None:
            return None
        left = battery.secsleft
        if left is None or left < 0:
            left = -1
        return {
            "pct": float(battery.percent),
            "plugged": bool(battery.power_plugged),
            "left": left,
        }

    def _socket_counts(self) -> tuple[int, int]:
        now = time.monotonic()
        if now - self._sockets[2] > 4:
            established = 0
            listening = 0
            try:
                for conn in psutil.net_connections(kind="inet"):
                    if conn.status == psutil.CONN_ESTABLISHED:
                        established += 1
                    elif conn.status == psutil.CONN_LISTEN:
                        listening += 1
            except Exception:
                pass
            self._sockets = (established, listening, now)
        return self._sockets[0], self._sockets[1]

    def snapshot(self) -> dict[str, Any]:
        now = time.monotonic()
        delta = max(now - self._last_time, 0.05)
        try:
            cpu = float(psutil.cpu_percent(None))
        except Exception:
            cpu = 0.0
        try:
            cores = [float(c) for c in (psutil.cpu_percent(None, percpu=True) or [])]
        except Exception:
            cores = []
        try:
            vm = psutil.virtual_memory()
            ram = (vm.used, vm.total, float(vm.percent))
        except Exception:
            ram = (0, 0, 0.0)
        try:
            swap = psutil.swap_memory()
            swap_info = (swap.used, swap.total, float(swap.percent))
        except Exception:
            swap_info = (0, 0, 0.0)

        down = up = 0.0
        try:
            net = psutil.net_io_counters()
            if self._last_net is not None:
                down = max(0, net.bytes_recv - self._last_net[0]) / delta
                up = max(0, net.bytes_sent - self._last_net[1]) / delta
            self._last_net = (net.bytes_recv, net.bytes_sent)
        except Exception:
            pass

        read = write = 0.0
        try:
            disk = psutil.disk_io_counters()
            if disk is not None:
                if self._last_disk is not None:
                    read = max(0, disk.read_bytes - self._last_disk[0]) / delta
                    write = max(0, disk.write_bytes - self._last_disk[1]) / delta
                self._last_disk = (disk.read_bytes, disk.write_bytes)
        except Exception:
            pass

        try:
            nprocs = len(psutil.pids())
        except Exception:
            nprocs = 0
        try:
            uptime = time.time() - psutil.boot_time()
        except Exception:
            uptime = 0.0

        established, listening = self._socket_counts()
        self._last_time = now
        return {
            "cpu": cpu,
            "cores": cores,
            "ncores": len(cores) or (psutil.cpu_count() or 0),
            "freq": self._cpu_freq(),
            "ram": ram,
            "swap": swap_info,
            "diskr": read,
            "diskw": write,
            "netd": down,
            "netu": up,
            "battery": self._battery_info(),
            "sockets": (established, listening),
            "nprocs": nprocs,
            "uptime": uptime,
            "lan": self.lan_ip(),
            "host": self.hostname,
        }


# --------------------------------------------------------------------------- #
# Processes, commands, host controls
# --------------------------------------------------------------------------- #


_PROC_HANDLES: dict[int, psutil.Process] = {}
_PROC_LOCK = threading.Lock()
_CPU_COUNT = psutil.cpu_count(logical=True) or 1


def collect_processes(limit: int = 250) -> list[dict[str, Any]]:
    """Sample processes while keeping psutil handles alive so CPU% is real.

    psutil caches the previous cpu times on the Process instance. Creating a
    fresh Process each tick would always report 0.0, so handles are retained
    until the pid disappears.
    """
    rows: list[dict[str, Any]] = []
    try:
        live_pids = set(psutil.pids())
    except Exception:
        live_pids = set()
    with _PROC_LOCK:
        for pid in list(_PROC_HANDLES):
            if pid not in live_pids:
                _PROC_HANDLES.pop(pid, None)
        for pid in live_pids:
            proc = _PROC_HANDLES.get(pid)
            if proc is None:
                try:
                    proc = psutil.Process(pid)
                    proc.cpu_percent(None)
                    _PROC_HANDLES[pid] = proc
                except Exception:
                    continue
            try:
                with proc.oneshot():
                    name = str(proc.name() or "?")
                    cpu = float(proc.cpu_percent(None)) / _CPU_COUNT
                    mem = int(proc.memory_info().rss)
                    user = str(proc.username() or "").split("\\")[-1][:20]
                    status = str(proc.status() or "")
            except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
                continue
            except Exception:
                continue
            rows.append(
                {
                    "pid": int(pid),
                    "name": name,
                    "cpu": cpu,
                    "mem": mem,
                    "user": user,
                    "status": status,
                }
            )
    rows.sort(key=lambda row: (row["cpu"], row["mem"]), reverse=True)
    return rows[:limit]


def kill_pid(pid: int) -> tuple[bool, str]:
    if pid <= 4:
        return False, f"PID {pid} is a protected system process."
    if pid == os.getpid():
        return False, "Refusing to kill CyberDeck itself."
    try:
        if IS_WINDOWS:
            result = subprocess.run(
                ["taskkill", "/PID", str(pid), "/T", "/F"],
                capture_output=True,
                timeout=10,
                creationflags=CREATE_NO_WINDOW,
            )
            if result.returncode == 0:
                return True, f"terminated PID {pid}"
            detail = (result.stderr or result.stdout or b"").decode(
                "utf-8", "replace"
            ).strip()
            return False, detail[:300] or f"taskkill exited with {result.returncode}"
        proc = psutil.Process(pid)
        proc.terminate()
        proc.wait(timeout=3)
        return True, f"terminated PID {pid}"
    except psutil.NoSuchProcess:
        return False, f"PID {pid} is already gone."
    except psutil.AccessDenied:
        return False, f"access denied for PID {pid} (try an elevated terminal)."
    except Exception as exc:
        return False, f"{type(exc).__name__}: {exc}"


def build_command(cmd: str, env_name: str, cwd: Optional[str]) -> tuple[list[str], str]:
    """Build argv for the selected environment. No shell=True anywhere."""
    if env_name != "host":
        exe = wsl_exe() or "wsl.exe"
        prefix = ""
        if cwd and cwd not in ("~", ""):
            prefix = f"cd {sh_quote(cwd)} 2>/dev/null || cd ~; "
        return [exe, "-d", env_name, "--", "bash", "-lc", prefix + cmd], f"wsl:{env_name}"
    if IS_WINDOWS:
        prelude = (
            "$ProgressPreference='SilentlyContinue';"
            "[Console]::OutputEncoding=[System.Text.UTF8Encoding]::new($false);"
        )
        if cwd:
            prelude += f"Set-Location -LiteralPath {ps_quote(cwd)};"
        return [
            POWERSHELL,
            "-NoLogo",
            "-NoProfile",
            "-NonInteractive",
            "-ExecutionPolicy",
            "Bypass",
            "-Command",
            prelude + cmd,
        ], "host"
    prefix = f"cd {sh_quote(cwd)} && " if cwd else ""
    return ["/bin/sh", "-lc", prefix + cmd], "host"


def fetch_public_ip() -> str:
    endpoints = (
        "https://api.ipify.org",
        "https://ifconfig.me/ip",
        "https://icanhazip.com",
    )
    for url in endpoints:
        try:
            request = urllib.request.Request(
                url, headers={"User-Agent": f"{APP_NAME}/{APP_VERSION}"}
            )
            with urllib.request.urlopen(request, timeout=4) as response:
                value = response.read(64).decode("ascii", "ignore").strip()
            if value and len(value) <= 45 and " " not in value:
                return value
        except Exception:
            continue
    return "unavailable"


def _http_json(url: str, timeout: float = 6.0) -> Any:
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": f"{APP_NAME}/{APP_VERSION}",
            "Accept": "application/json",
        },
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        raw = response.read(262144)
    return json.loads(raw.decode("utf-8", "replace"))


def _world_bank_series(indicator: str) -> tuple[Optional[int], Optional[float]]:
    url = (
        "https://api.worldbank.org/v2/country/WLD/indicator/"
        f"{indicator}?format=json&per_page=20&date=2015:2025"
    )
    data = _http_json(url, timeout=7)
    if not isinstance(data, list) or len(data) < 2 or not isinstance(data[1], list):
        return None, None
    for row in data[1]:
        if not isinstance(row, dict) or row.get("value") is None:
            continue
        try:
            return int(row.get("date")), float(row["value"])
        except (TypeError, ValueError):
            continue
    return None, None


def fetch_world_context() -> dict[str, Any]:
    """Public IP/ASN context plus a World Bank internet-user estimate.

    This is passive: no host is scanned. Global device counts cannot be
    obtained by scanning the internet, so the UI labels these figures as
    estimates of internet users.
    """
    info: dict[str, Any] = {
        "ip": "unavailable",
        "asn": "",
        "org": "",
        "city": "",
        "country": "",
        "users": None,
        "pct": None,
        "population": None,
        "year": None,
    }
    try:
        data = _http_json("https://ipinfo.io/json", timeout=6)
        if isinstance(data, dict) and data.get("ip"):
            org = str(data.get("org") or "")
            asn = org.split()[0] if org.upper().startswith("AS") else ""
            display_org = re.sub(r"^AS\d+\s+", "", org).strip() or org
            info.update(
                ip=str(data["ip"]),
                org=display_org,
                asn=asn,
                city=str(data.get("city") or ""),
                country=str(data.get("country") or ""),
            )
    except Exception:
        pass

    if info["ip"] == "unavailable":
        try:
            data = _http_json("https://ifconfig.co/json", timeout=6)
            if isinstance(data, dict) and data.get("ip"):
                info.update(
                    ip=str(data["ip"]),
                    asn=str(data.get("asn") or ""),
                    org=str(data.get("asn_org") or ""),
                    city=str(data.get("city") or ""),
                    country=str(data.get("country") or ""),
                )
        except Exception:
            pass

    if info["ip"] == "unavailable":
        try:
            data = _http_json("https://ipapi.co/json/", timeout=6)
            if isinstance(data, dict) and data.get("ip"):
                org = re.sub(
                    r"^AS\d+\s+", "", str(data.get("org") or "")
                ).strip()
                info.update(
                    ip=str(data["ip"]),
                    asn=str(data.get("asn") or ""),
                    org=org,
                    city=str(data.get("city") or ""),
                    country=str(data.get("country_name") or ""),
                )
        except Exception:
            pass

    try:
        pop_year, population = _world_bank_series("SP.POP.TOTL")
        pct_year, pct = _world_bank_series("IT.NET.USER.ZS")
        if population and pct is not None:
            info["population"] = population
            info["pct"] = pct
            info["users"] = population * pct / 100.0
            info["year"] = pct_year or pop_year
    except Exception:
        pass
    return info


def parse_nmap_ping(output: str) -> list[dict[str, str]]:
    """Parse `nmap -sn` text output into devices (IP, host, MAC, vendor)."""
    devices: list[dict[str, str]] = []
    seen: set[str] = set()
    current: Optional[dict[str, str]] = None
    for raw_line in output.splitlines():
        line = raw_line.strip()
        if line.startswith("Nmap scan report for "):
            rest = line[len("Nmap scan report for ") :].strip()
            host = ""
            ip = rest
            match = re.match(r"^(.*?) \(([^)]+)\)$", rest)
            if match:
                host = match.group(1).strip()
                ip = match.group(2).strip()
            if ip and ip not in seen:
                current = {"ip": ip, "host": host, "mac": "", "vendor": ""}
                devices.append(current)
                seen.add(ip)
            else:
                current = None
            continue
        if current is not None and line.startswith("MAC Address:"):
            match = re.match(
                r"MAC Address:\s*([0-9A-Fa-f:]{17})\s*(?:\((.*)\))?",
                line,
            )
            if match:
                current["mac"] = match.group(1)
                current["vendor"] = (match.group(2) or "").strip()
    return devices


VOLUME_VK = {"up": 0xAF, "down": 0xAE, "mute": 0xAD}


def volume_key(action: str) -> tuple[bool, str]:
    vk = VOLUME_VK.get(action)
    if vk is None:
        return False, "unknown volume action"
    script = (
        "Add-Type -Namespace CyberDeck -Name Native -MemberDefinition "
        "'[DllImport(\"user32.dll\")] public static extern void keybd_event("
        "byte bVk, byte bScan, uint dwFlags, System.UIntPtr dwExtraInfo);';"
        f"[CyberDeck.Native]::keybd_event([byte]{vk},0,0,[System.UIntPtr]::Zero);"
        f"[CyberDeck.Native]::keybd_event([byte]{vk},0,2,[System.UIntPtr]::Zero);"
        f"'volume {action} sent'"
    )
    return run_powershell(script, timeout=20)


def set_wifi(enable: bool) -> tuple[bool, str]:
    verb = "Enable" if enable else "Disable"
    label = "enabled" if enable else "disabled"
    script = f"""
$adapter = Get-NetAdapter -Physical -ErrorAction SilentlyContinue |
    Where-Object {{ $_.InterfaceDescription -match 'Wi-?Fi|Wireless|WLAN|802\\.11' }} |
    Select-Object -First 1
if (-not $adapter) {{ throw 'No wireless adapter detected.' }}
{verb}-NetAdapter -Name $adapter.Name -Confirm:$false -ErrorAction Stop
"Wi-Fi {label}: $($adapter.Name)"
"""
    return run_powershell(script)


def wifi_status() -> tuple[bool, str]:
    script = r"""
$adapters = @(Get-NetAdapter -Physical -ErrorAction SilentlyContinue |
    Where-Object { $_.InterfaceDescription -match 'Wi-?Fi|Wireless|WLAN|802\.11' })
if (-not $adapters) { throw 'No wireless adapter detected.' }
$adapters | ForEach-Object {
    "{0} | {1} | {2}" -f $_.Name, $_.Status, $_.LinkSpeed
}
"""
    return run_powershell(script)


def toggle_wifi() -> tuple[bool, str]:
    script = r"""
$adapter = Get-NetAdapter -Physical -ErrorAction SilentlyContinue |
    Where-Object { $_.InterfaceDescription -match 'Wi-?Fi|Wireless|WLAN|802\.11' } |
    Select-Object -First 1
if (-not $adapter) { throw 'No wireless adapter detected.' }
if ($adapter.Status -eq 'Up') {
    Disable-NetAdapter -Name $adapter.Name -Confirm:$false -ErrorAction Stop
    "Wi-Fi disabled: $($adapter.Name)"
} else {
    Enable-NetAdapter -Name $adapter.Name -Confirm:$false -ErrorAction Stop
    "Wi-Fi enabled: $($adapter.Name)"
}
"""
    return run_powershell(script)


def toggle_bluetooth() -> tuple[bool, str]:
    script = r"""
$devices = @(Get-PnpDevice -Class Bluetooth -ErrorAction SilentlyContinue)
if (-not $devices) { throw 'No Bluetooth radio detected.' }
$active = @($devices | Where-Object { $_.Status -eq 'OK' })
if ($active.Count -gt 0) {
    $active | Disable-PnpDevice -Confirm:$false -ErrorAction Stop
    "Bluetooth disabled ($($active.Count) device(s))."
} else {
    $devices | Enable-PnpDevice -Confirm:$false -ErrorAction Stop
    "Bluetooth enabled ($($devices.Count) device(s))."
}
"""
    return run_powershell(script)


def set_power_plan(plan: str) -> tuple[bool, str]:
    guid = {
        "high": "8c5e7fda-e8bf-4a96-9a85-a6e23a8c635c",
        "saver": "a1841308-3541-4fab-bc81-f71556f20b4a",
        "balanced": "381b4222-f694-41f0-9685-ff5bb260df2e",
    }.get(plan)
    if guid is None:
        return False, "unknown power plan"
    try:
        result = subprocess.run(
            ["powercfg", "/setactive", guid],
            capture_output=True,
            timeout=10,
            creationflags=CREATE_NO_WINDOW,
        )
    except Exception as exc:
        return False, f"{type(exc).__name__}: {exc}"
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or b"").decode("utf-8", "replace")
        return False, detail.strip()[:300] or f"powercfg exited with {result.returncode}"
    return True, f"power plan set to {plan}"


def set_user_env(name: str, value: str) -> tuple[bool, str]:
    return run_powershell(
        f"[Environment]::SetEnvironmentVariable({ps_quote(name)},"
        f"{ps_quote(value)},'User');"
        f"\"$env:{name} = \" + [Environment]::GetEnvironmentVariable({ps_quote(name)},'User')",
        timeout=15,
    )


def open_in_explorer(path: Path) -> None:
    try:
        if IS_WINDOWS:
            subprocess.Popen(["explorer", str(path)], close_fds=True)
        else:
            subprocess.Popen(["xdg-open", str(path)])
    except Exception:
        pass


def open_terminal_here(path: Path) -> None:
    try:
        if not IS_WINDOWS:
            subprocess.Popen(["x-terminal-emulator"], cwd=str(path))
            return
        if shutil.which("wt"):
            subprocess.Popen(["wt", "-d", str(path)])
        else:
            subprocess.Popen(
                ["cmd.exe", "/c", "start", "", "cmd.exe", "/k", "cd", "/d", str(path)],
                cwd=str(path),
            )
    except Exception:
        pass


def zip_path(path: Path) -> tuple[bool, str]:
    try:
        if not path.exists():
            return False, f"{path} does not exist."
        target = path.with_name(path.name + ".zip")
        if path.is_dir():
            shutil.make_archive(str(target.with_suffix("")), "zip", str(path.parent), path.name)
        else:
            with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
                archive.write(path, arcname=path.name)
        return True, f"created {target.name}"
    except Exception as exc:
        return False, f"{type(exc).__name__}: {exc}"


# --------------------------------------------------------------------------- #
# CSS
# --------------------------------------------------------------------------- #

CSS = """
Screen {
    background: $background;
    color: $foreground;
}

Header {
    background: $panel;
    color: $primary;
    text-style: bold;
}

Footer {
    background: $panel;
    color: $foreground;
}

Footer .footer--key {
    background: $surface;
    color: $primary;
    text-style: bold;
}

#deck {
    height: 1fr;
}

#left {
    width: 35;
    border: round $primary;
    background: $background;
}

#sysinfo {
    height: auto;
    padding: 0 1;
}

.section {
    height: 1;
    padding: 0 1;
    background: $panel;
    color: $primary;
    text-style: bold;
}

#quick {
    height: auto;
    background: transparent;
}

#quick > ListItem {
    padding: 0 1;
    height: 1;
    color: $foreground;
}

#quick > ListItem.-highlight {
    background: $primary;
    color: $background;
}

#center {
    width: 1fr;
    border: round $primary;
    background: $background;
}

#drives {
    height: 3;
    padding: 0 1;
}

Button.drive {
    min-width: 5;
    width: auto;
    margin: 0 1 0 0;
}

#pathin {
    margin: 0 1;
    border: tall $secondary;
}

#pathin:focus {
    border: tall $primary;
}

#treehost {
    height: 1fr;
}

#files {
    height: 1fr;
    background: $surface;
    padding: 0 1;
    overflow-x: hidden;
}

#previewwrap {
    height: 1fr;
    border-top: solid $primary;
}

#previewhead {
    height: 1;
    background: $panel;
    color: $primary;
    padding: 0 1;
}

#previewscroll {
    height: 1fr;
    background: $surface;
}

#previewbody {
    padding: 0 1;
}

#right {
    width: 46;
    border: round $primary;
    background: $background;
}

#netinfo {
    height: 10;
    padding: 0 1;
}

#procsearch {
    margin: 0 1;
    border: tall $secondary;
}

#procsearch:focus {
    border: tall $primary;
}

#proctable {
    height: 1fr;
    background: $surface;
}

#shellrow {
    height: 14;
}

#shellpane {
    width: 1fr;
    border: round $primary;
    background: $background;
}

#shellout {
    height: 1fr;
    background: $surface;
    padding: 0 1;
}

#promptrow {
    height: 3;
    background: $panel;
}

#prompt {
    width: auto;
    padding: 0 1;
    color: $primary;
    text-style: bold;
    content-align: left middle;
}

#shellin {
    width: 1fr;
    border: none;
    background: $panel;
}

#reconpane {
    width: 1fr;
    border: round $primary;
    background: $background;
}

#reconhead {
    height: 1;
    background: $panel;
    color: $primary;
    padding: 0 1;
}

#reconout {
    height: 1fr;
    background: $surface;
    padding: 0 1;
}

#reconin {
    height: 3;
    border: none;
    background: $panel;
}

#shellout, #reconout, #previewscroll, #files, #proctable, #envtable {
    scrollbar-color: $primary;
    scrollbar-background: $panel;
    scrollbar-color-hover: $accent;
    scrollbar-color-active: $accent;
    scrollbar-corner-color: $panel;
}

.mode-f2 #deck, .mode-f3 #deck {
    display: none;
}

.mode-f2 Header, .mode-f2 Footer {
    display: none;
}

.mode-f2 #shellrow, .mode-f3 #shellrow {
    height: 1fr;
}

.mode-f2 #shellpane {
    border: none;
}

.mode-f1 #reconpane, .mode-f2 #reconpane {
    display: none;
}

.mode-f3 #reconpane {
    display: block;
}

.narrow #right {
    display: none;
}

.narrow #left {
    width: 32;
}

.tiny #left {
    display: none;
}

ModalScreen {
    align: center middle;
    background: $background 75%;
}

#modal {
    width: 72;
    max-width: 92%;
    height: auto;
    max-height: 88%;
    border: round $primary;
    background: $panel;
    padding: 1 2;
}

#modal.tall {
    height: 80%;
}

#modal.ops {
    width: 108;
    max-width: 96%;
    height: 86%;
}

#opsfilter {
    margin-top: 1;
    border: tall $primary;
}

#opslist {
    height: 1fr;
    background: $surface;
    margin-top: 1;
}

#opslist > ListItem {
    height: auto;
    padding: 0 1;
}

#opslist > ListItem.-highlight, #scriptslist > ListItem.-highlight {
    background: $surface;
    border-left: thick $primary;
}

#opshint {
    height: auto;
    color: $secondary;
    padding-top: 1;
}

#modal.script {
    width: 100;
    max-width: 96%;
    height: 86%;
}

#scriptnote {
    height: auto;
    color: $secondary;
}

#scriptname {
    margin-top: 1;
    border: tall $primary;
}

#scriptrecon {
    height: auto;
    margin-top: 1;
}

#scriptbody {
    height: 1fr;
    margin-top: 1;
    border: round $primary;
    background: $surface;
}

#scriptbuttons {
    height: 3;
    align: right middle;
    margin-top: 1;
}

#scriptbuttons Button {
    margin-left: 1;
}

#scriptslist {
    height: 1fr;
    background: $surface;
    margin-top: 1;
}

#scriptslist > ListItem {
    height: auto;
    padding: 0 1;
}

#scriptslist > ListItem.-highlight {
    background: $surface;
    border-left: thick $primary;
}

#modal-title {
    height: 1;
    color: $primary;
    text-style: bold;
}

.hint {
    height: auto;
    color: $secondary;
}

#modal-body {
    height: auto;
    max-height: 32;
    padding-top: 1;
}

#modal-input {
    margin-top: 1;
    border: tall $primary;
}

#modal-buttons {
    height: 3;
    align: right middle;
    margin-top: 1;
}

#modal-buttons Button {
    margin-left: 1;
}

#envtable {
    height: 1fr;
    background: $surface;
}

#distrostatus {
    height: auto;
    color: $secondary;
    padding: 1 0;
}

#distrolist {
    height: auto;
    max-height: 16;
    width: 100%;
    background: transparent;
}

#distrolist > ListItem {
    padding: 0 1;
    height: 1;
    width: 100%;
}

#distrolist > ListItem.-highlight {
    background: $primary 25%;
    color: $foreground;
    text-style: bold;
}

#helpbody {
    height: 1fr;
    padding-top: 1;
}
"""

# === WIDGETS ===


class ShellInput(Input):
    """Input with Up/Down command history."""

    BINDINGS = [
        Binding("up", "history_prev", "History", show=False, priority=True),
        Binding("down", "history_next", "History", show=False, priority=True),
    ]

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._history: list[str] = []
        self._hist_index = 0
        self._draft = ""

    def remember(self, line: str) -> None:
        line = line.strip()
        if line and (not self._history or self._history[-1] != line):
            self._history.append(line)
        if len(self._history) > 200:
            del self._history[:-200]
        self._hist_index = 0
        self._draft = ""

    def history(self) -> list[str]:
        return list(self._history)

    def action_history_prev(self) -> None:
        if not self._history:
            return
        if self._hist_index == 0:
            self._draft = self.value
        self._hist_index = min(self._hist_index + 1, len(self._history))
        self.value = self._history[-self._hist_index]
        self.cursor_position = len(self.value)

    def action_history_next(self) -> None:
        if self._hist_index == 0:
            return
        self._hist_index -= 1
        if self._hist_index:
            self.value = self._history[-self._hist_index]
        else:
            self.value = self._draft
        self.cursor_position = len(self.value)


class ConsolePane(Vertical):
    """Shared behaviour for the shell and recon consoles."""

    channel = "shell"
    log_id = "shellout"
    input_id = "shellin"

    def write(self, content: Any) -> None:
        try:
            self.query_one("#" + self.log_id, RichLog).write(content)
        except Exception:
            pass

    def echo(self, line: str) -> None:
        palette = self.app.palette
        text = Text()
        text.append("  › ", style=palette["secondary"])
        text.append(line, style=palette["fg"])
        self.write(text)

    def clear_log(self) -> None:
        try:
            self.query_one("#" + self.log_id, RichLog).clear()
        except Exception:
            pass

    def set_command(self, command: str) -> None:
        try:
            entry = self.query_one("#" + self.input_id, ShellInput)
            entry.value = command
            entry.cursor_position = len(command)
            entry.focus()
        except Exception:
            pass

    def history_lines(self) -> list[str]:
        try:
            return self.query_one("#" + self.input_id, ShellInput).history()
        except Exception:
            return []

    def submit_text(self, raw: str) -> None:
        raw = raw.strip()
        if not raw:
            return
        try:
            entry = self.query_one("#" + self.input_id, ShellInput)
            entry.value = ""
            entry.remember(raw)
        except Exception:
            pass
        self.app.execute_line(raw, self)

    def on_input_submitted(self, event: Input.Submitted) -> None:
        event.stop()
        self.submit_text(event.value)

    def action_clear_log(self) -> None:
        self.clear_log()


class TerminalPane(ConsolePane):
    channel = "shell"
    log_id = "shellout"
    input_id = "shellin"

    def compose(self) -> ComposeResult:
        yield RichLog(
            id=self.log_id,
            min_width=10,
            wrap=True,
            markup=False,
            max_lines=4000,
        )
        with Horizontal(id="promptrow"):
            yield Static("", id="prompt")
            yield ShellInput(
                placeholder="type a command · help for builtins · exit to quit",
                id=self.input_id,
            )

    def on_mount(self) -> None:
        self.refresh_prompt()

    def refresh_prompt(self) -> None:
        try:
            self.query_one("#prompt", Static).update(self.app.prompt_text())
        except Exception:
            pass


class ReconPane(ConsolePane):
    channel = "recon"
    log_id = "reconout"
    input_id = "reconin"

    def compose(self) -> ComposeResult:
        yield Static("RECON", id="reconhead")
        yield RichLog(
            id=self.log_id,
            min_width=10,
            wrap=True,
            markup=False,
            max_lines=4000,
        )
        yield ShellInput(
            placeholder="nmap / dig / whois / curl command · enter to run",
            id=self.input_id,
        )

    def on_mount(self) -> None:
        self.set_header()

    def set_header(self) -> None:
        try:
            self.query_one("#reconhead", Static).update(
                f"RECON · {self.app.env_label()} · F5 ports · F6 dns · F7 sweep"
            )
        except Exception:
            pass


class DeckTree(DirectoryTree):
    """DirectoryTree that hides dot entries unless asked to show them."""

    def __init__(
        self, path: str | Path, *, show_hidden: bool = False, **kwargs: Any
    ) -> None:
        super().__init__(path, **kwargs)
        self.show_hidden = show_hidden

    def filter_paths(self, paths: Iterable[Path]) -> Iterable[Path]:
        items = list(paths)
        if self.show_hidden:
            return items
        return [path for path in items if not path.name.startswith(".")]


class FilePanel(Vertical):
    """Windows/WSL file browser with preview and file operations."""

    BINDINGS = [
        Binding("n", "new_file", "New file", show=False),
        Binding("ctrl+n", "new_folder", "New folder", show=False),
        Binding("r", "rename", "Rename", show=False),
        Binding("delete", "delete_path", "Delete", show=False),
        Binding("z", "zip_path", "Zip", show=False),
        Binding("o", "open_explorer", "Explorer", show=False),
        Binding("t", "open_terminal", "Terminal here", show=False),
        Binding("h", "toggle_hidden", "Hidden files", show=False),
    ]

    def __init__(self, distros: list[Distro]) -> None:
        super().__init__(id="center")
        self.root = HOME
        self.distros = distros
        self.show_hidden = False

    def compose(self) -> ComposeResult:
        with Horizontal(id="drives"):
            for letter in "CDEFGHIJKLMNOPQRSTUVWXYZ":
                if Path(f"{letter}:\\").exists():
                    yield Button(f"{letter}:", id=f"drive-{letter}", classes="drive")
            yield Button("HOME", id="drive-home", classes="drive")
            if self.distros:
                yield Button("WSL", id="drive-wsl", classes="drive")
        yield Input(str(self.root), id="pathin", placeholder="path or \\\\wsl$\\distro")
        with Vertical(id="treehost"):
            yield DeckTree(
                str(self.root), show_hidden=self.show_hidden, id="files"
            )
        with Vertical(id="previewwrap"):
            yield Static("PREVIEW · select a file", id="previewhead")
            with VerticalScroll(id="previewscroll"):
                yield Static("", id="previewbody")

    # -- navigation ------------------------------------------------------- #

    async def navigate(self, target: Path) -> None:
        try:
            if not target.exists():
                self.app.toast(f"not found: {target}", "error")
                return
            if not target.is_dir():
                target = target.parent
        except OSError as exc:
            self.app.toast(f"{type(exc).__name__}: {exc}", "error")
            return
        self.root = target
        try:
            self.query_one("#pathin", Input).value = str(target)
        except Exception:
            pass
        try:
            host = self.query_one("#treehost", Vertical)
            await host.remove_children()
            await host.mount(
                DeckTree(str(target), show_hidden=self.show_hidden, id="files")
            )
        except Exception as exc:
            self.app.toast(f"cannot open {target}: {exc}", "error")

    async def on_button_pressed(self, event: Button.Pressed) -> None:
        button_id = event.button.id or ""
        if not button_id.startswith("drive-"):
            return
        key = button_id[6:]
        if key == "home":
            await self.navigate(HOME)
        elif key == "wsl":
            distro = self.app.current_distro()
            if distro is None and self.distros:
                distro = self.distros[0]
            if distro is None:
                self.app.toast(
                    "No WSL distro. Install one with: wsl --install -d Ubuntu",
                    "warning",
                )
                return
            target = Path("\\\\wsl$\\" + distro.name)
            try:
                exists = target.exists()
            except OSError:
                exists = False
            if not exists:
                self.app.toast(
                    f"Start {distro.name} first: wsl -d {distro.name} -e true",
                    "warning",
                )
                return
            await self.navigate(target)
        else:
            await self.navigate(Path(f"{key}:\\"))

    async def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id != "pathin":
            return
        event.stop()
        raw = event.value.strip().strip('"')
        if not raw:
            return
        expanded = os.path.expandvars(os.path.expanduser(raw))
        await self.navigate(Path(expanded))

    # -- preview ---------------------------------------------------------- #

    def on_directory_tree_file_selected(
        self, event: DirectoryTree.FileSelected
    ) -> None:
        event.stop()
        self.preview(Path(event.path))

    def preview(self, path: Path) -> None:
        palette = self.app.palette
        try:
            head = self.query_one("#previewhead", Static)
            body = self.query_one("#previewbody", Static)
        except Exception:
            return
        try:
            stat = path.stat()
        except OSError as exc:
            head.update(f"PREVIEW · {path.name}")
            body.update(Text(str(exc), style=palette["error"]))
            return

        header = Text()
        header.append(" PREVIEW ", style=f"bold {palette['bg']} on {palette['primary']}")
        header.append(f" {path.name} ", style=f"bold {palette['accent']}")
        header.append(
            f"{human_bytes(stat.st_size)} · "
            f"{datetime.fromtimestamp(stat.st_mtime):%Y-%m-%d %H:%M}",
            style=palette["secondary"],
        )
        head.update(header)

        if stat.st_size > 512 * 1024:
            body.update(
                Text(
                    f"{human_bytes(stat.st_size)} exceeds the 512 KB preview limit.",
                    style=palette["warning"],
                )
            )
            return
        try:
            raw = path.read_bytes()
        except OSError as exc:
            body.update(Text(str(exc), style=palette["error"]))
            return
        if b"\x00" in raw[:4096]:
            body.update(Text("binary file · no preview", style=palette["secondary"]))
            return
        text = raw.decode("utf-8", "replace")
        lines = text.splitlines()
        if len(lines) > 4000:
            text = "\n".join(lines[:4000]) + "\n… truncated"
        try:
            from rich.syntax import Syntax

            lexer = "text"
            try:
                lexer = Syntax.guess_lexer(str(path), text)
            except Exception:
                pass
            body.update(
                Syntax(
                    text,
                    lexer,
                    theme="monokai",
                    line_numbers=True,
                    word_wrap=False,
                    indent_guides=False,
                )
            )
        except Exception:
            body.update(Text(text))
        try:
            self.query_one("#previewscroll", VerticalScroll).scroll_home(animate=False)
        except Exception:
            pass

    # -- file operations -------------------------------------------------- #

    def current_path(self) -> Path:
        try:
            tree = self.query_one("#files", DirectoryTree)
            node = tree.cursor_node
            data = getattr(node, "data", None)
            path = getattr(data, "path", None)
            if path:
                return Path(path)
        except Exception:
            pass
        return self.root

    def target_dir(self) -> Path:
        path = self.current_path()
        try:
            return path if path.is_dir() else path.parent
        except OSError:
            return self.root

    def _ask_name(self, title: str, default: str, callback: Callable[[str], None]) -> None:
        self.app.push_screen(
            PromptModal(title, default),
            lambda value: callback(value) if value else None,
        )

    def action_new_file(self) -> None:
        self._ask_name("New file name", "untitled.txt", self._create_file)

    def action_new_folder(self) -> None:
        self._ask_name("New folder name", "new-folder", self._create_folder)

    def _create_file(self, name: str) -> None:
        try:
            target = self.target_dir() / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.touch(exist_ok=False)
            self.app.toast(f"created {target.name}")
            self.reload_tree()
        except Exception as exc:
            self.app.toast(f"{type(exc).__name__}: {exc}", "error")

    def _create_folder(self, name: str) -> None:
        try:
            target = self.target_dir() / name
            target.mkdir(parents=False, exist_ok=False)
            self.app.toast(f"created {target.name}/")
            self.reload_tree()
        except Exception as exc:
            self.app.toast(f"{type(exc).__name__}: {exc}", "error")

    def action_rename(self) -> None:
        path = self.current_path()
        if path == self.root:
            self.app.toast("select a file or folder below the root first", "warning")
            return
        self._ask_name(
            f"Rename {path.name}",
            path.name,
            lambda name: self._rename(path, name),
        )

    def _rename(self, path: Path, name: str) -> None:
        if not name or name == path.name:
            return
        try:
            target = path.with_name(name)
            if target.exists():
                self.app.toast(f"{name} already exists", "error")
                return
            path.rename(target)
            self.app.toast(f"renamed to {name}")
            self.reload_tree()
        except Exception as exc:
            self.app.toast(f"{type(exc).__name__}: {exc}", "error")

    def action_delete_path(self) -> None:
        path = self.current_path()
        if path == self.root:
            self.app.toast("refusing to delete the current root", "warning")
            return
        self.app.push_screen(
            ConfirmModal("Delete permanently?", str(path)),
            lambda ok: self._delete(path) if ok else None,
        )

    def _delete(self, path: Path) -> None:
        try:
            if path.is_dir():
                shutil.rmtree(path)
            else:
                path.unlink()
            self.app.toast(f"deleted {path.name}")
            self.reload_tree()
        except Exception as exc:
            self.app.toast(f"{type(exc).__name__}: {exc}", "error")

    def action_zip_path(self) -> None:
        self.run_worker(self._zip_async(self.current_path()))

    async def _zip_async(self, path: Path) -> None:
        ok, message = await asyncio.to_thread(zip_path, path)
        self.app.toast(message, "information" if ok else "error")
        if ok:
            self.reload_tree()

    def action_open_explorer(self) -> None:
        path = self.current_path()
        try:
            open_in_explorer(path if path.is_dir() else path.parent)
        except OSError:
            open_in_explorer(self.root)

    def action_open_terminal(self) -> None:
        open_terminal_here(self.target_dir())

    def action_toggle_hidden(self) -> None:
        self.show_hidden = not self.show_hidden
        self.app.toast(
            "showing dot entries" if self.show_hidden else "hiding dot entries"
        )
        self.run_worker(self.navigate(self.root))

    def reload_tree(self) -> None:
        self.run_worker(self._reload_async())

    async def _reload_async(self) -> None:
        try:
            await self.query_one("#files", DirectoryTree).reload()
        except Exception:
            pass


class ProcessPanel(Vertical):
    BINDINGS = [
        Binding("k", "kill_process", "Kill", show=False),
        Binding("delete", "kill_process", "Kill", show=False),
        Binding("r", "refresh_processes", "Refresh", show=False),
    ]

    def compose(self) -> ComposeResult:
        yield Static("▚ PROCESSES", classes="section")
        yield Input(placeholder="filter name or pid…", id="procsearch")
        yield DataTable(
            id="proctable",
            cursor_type="row",
            zebra_stripes=True,
            cell_padding=1,
        )

    def on_mount(self) -> None:
        table = self.query_one(DataTable)
        table.add_column("PID", key="pid", width=6)
        table.add_column("NAME", key="name", width=16)
        table.add_column("CPU", key="cpu", width=5)
        table.add_column("MEM", key="mem", width=7)

    def on_input_changed(self, event: Input.Changed) -> None:
        if event.input.id == "procsearch":
            self.app.set_proc_filter(event.value)

    def action_kill_process(self) -> None:
        table = self.query_one(DataTable)
        if table.row_count == 0 or table.cursor_row < 0:
            self.app.toast("no process selected", "warning")
            return
        try:
            row = table.get_row_at(table.cursor_row)
            pid = int(row[0])
            name = str(row[1])
        except Exception as exc:
            self.app.toast(f"cannot read selection: {exc}", "error")
            return
        self.app.push_screen(
            ConfirmModal(f"Kill {name} (PID {pid})?", "taskkill /T /F"),
            lambda ok: self.app.kill_async(pid) if ok else None,
        )

    def action_refresh_processes(self) -> None:
        self.app.tick_processes_now()


QUICK_ITEMS: tuple[tuple[str, str], ...] = (
    ("ops", "Command deck · F4"),
    ("scripts", "Custom scripts · Ctrl+G"),
    ("wifi", "Wi-Fi · toggle adapter"),
    ("bluetooth", "Bluetooth · toggle radio"),
    ("vol_up", "Volume · up"),
    ("vol_down", "Volume · down"),
    ("vol_mute", "Volume · mute"),
    ("power_high", "Power · high performance"),
    ("power_saver", "Power · power saver"),
    ("env", "Environment variables"),
    ("tools", "Check WSL toolchain"),
    ("config", "Open config folder"),
)


class QuickPanel(Vertical):
    def compose(self) -> ComposeResult:
        yield Static("▚ QUICK CONTROLS", classes="section")
        items = [
            ListItem(Label(text), id=key) for key, text in QUICK_ITEMS
        ]
        yield ListView(*items, id="quick", initial_index=0)

    def on_list_view_selected(self, event: ListView.Selected) -> None:
        event.stop()
        item = event.item
        if item is not None and item.id:
            self.app.quick_action(item.id)


# === SCREENS ===


class PromptModal(ModalScreen):
    """Single-line prompt, returns str or None."""

    BINDINGS = [Binding("escape", "cancel", "Cancel", show=False)]

    def __init__(self, title: str, default: str = "", hint: str = "") -> None:
        super().__init__()
        self._title = title
        self._default = default
        self._hint = hint

    def compose(self) -> ComposeResult:
        with Vertical(id="modal"):
            yield Static(Text(self._title), id="modal-title")
            if self._hint:
                yield Static(Text(self._hint), classes="hint")
            yield Input(value=self._default, id="modal-input")
            with Horizontal(id="modal-buttons"):
                yield Button("OK", id="ok", variant="primary")
                yield Button("Cancel", id="cancel")

    def on_mount(self) -> None:
        entry = self.query_one("#modal-input", Input)
        entry.focus()
        entry.cursor_position = len(entry.value)

    def on_input_submitted(self, event: Input.Submitted) -> None:
        event.stop()
        self.dismiss(event.value)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "ok":
            self.dismiss(self.query_one("#modal-input", Input).value)
        else:
            self.dismiss(None)

    def action_cancel(self) -> None:
        self.dismiss(None)


class ConfirmModal(ModalScreen):
    """Yes/No dialog, returns bool."""

    BINDINGS = [
        Binding("escape", "no", "No", show=False),
        Binding("y", "yes", "Yes", show=False),
        Binding("n", "no", "No", show=False),
    ]

    def __init__(self, title: str, detail: str = "") -> None:
        super().__init__()
        self._title = title
        self._detail = detail

    def compose(self) -> ComposeResult:
        with Vertical(id="modal"):
            yield Static(Text(self._title), id="modal-title")
            if self._detail:
                yield Static(Text(self._detail), classes="hint")
            with Horizontal(id="modal-buttons"):
                yield Button("Yes", id="yes", variant="error")
                yield Button("No", id="no", variant="primary")

    def on_mount(self) -> None:
        self.query_one("#no", Button).focus()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        self.dismiss(event.button.id == "yes")

    def action_yes(self) -> None:
        self.dismiss(True)

    def action_no(self) -> None:
        self.dismiss(False)


class HelpModal(ModalScreen):
    BINDINGS = [Binding("escape", "close", "Close", show=False)]

    def compose(self) -> ComposeResult:
        with Vertical(id="modal", classes="tall"):
            yield Static("CYBERDECK · HELP", id="modal-title")
            with VerticalScroll(id="helpbody"):
                yield Static(self._table())
            yield Static("esc to close · Ctrl+Q quits from anywhere", classes="hint")

    def _table(self) -> Table:
        table = Table.grid(padding=(0, 2))
        table.add_column(style="bold")
        table.add_column()
        table.add_row("F1 / F2 / F3", "full deck · hacker terminal · split recon")
        table.add_row("F4", "CYBER OPS ready-to-run command deck")
        table.add_row("Ctrl+Q", "quit and return to your normal shell")
        table.add_row("Ctrl+C", "stop the running command")
        table.add_row("Ctrl+K", "switch environment (Kali / Ubuntu / host)")
        table.add_row("Ctrl+G", "custom persistent scripts")
        table.add_row("Ctrl+T", "cycle live theme")
        table.add_row("Ctrl+F", "focus the process filter")
        table.add_row("Ctrl+L", "clear the active console")
        table.add_row("F5 / F6 / F7", "recon presets: localhost ports · DNS · subnet sweep")
        table.add_row("?", "this help")
        table.add_row("", "")
        table.add_row("exit / quit", "close the deck")
        table.add_row("theme <name>", "matrix · cyberpunk · mr-robot · amber-crt · stealth")
        table.add_row("mode f1|f2|f3", "switch layout")
        table.add_row("distro <name>", "switch WSL environment (kali, ubuntu, exact name)")
        table.add_row("env", "open the Kali / Ubuntu / host selector (Ctrl+K)")
        table.add_row("env vars", "view environment variables (masked)")
        table.add_row("host", "switch to the Windows host environment")
        table.add_row("deps", "check and install nmap/dig/whois/curl/ss/ip/ssh/traceroute")
        table.add_row("labdeps", "optional WSL web scanners (nikto/whatweb/gobuster/ffuf)")
        table.add_row("recon <cmd>", "run a command in the recon pane (F3)")
        table.add_row("ports [host]", "nmap top-100 TCP ports (default 127.0.0.1)")
        table.add_row("scan [host]", "alias for ports")
        table.add_row("netscan [cidr]", "nmap host-discovery sweep (private LAN, max /22)")
        table.add_row("lanmap [cidr]", "LAN device census with IP/host/MAC table")
        table.add_row("world", "public IP/ASN + World Bank internet-user estimate")
        table.add_row("dns <domain>", "dig (WSL) or Resolve-DnsName (host)")
        table.add_row("http <url>", "curl -I headers (curl.exe on host)")
        table.add_row("trace <host>", "traceroute (WSL) or tracert (host)")
        table.add_row("ops / commands", "open the F4 command deck (100+ commands)")
        table.add_row("scripts / custom", "open the persistent custom script manager")
        table.add_row("wifi [status|on|off]", "inspect or toggle the Wi-Fi adapter")
        table.add_row("!<cmd>", "suspend the deck and run interactively (ssh, vim…)")
        table.add_row("cd / pwd", "change directory for subsequent commands")
        table.add_row("ps [filter] / kill <pid>", "process list and instant kill")
        table.add_row("env NAME=VALUE", "set and persist a user environment variable")
        table.add_row("sysinfo / metrics", "telemetry dump · memory and worker metrics")
        table.add_row("", "")
        table.add_row("file keys", "n new file · Ctrl+N folder · r rename · Del delete")
        table.add_row("", "z zip · o Explorer · t terminal in folder")
        table.add_row("", "")
        table.add_row("WSL1", "kali-linux / Ubuntu via wsl -d; switch WSL2 to 1 with")
        table.add_row("", "wsl --set-version <distro> 1")
        return table

    def action_close(self) -> None:
        self.dismiss(None)


class EnvModal(ModalScreen):
    BINDINGS = [Binding("escape", "close", "Close", show=False)]

    _SENSITIVE = re.compile(r"(KEY|TOKEN|SECRET|PASS|CRED|AUTH|SESSION)", re.I)

    def compose(self) -> ComposeResult:
        with Vertical(id="modal", classes="tall"):
            yield Static("ENVIRONMENT VARIABLES", id="modal-title")
            yield Static(
                "Process environment, values masked for sensitive names. "
                "Set one with: env NAME=VALUE",
                classes="hint",
            )
            yield DataTable(id="envtable", cursor_type="row", zebra_stripes=True)
            yield Static("esc to close", classes="hint")

    def on_mount(self) -> None:
        table = self.query_one(DataTable)
        table.add_column("NAME", key="name", width=28)
        table.add_column("VALUE", key="value")
        for name in sorted(os.environ):
            value = os.environ[name]
            if self._SENSITIVE.search(name):
                value = "•" * min(len(value), 12) + "  (masked)"
            else:
                value = shorten(value, 100)
            table.add_row(name, value)

    def action_close(self) -> None:
        self.dismiss(None)


class ScriptEditorModal(ModalScreen):
    """Create or edit a persistent custom script."""

    BINDINGS = [
        Binding("escape", "cancel", "Cancel", priority=True, show=False),
        Binding("ctrl+s", "save", "Save", priority=True, show=False),
    ]

    def __init__(
        self,
        env_name: str,
        palette: dict[str, str],
        script: Optional[CustomScript] = None,
    ) -> None:
        super().__init__()
        self.env_name = env_name
        self.palette = palette
        self.script = script
        if env_name == "host":
            self.language = "powershell"
            self.default_body = (
                "# CyberDeck custom PowerShell script\n"
                "# Authorized systems only.\n\n"
                'Write-Output "hello from CyberDeck"\n'
            )
        else:
            self.language = "bash"
            self.default_body = (
                "#!/usr/bin/env bash\n"
                "# CyberDeck custom script\n"
                "# Authorized systems only.\n\n"
                "uname -a\n"
            )

    def compose(self) -> ComposeResult:
        script = self.script
        name = script.name if script else "my-script"
        body = read_custom_script(script.path) if script else self.default_body
        channel = script.channel if script else "shell"
        with Vertical(id="modal", classes="tall script"):
            yield Static(
                "CUSTOM SCRIPT // EDIT" if script else "CUSTOM SCRIPT // NEW",
                id="modal-title",
            )
            yield Static(
                f"environment {self.env_name} · saved under {SCRIPTS_DIR}",
                id="scriptnote",
            )
            yield Input(value=name, placeholder="script-name", id="scriptname")
            yield Checkbox(
                "Run in the F3 recon pane",
                value=(channel == "recon"),
                id="scriptrecon",
            )
            yield TextArea(
                body,
                language=self.language,
                soft_wrap=True,
                show_line_numbers=True,
                id="scriptbody",
            )
            with Horizontal(id="scriptbuttons"):
                yield Button("Save", id="script-save", variant="primary")
                yield Button("Cancel", id="script-cancel")
            yield Static(
                "Ctrl+S save · Esc cancel · the script runs with your privileges",
                classes="hint",
            )

    def on_mount(self) -> None:
        entry = self.query_one("#scriptname", Input)
        entry.focus()
        entry.cursor_position = len(entry.value)

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id == "scriptname":
            event.stop()
            self.query_one("#scriptbody", TextArea).focus()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "script-save":
            self.action_save()
        elif event.button.id == "script-cancel":
            self.dismiss(None)

    def action_save(self) -> None:
        name = self.query_one("#scriptname", Input).value
        body = self.query_one("#scriptbody", TextArea).text
        channel = (
            "recon"
            if self.query_one("#scriptrecon", Checkbox).value
            else "shell"
        )
        old_path = self.script.path if self.script else None
        ok, message, _ = save_custom_script(
            self.env_name, name, body, channel, old_path
        )
        if not ok:
            self.app.toast(message, "error", timeout=7)
            return
        self.app.toast(message)
        self.dismiss(True)

    def action_cancel(self) -> None:
        self.dismiss(None)


class ScriptsModal(ModalScreen):
    """Persistent custom-script manager."""

    BINDINGS = [
        Binding("escape", "close", "Close", priority=True, show=False),
        Binding("a", "add", "Add", show=False),
        Binding("e", "edit", "Edit", show=False),
        Binding("d", "delete", "Delete", show=False),
        Binding("o", "open_folder", "Folder", show=False),
    ]

    def __init__(self, env_name: str, palette: dict[str, str]) -> None:
        super().__init__()
        self.env_name = env_name
        self.palette = palette
        self.scripts: list[CustomScript] = []

    def compose(self) -> ComposeResult:
        env = "WINDOWS HOST" if self.env_name == "host" else self.env_name
        hint = Text()
        hint.append(f"ENV {env}  ", style=self.palette["accent"])
        hint.append("enter run · i insert · a add · e edit · d delete · o folder", style=self.palette["secondary"])
        with Vertical(id="modal", classes="tall ops"):
            yield Static("CUSTOM SCRIPTS // PERSISTENT", id="modal-title")
            yield Static(hint, id="opshint")
            yield ListView(id="scriptslist")
            yield Static(
                f"folder: {SCRIPTS_DIR} · recon- prefix runs in F3 · "
                "drop-in .ps1/.sh files appear on reopen",
                classes="hint",
            )

    async def on_mount(self) -> None:
        await self._rebuild()
        try:
            self.query_one("#scriptslist", ListView).focus()
        except Exception:
            pass

    def _item(self, index: int, script: CustomScript) -> ListItem:
        palette = self.palette
        color = palette["warning"] if script.channel == "recon" else palette["primary"]
        text = Text()
        text.append(f"[{script.channel.upper()}] ", style=f"bold {color}")
        text.append(script.name, style=f"bold {palette['fg']}")
        text.append(f"\n  {script.path}", style=palette["secondary"])
        return ListItem(Label(text), id=f"script-{index}")

    async def _rebuild(self) -> None:
        self.scripts = list_custom_scripts(self.env_name)
        try:
            list_view = self.query_one("#scriptslist", ListView)
        except Exception:
            return
        await list_view.remove_children()
        if not self.scripts:
            await list_view.mount(
                ListItem(
                    Label(
                        Text(
                            "no custom scripts yet · press a to create one",
                            style=self.palette["warning"],
                        )
                    )
                )
            )
            return
        await list_view.mount(
            *[self._item(i, script) for i, script in enumerate(self.scripts)]
        )
        list_view.index = 0

    def _selected(self) -> Optional[CustomScript]:
        try:
            list_view = self.query_one("#scriptslist", ListView)
        except Exception:
            return None
        index = list_view.index
        if index is None or index < 0 or index >= len(self.scripts):
            return None
        return self.scripts[index]

    def _activate(self, action: str) -> None:
        script = self._selected()
        if script is None:
            return
        command = script_launch_command(self.env_name, script.path)
        self.dismiss(
            OpSelection(action, command, script.channel, "127.0.0.1", False)
        )

    def on_list_view_selected(self, event: ListView.Selected) -> None:
        event.stop()
        self._activate("run")

    def on_key(self, event: Any) -> None:
        if event.key == "i" and isinstance(self.focused, ListView):
            event.stop()
            self._activate("insert")

    def action_add(self) -> None:
        self.app.push_screen(
            ScriptEditorModal(self.env_name, dict(self.palette), None),
            self._editor_done,
        )

    def action_edit(self) -> None:
        script = self._selected()
        if script is None:
            self.app.toast("select a script first", "warning")
            return
        self.app.push_screen(
            ScriptEditorModal(self.env_name, dict(self.palette), script),
            self._editor_done,
        )

    def _editor_done(self, saved: Optional[bool]) -> None:
        if saved:
            self.run_worker(self._rebuild())

    def action_delete(self) -> None:
        script = self._selected()
        if script is None:
            self.app.toast("select a script first", "warning")
            return

        def delete(ok: bool) -> None:
            if not ok:
                return
            try:
                script.path.unlink()
                self.app.toast(f"deleted {script.path.name}")
            except Exception as exc:
                self.app.toast(f"delete failed: {exc}", "error")
                return
            self.run_worker(self._rebuild())

        self.app.push_screen(
            ConfirmModal("Delete custom script?", str(script.path)),
            delete,
        )

    def action_open_folder(self) -> None:
        try:
            SCRIPTS_DIR.mkdir(parents=True, exist_ok=True)
        except Exception:
            pass
        open_in_explorer(SCRIPTS_DIR)

    def action_close(self) -> None:
        self.dismiss(None)


class OpsModal(ModalScreen):
    """Ready-to-run command deck. Enter runs, i inserts, / filters."""

    BINDINGS = [
        Binding("escape", "close", "Close", priority=True, show=False),
        Binding("slash", "focus_filter", "Filter", show=False),
        Binding("ctrl+g", "open_scripts", "Scripts", priority=True, show=False),
    ]

    CATEGORY_COLORS = {
        "RECON": "warning",
        "NET": "primary",
        "WEB": "accent",
        "SYS": "secondary",
        "WIFI": "success",
        "LAB": "error",
        "CUSTOM": "accent",
    }
    CATEGORY_ORDER = {
        "RECON": 0,
        "NET": 1,
        "WEB": 2,
        "SYS": 3,
        "WIFI": 4,
        "LAB": 5,
        "CUSTOM": 6,
    }

    def __init__(self, env_name: str, palette: dict[str, str]) -> None:
        super().__init__()
        self.env_name = env_name
        self.palette = palette
        platform = "host" if env_name == "host" else "wsl"
        self.all_entries = [
            op for op in OPS_COMMANDS if op.platform in ("any", platform)
        ]
        for script in list_custom_scripts(env_name):
            self.all_entries.append(
                OpCommand(
                    "CUSTOM",
                    script.name,
                    script_launch_command(env_name, script.path),
                    script.channel,
                    "any",
                )
            )
        self.all_entries.sort(
            key=lambda op: self.CATEGORY_ORDER.get(op.category, 99)
        )
        self.entries = list(self.all_entries)

    def compose(self) -> ComposeResult:
        palette = self.palette
        env = "WINDOWS HOST" if self.env_name == "host" else self.env_name
        note = Text()
        note.append(f"ENV {env}  ", style=palette["accent"])
        note.append("[ AUTHORIZED TARGETS ONLY ]", style=f"bold {palette['error']}")
        note.append(
            "  enter run · i insert · / filter · Ctrl+G scripts · esc close",
            style=palette["secondary"],
        )
        with Vertical(id="modal", classes="tall ops"):
            yield Static(
                "CYBER OPS // READY-TO-RUN COMMAND DECK", id="modal-title"
            )
            yield Static(note, id="opshint")
            yield Input(placeholder="filter commands…", id="opsfilter")
            yield ListView(id="opslist")
            if self.env_name == "host":
                hint = (
                    "host mode · nmap/openssl optional · "
                    "Test-NetConnection + PowerShell entries work out of the box"
                )
            else:
                hint = (
                    "deps installs nmap/dig/whois/curl/ss/ip/ssh/traceroute "
                    "in the selected WSL distro"
                )
            yield Static(hint, classes="hint")

    async def on_mount(self) -> None:
        await self._rebuild("")
        try:
            self.query_one("#opslist", ListView).focus()
        except Exception:
            pass

    def _item(self, index: int, op: OpCommand) -> ListItem:
        palette = self.palette
        color_key = self.CATEGORY_COLORS.get(op.category, "primary")
        color = palette.get(color_key, palette["primary"])
        text = Text()
        text.append(f"[{op.category}] ", style=f"bold {color}")
        text.append(op.title, style=f"bold {palette['fg']}")
        text.append("\n  " + op.command, style=palette["secondary"])
        return ListItem(Label(text), id=f"op-{index}")

    async def _rebuild(self, query: str) -> None:
        needle = query.strip().lower()

        def matches(op: OpCommand) -> bool:
            if not needle:
                return True
            haystack = f"{op.category} {op.title} {op.command}".lower()
            return needle in haystack

        self.entries = [op for op in self.all_entries if matches(op)]
        try:
            list_view = self.query_one("#opslist", ListView)
        except Exception:
            return
        await list_view.remove_children()
        if not self.entries:
            await list_view.mount(
                ListItem(
                    Label(
                        Text(
                            "no matching commands",
                            style=self.palette["warning"],
                        )
                    )
                )
            )
            return
        await list_view.mount(
            *[self._item(index, op) for index, op in enumerate(self.entries)]
        )
        list_view.index = 0

    async def on_input_changed(self, event: Input.Changed) -> None:
        if event.input.id == "opsfilter":
            await self._rebuild(event.value)

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id == "opsfilter":
            event.stop()
            try:
                self.query_one("#opslist", ListView).focus()
            except Exception:
                pass

    def on_list_view_selected(self, event: ListView.Selected) -> None:
        event.stop()
        self._activate("run")

    def on_key(self, event: Any) -> None:
        if event.key == "i" and isinstance(self.focused, ListView):
            event.stop()
            self._activate("insert")

    def _activate(self, action: str) -> None:
        try:
            list_view = self.query_one("#opslist", ListView)
        except Exception:
            return
        index = list_view.index
        if index is None or index < 0 or index >= len(self.entries):
            return
        op = self.entries[index]
        self.dismiss(
            OpSelection(
                action,
                op.command,
                op.channel,
                op.target_default,
                op.active,
            )
        )

    def action_focus_filter(self) -> None:
        try:
            entry = self.query_one("#opsfilter", Input)
            entry.focus()
            entry.cursor_position = len(entry.value)
        except Exception:
            pass

    def action_open_scripts(self) -> None:
        self.dismiss(None)
        self.app.call_after_refresh(self.app.action_open_scripts)

    def action_close(self) -> None:
        self.dismiss(None)


class DistroScreen(ModalScreen):
    """Startup environment selector: Kali, Ubuntu, other WSL distros, or host."""

    BINDINGS = [Binding("escape", "choose_host", "Host", show=False)]

    def __init__(self, distros: list[Distro], current: str, palette: dict[str, str]) -> None:
        super().__init__()
        self.distros = distros
        self.current = current
        self.palette = palette
        self.option_keys: list[str] = []

    def compose(self) -> ComposeResult:
        palette = self.palette
        options: list[tuple[str, Text]] = []
        for distro in self.distros:
            text = Text()
            text.append("● ", style=palette["success"] if distro.running else palette["warning"])
            text.append(distro.name, style=f"bold {palette['fg']}")
            text.append(f"   {distro.tag} · {distro.state}", style=palette["secondary"])
            if distro.default:
                text.append(" · default", style=palette["accent"])
            if distro.name == self.current:
                text.append("  ◀ current", style=palette["primary"])
            options.append((distro.name, text))
        host = Text()
        host.append("● ", style=palette["success"])
        host.append("Windows host", style=f"bold {palette['fg']}")
        host.append("   PowerShell · files · processes", style=palette["secondary"])
        if self.current == "host":
            host.append("  ◀ current", style=palette["primary"])
        options.append(("host", host))
        if not self.distros:
            install = Text()
            install.append("+ ", style=palette["warning"])
            install.append("Install WSL / a distro", style=f"bold {palette['warning']}")
            install.append("   wsl --install -d Ubuntu", style=palette["secondary"])
            options.append(("__install__", install))

        self.option_keys = [key for key, _ in options]
        with Vertical(id="modal"):
            yield Static("SELECT ENVIRONMENT", id="modal-title")
            status = Text()
            if self.distros:
                status.append(
                    f"{len(self.distros)} WSL distro(s) detected. "
                    "WSL1 is recommended; WSL2 works too.",
                    style=palette["secondary"],
                )
            else:
                status.append(
                    "WSL is not installed. The Windows host is fully available.",
                    style=palette["warning"],
                )
            yield Static(status, id="distrostatus")
            yield ListView(
                *[ListItem(Label(text), id=f"env-{index}") for index, (_, text) in enumerate(options)],
                id="distrolist",
                initial_index=0,
            )
            yield Static("1-9 quick select · enter choose · esc host", classes="hint")

    def on_mount(self) -> None:
        try:
            self.query_one("#distrolist", ListView).focus()
        except Exception:
            pass

    def on_list_view_selected(self, event: ListView.Selected) -> None:
        event.stop()
        self._choose(event.index)

    def on_key(self, event: Any) -> None:
        if event.key.isdigit():
            index = int(event.key) - 1
            if 0 <= index < len(self.option_keys):
                event.stop()
                self._choose(index)

    def _choose(self, index: int) -> None:
        if not (0 <= index < len(self.option_keys)):
            return
        key = self.option_keys[index]
        if key == "__install__":
            self.app.toast(
                "Elevated shell: wsl --install -d Ubuntu   then   wsl --set-version Ubuntu 1",
                "warning",
                timeout=12,
            )
            return
        self.dismiss(key)

    def action_choose_host(self) -> None:
        self.dismiss("host")


# === APP ===


class CyberDeckApp(App):
    CSS = CSS
    TITLE = APP_NAME

    BINDINGS = [
        Binding("ctrl+q", "quit_deck", "Quit", priority=True, show=True),
        Binding("ctrl+c", "interrupt", "Stop", priority=True, show=True),
        Binding("f1", "mode_f1", "Deck", show=True),
        Binding("f2", "mode_f2", "Terminal", show=True),
        Binding("f3", "mode_f3", "Recon", show=True),
        Binding("f4", "open_ops", "Ops", show=True),
        Binding("question_mark", "show_help", "Help", show=True),
        Binding("ctrl+t", "cycle_theme", "Theme", show=True),
        Binding("ctrl+k", "env_menu", "Env", priority=True, show=False),
        Binding("ctrl+g", "open_scripts", "Scripts", show=False),
        Binding("ctrl+f", "focus_procs", "Procs", show=False),
        Binding("ctrl+l", "clear_console", "Clear", show=False),
        Binding("f5", "recon_ports", "Ports", show=False),
        Binding("f6", "recon_dns", "DNS", show=False),
        Binding("f7", "recon_sweep", "Sweep", show=False),
    ]

    def __init__(
        self,
        env_name: str = "host",
        theme_key: str = "matrix",
        distros: Optional[list[Distro]] = None,
        show_selector: bool = True,
        mode: str = "f1",
        wan: bool = True,
        startup_warning: str = "",
    ) -> None:
        super().__init__()
        self.distros = distros or []
        self.env_name = env_name
        self.theme_key = theme_key if theme_key in THEMES else "matrix"
        self.palette = asdict(THEMES[self.theme_key])
        self.show_selector = show_selector
        self.mode = mode if mode in ("f1", "f2", "f3") else "f1"
        self.wan_enabled = wan
        self.startup_warning = startup_warning
        self.config = Config.load()
        self.monitor = Monitor()
        self.procs: set[asyncio.subprocess.Process] = set()
        self._interrupted: set[asyncio.subprocess.Process] = set()
        self._snapshot: Optional[dict[str, Any]] = None
        self._proc_cache: list[dict[str, Any]] = []
        self.proc_filter = ""
        self.public_ip = "…"
        self.tool_status: dict[str, dict[str, bool]] = {}
        self.cwd = str(HOME) if env_name == "host" else "~"
        self._started = time.time()
        self._shell_height: Optional[int] = None
        for spec in THEMES.values():
            self.register_theme(spec.to_textual())

    # -- composition ------------------------------------------------------ #

    def compose(self) -> ComposeResult:
        yield Header(show_clock=True)
        with Horizontal(id="deck"):
            with VerticalScroll(id="left"):
                yield Static(id="sysinfo")
                yield QuickPanel()
            yield FilePanel(self.distros)
            with Vertical(id="right"):
                yield Static(id="netinfo")
                yield ProcessPanel()
        with Horizontal(id="shellrow"):
            yield TerminalPane(id="shellpane")
            yield ReconPane(id="reconpane")
        yield Footer()

    def on_mount(self) -> None:
        self.title = APP_NAME
        self.theme = self.theme_key
        self.apply_mode(self.mode, announce=False, focus=False)
        if self.size.width > 0:
            self._apply_width_classes(self.size.width)
        self.refresh_chrome()
        self.banner()
        self._tick_telemetry()
        self._tick_processes()
        self.set_interval(1.0, self._tick_telemetry)
        self.set_interval(3.0, self._tick_processes)
        if self.wan_enabled:
            self.set_timer(2.0, self._refresh_public_ip)
            self.set_interval(600.0, self._refresh_public_ip)
        if self.show_selector:
            self.push_screen(
                DistroScreen(self.distros, self.env_name, dict(self.palette)),
                self._after_selector,
            )
        else:
            self._finish_start()

    def _after_selector(self, result: Optional[str]) -> None:
        if result:
            self.set_env(result, announce=False, save=True, check=False)
        self._finish_start()

    def _finish_start(self) -> None:
        self.refresh_prompt()
        self.refresh_chrome()
        self.focus_shell()
        self.call_after_refresh(self.focus_shell)
        if self.startup_warning:
            self.toast(self.startup_warning, "warning", timeout=9)
            self.startup_warning = ""
        if self.env_name != "host":
            self.check_toolchain(offer=False)

    # -- small helpers ---------------------------------------------------- #

    @property
    def shell_pane(self) -> TerminalPane:
        return self.query_one(TerminalPane)

    @property
    def recon_pane(self) -> ReconPane:
        return self.query_one(ReconPane)

    def toast(
        self,
        message: str,
        severity: str = "information",
        timeout: float = 5,
    ) -> None:
        try:
            self.notify(escape(str(message)), severity=severity, timeout=timeout)
        except Exception:
            pass

    def env_label(self) -> str:
        if self.env_name == "host":
            return "WINDOWS HOST"
        distro = self.current_distro()
        if distro is None:
            return self.env_name
        return f"{distro.name} · {distro.tag}"

    def current_distro(self) -> Optional[Distro]:
        if self.env_name == "host":
            return None
        return next((d for d in self.distros if d.name == self.env_name), None)

    def prompt_text(self) -> Text:
        palette = self.palette
        distro = self.current_distro()
        label = "host" if distro is None else distro.name
        text = Text()
        text.append(shorten(label, 14), style=f"bold {palette['primary']}")
        text.append("» ", style=f"bold {palette['accent']}")
        text.append(shorten(self.cwd, 26), style=palette["secondary"])
        return text

    def refresh_prompt(self) -> None:
        try:
            self.shell_pane.refresh_prompt()
        except Exception:
            pass

    def refresh_chrome(self) -> None:
        try:
            self.sub_title = f"{self.env_label()} · {APP_VERSION}"
            self.recon_pane.set_header()
        except Exception:
            pass

    def _out(self, sink: ConsolePane, message: str, style: Optional[str] = None) -> None:
        text = Text("  " + message)
        if style:
            text.stylize(style)
        sink.write(text)

    def _apply_width_classes(self, width: int) -> None:
        if width <= 0:
            return
        try:
            screen = self.screen
        except Exception:
            return
        screen.remove_class("narrow")
        screen.remove_class("tiny")
        if width < 122:
            screen.add_class("narrow")
        if width < 94:
            screen.add_class("tiny")

    def on_resize(self, event: Any) -> None:
        try:
            self._apply_width_classes(event.size.width)
            self._apply_layout_sizes()
        except Exception:
            pass

    def _apply_layout_sizes(self) -> None:
        try:
            shellrow = self.query_one("#shellrow")
        except Exception:
            return
        if self.mode != "f1":
            try:
                shellrow.styles.clear_rule("height")
            except Exception:
                pass
            self._shell_height = None
            return
        height = self.size.height
        if height <= 0:
            return
        if height < 32:
            target = 9
        elif height < 40:
            target = 11
        else:
            target = 14
        if getattr(self, "_shell_height", None) != target:
            try:
                shellrow.styles.height = target
                self._shell_height = target
            except Exception:
                pass

    # -- modes and themes ------------------------------------------------- #

    def apply_mode(self, mode: str, announce: bool = True, focus: bool = True) -> None:
        key = mode.strip().lower()
        key = {"1": "f1", "2": "f2", "3": "f3"}.get(key, key)
        if key not in ("f1", "f2", "f3"):
            self.toast(f"unknown mode '{mode}' (use f1, f2, f3)", "error")
            return
        self.mode = key
        try:
            for item in ("f1", "f2", "f3"):
                self.screen.remove_class(f"mode-{item}")
            self.screen.add_class(f"mode-{key}")
        except Exception:
            return
        self.config.mode = key
        self.config.save()
        if announce:
            self.toast(f"mode {key.upper()}")
        if key == "f1":
            self._render_snapshot()
            self._render_procs()
            self._tick_telemetry()
            self._tick_processes()
        self._apply_layout_sizes()
        if focus:
            self.focus_shell()

    def apply_theme(self, key: str) -> None:
        key = key.strip().lower()
        if key not in THEMES:
            self.toast(
                f"unknown theme '{key}' · try {', '.join(THEME_ORDER)}", "error"
            )
            return
        self.theme_key = key
        self.palette = asdict(THEMES[key])
        try:
            self.theme = key
        except Exception as exc:
            self.toast(f"theme error: {exc}", "error")
            return
        self.config.theme = key
        self.config.save()
        self.refresh_prompt()
        self.refresh_chrome()
        self._render_snapshot()
        self._render_procs()
        self.toast(f"theme → {THEMES[key].label}")

    def set_env(
        self, name: str, announce: bool = True, save: bool = True, check: bool = True
    ) -> None:
        if name != "host":
            distro = next((d for d in self.distros if d.name == name), None)
            if distro is None:
                self.toast(f"{name} is not installed; staying on the host", "warning")
                name = "host"
        self.env_name = name
        self.cwd = str(HOME) if name == "host" else "~"
        self.tool_status.pop(name, None)
        if save:
            self.config.env = name
            self.config.save()
        self.refresh_prompt()
        self.refresh_chrome()
        self._render_snapshot()
        if announce:
            self.toast(f"environment → {self.env_label()}")
        if name != "host" and check:
            self.check_toolchain(offer=False)

    def focus_shell(self) -> None:
        try:
            self.query_one("#shellin", ShellInput).focus()
        except Exception:
            pass

    def focus_recon(self) -> None:
        try:
            self.query_one("#reconin", ShellInput).focus()
        except Exception:
            pass

    # -- telemetry -------------------------------------------------------- #

    def _load_color(self, pct: float) -> str:
        if pct >= 85:
            return self.palette["error"]
        if pct >= 60:
            return self.palette["warning"]
        return self.palette["success"]

    @work(thread=True, exclusive=True, group="telemetry")
    def _tick_telemetry(self) -> None:
        if self.mode == "f2":
            return
        try:
            snapshot = self.monitor.snapshot()
        except Exception:
            return
        try:
            self.call_from_thread(self._apply_snapshot, snapshot)
        except Exception:
            pass

    def _apply_snapshot(self, snapshot: dict[str, Any]) -> None:
        self._snapshot = snapshot
        self._render_snapshot()

    def _render_snapshot(self) -> None:
        snapshot = self._snapshot
        if snapshot is None:
            return
        palette = self.palette
        try:
            sysinfo = self.query_one("#sysinfo", Static)
            netinfo = self.query_one("#netinfo", Static)
        except Exception:
            return

        now = datetime.now().strftime("%H:%M:%S")
        cpu = float(snapshot["cpu"])
        freq = float(snapshot["freq"])
        cores = snapshot["cores"][:8]
        lines = [
            f"[b {palette['primary']}]▚ TELEMETRY[/] [dim]{now}[/]",
            "",
            f"[{palette['secondary']}]CPU[/] {bar(cpu, 10)} "
            f"[{self._load_color(cpu)}]{cpu:3.0f}%[/] "
            f"[dim]{'—' if freq <= 0 else f'{freq / 1000:.1f}G'}[/]",
        ]
        for start in range(0, len(cores), 2):
            cells = []
            for offset, value in enumerate(cores[start : start + 2]):
                index = start + offset
                color = self._load_color(float(value))
                cells.append(
                    f"[dim]{index:02d}[/] [{color}]{bar(float(value), 6)}[/]"
                )
            lines.append("   " + "   ".join(cells))
        if len(snapshot["cores"]) > 8:
            lines.append(
                f"   [dim]+{len(snapshot['cores']) - 8} more cores[/]"
            )

        used, total, pct = snapshot["ram"]
        gb = 1024 ** 3
        lines.append(
            f"[{palette['secondary']}]MEM[/] {bar(float(pct), 8)} "
            f"[{self._load_color(float(pct))}]{float(pct):3.0f}%[/] "
            f"[dim]{used / gb:.1f}/{total / gb:.1f}G[/]"
        )
        swap_used, swap_total, swap_pct = snapshot["swap"]
        if swap_total:
            lines.append(
                f"[{palette['secondary']}]SWP[/] {bar(float(swap_pct), 8)} "
                f"[dim]{swap_used / gb:.1f}/{swap_total / gb:.1f}G[/]"
            )
        lines.append(
            f"[{palette['secondary']}]I/O[/] R {human_rate(snapshot['diskr'])}"
            f" [dim]W[/] {human_rate(snapshot['diskw'])}"
        )
        lines.append(
            f"    [dim]↓[/] {human_rate(snapshot['netd'])}"
            f"  [dim]↑[/] {human_rate(snapshot['netu'])}"
        )

        battery = snapshot["battery"]
        if battery:
            left = battery["left"]
            suffix = (
                f" · {fmt_uptime(left)}"
                if left and left > 0
                else (" · charging" if battery["plugged"] else "")
            )
            lines.append(
                f"[{palette['secondary']}]BAT[/] {bar(float(battery['pct']), 8)} "
                f"[{self._load_color(100 - float(battery['pct']))}]{battery['pct']:.0f}%[/]"
                f"[dim]{suffix}[/]"
            )

        established, listening = snapshot["sockets"]
        lines.append(
            f"[dim]PROC[/] {snapshot['nprocs']} · {snapshot['ncores']}T · "
            f"[dim]SOCK[/] {established}/{listening}"
        )
        lines.append(f"[dim]UP  [/] {fmt_uptime(snapshot['uptime'])}")
        sysinfo.update("\n".join(lines))

        net_lines = [
            f"[b {palette['primary']}]▚ NETWORK[/]",
            f"[dim]HOST[/] {escape(str(snapshot['host']))}",
            f"[dim]LAN [/] {escape(snapshot['lan'] or '—')}",
            f"[dim]WAN [/] {escape(self.public_ip)}",
            f"[dim]TCP [/] {established} established · {listening} listening",
        ]
        statuses = self.tool_status.get(self.env_name)
        if statuses:
            missing = [name for name, ok in statuses.items() if not ok]
            if missing:
                net_lines.append(
                    f"[dim]TOOL[/] [{palette['warning']}]{len(missing)} missing[/] "
                    f"[dim]{escape(','.join(missing[:3]))}[/]"
                )
            else:
                net_lines.append(
                    f"[dim]TOOL[/] [{palette['success']}]all present[/]"
                )
        else:
            net_lines.append("[dim]TOOL[/] [dim]run deps to scan[/]")
        if self.distros:
            for distro in self.distros[:2]:
                marker = "▸" if distro.name == self.env_name else " "
                net_lines.append(
                    f"[dim]{marker}[/] {escape(shorten(distro.name, 18))} "
                    f"[dim]{distro.tag} · {escape(distro.state)}[/]"
                )
        else:
            net_lines.append("[dim]WSL [/] not installed")
        netinfo.update("\n".join(net_lines))

    @work(thread=True, exclusive=True, group="wan")
    def _refresh_public_ip(self) -> None:
        if not self.wan_enabled:
            return
        ip = fetch_public_ip()
        try:
            self.call_from_thread(self._set_public_ip, ip)
        except Exception:
            pass

    def _set_public_ip(self, ip: str) -> None:
        self.public_ip = ip
        self._render_snapshot()

    # -- processes -------------------------------------------------------- #

    @work(thread=True, exclusive=True, group="processes")
    def _tick_processes(self) -> None:
        if self.mode == "f2":
            return
        rows = collect_processes()
        try:
            self.call_from_thread(self._apply_procs, rows)
        except Exception:
            pass

    def _apply_procs(self, rows: list[dict[str, Any]]) -> None:
        self._proc_cache = rows
        self._render_procs()

    def set_proc_filter(self, value: str) -> None:
        self.proc_filter = value
        self._render_procs()

    def _render_procs(self) -> None:
        if self.mode != "f1":
            return
        try:
            table = self.query_one("#proctable", DataTable)
        except Exception:
            return
        needle = self.proc_filter.strip().lower()
        rows = self._proc_cache
        if needle:
            rows = [
                row
                for row in rows
                if needle in row["name"].lower() or needle in str(row["pid"])
            ]
        rows = rows[:120]
        previous = table.cursor_row
        table.clear(columns=False)
        for row in rows:
            table.add_row(
                str(row["pid"]),
                clip(row["name"], 16),
                f"{row['cpu']:.1f}",
                human_bytes(row["mem"]).replace(" ", ""),
                key=str(row["pid"]),
            )
        if rows:
            target = min(max(previous, 0), len(rows) - 1)
            try:
                table.move_cursor(row=target)
            except Exception:
                pass

    def tick_processes_now(self) -> None:
        self._tick_processes()

    def kill_async(self, pid: int) -> None:
        self.run_worker(self._kill_async(pid), group="kill")

    async def _kill_async(self, pid: int) -> None:
        ok, message = await asyncio.to_thread(kill_pid, pid)
        self.toast(message, "information" if ok else "error")
        if ok:
            self._tick_processes()

    def _kill_process_now(self, proc: asyncio.subprocess.Process) -> None:
        try:
            if proc.returncode is not None:
                return
            if IS_WINDOWS and proc.pid:
                subprocess.run(
                    ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                    capture_output=True,
                    timeout=5,
                    creationflags=CREATE_NO_WINDOW,
                )
            else:
                proc.kill()
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass

    def _terminate_all(self) -> None:
        for proc in list(self.procs):
            self._kill_process_now(proc)
        self.procs.clear()

    # -- command execution ------------------------------------------------ #

    def execute_line(self, line: str, sink: ConsolePane) -> None:
        line = line.strip()
        if not line:
            return
        sink.echo(line)
        if line.startswith("!"):
            self.run_interactive(line[1:].strip())
            return
        if self.handle_builtin(line, sink):
            return
        first = line.split(None, 1)[0].lower()
        if sink.channel == "shell" and first in INTERACTIVE_COMMANDS:
            self.run_interactive(line)
            return
        self.start_stream(line, sink)

    def start_stream(self, command: str, sink: ConsolePane) -> None:
        try:
            argv, label = build_command(command, self.env_name, self.cwd)
        except Exception as exc:
            self.toast(f"cannot build command: {exc}", "error")
            return
        self._stream_args(argv, command, sink, label)

    def _stream_args(
        self,
        argv: list[str],
        display: str,
        sink: ConsolePane,
        label: str,
    ) -> None:
        self.run_worker(
            self._stream(display, argv, sink, label),
            group=sink.channel,
            exclusive=True,
            exit_on_error=False,
            name=sink.channel,
        )

    async def _stream(
        self,
        display: str,
        argv: list[str],
        sink: ConsolePane,
        label: str,
    ) -> None:
        palette = self.palette
        sink.write(
            Text(f"  ↳ {label} :: {display}", style=palette["secondary"])
        )
        proc: Optional[asyncio.subprocess.Process] = None
        try:
            proc = await asyncio.create_subprocess_exec(
                *argv,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
                env={**os.environ, "WSL_UTF8": "1", "TERM": "xterm-256color"},
            )
            self.procs.add(proc)
            assert proc.stdout is not None
            buffer = ""
            while True:
                chunk = await proc.stdout.read(4096)
                if not chunk:
                    break
                decoded = chunk.decode("utf-8", "replace").replace("\r\n", "\n")
                buffer += decoded
                while "\n" in buffer:
                    line, buffer = buffer.split("\n", 1)
                    line = line.rstrip("\r")
                    if line:
                        try:
                            sink.write(Text.from_ansi(line))
                        except Exception:
                            sink.write(Text(line))
                if len(buffer) > 16384:
                    try:
                        sink.write(Text.from_ansi(buffer))
                    except Exception:
                        sink.write(Text(buffer))
                    buffer = ""
            if buffer.strip():
                try:
                    sink.write(Text.from_ansi(buffer.rstrip("\r")))
                except Exception:
                    sink.write(Text(buffer.rstrip("\r")))
            code = await proc.wait()
            if proc in self._interrupted:
                sink.write(Text("  ■ interrupted", style=palette["warning"]))
                self._interrupted.discard(proc)
            elif code == 0:
                sink.write(Text("  ✓ done", style=palette["success"]))
            else:
                sink.write(
                    Text(f"  ✖ exit {code}", style=palette["error"])
                )
        except asyncio.CancelledError:
            if proc is not None and proc.returncode is None:
                self._kill_process_now(proc)
            sink.write(Text("  ■ cancelled", style=palette["warning"]))
            raise
        except FileNotFoundError:
            sink.write(
                Text(f"  ✖ executable not found: {argv[0]}", style=palette["error"])
            )
        except Exception as exc:
            sink.write(
                Text(f"  ✖ {type(exc).__name__}: {exc}", style=palette["error"])
            )
        finally:
            if proc is not None:
                self.procs.discard(proc)
                self._interrupted.discard(proc)
                if proc.returncode is None:
                    self._kill_process_now(proc)

    def run_interactive(self, command: str) -> None:
        command = command.strip()
        if not command:
            return
        try:
            argv, label = build_command(command, self.env_name, self.cwd)
        except Exception as exc:
            self.toast(f"cannot build command: {exc}", "error")
            return
        try:
            with self.suspend():
                print()
                print(f"  {APP_NAME}: interactive {label} session")
                print(f"  {command}")
                print("  type 'exit' (or close the program) to return to CyberDeck")
                print()
                try:
                    subprocess.call(argv)
                except Exception as exc:
                    print(f"  failed: {type(exc).__name__}: {exc}")
                try:
                    input("  press Enter to return to CyberDeck… ")
                except (EOFError, KeyboardInterrupt):
                    pass
        except Exception as exc:
            self.toast(f"could not suspend the TUI: {exc}", "error")
        finally:
            try:
                self.refresh()
            except Exception:
                pass
            self.focus_shell()

    # -- builtins --------------------------------------------------------- #

    def _default_subnet(self) -> str:
        lan = (self._snapshot or {}).get("lan") or ""
        if lan.count(".") == 3:
            return ".".join(lan.split(".")[:3]) + ".0/24"
        return "192.168.1.0/24"

    def _run_recon(self, command: str) -> None:
        self.apply_mode("f3", focus=False)
        self.recon_pane.submit_text(command)

    def _local_network(
        self, target: str
    ) -> tuple[Optional[ipaddress.IPv4Network], str]:
        raw = target.strip() or self._default_subnet()
        try:
            network = ipaddress.ip_network(raw, strict=False)
        except ValueError as exc:
            return None, f"invalid IPv4 CIDR: {exc}"
        if network.version != 4:
            return None, "only IPv4 ranges are supported by the LAN census"
        if not (
            network.is_private
            or network.is_loopback
            or network.is_link_local
        ):
            return None, (
                "refused: lanmap only scans RFC1918 / loopback / link-local "
                "ranges. Whole-internet scanning is not supported. Use "
                "'world' for global context or 'ports <authorized-host>'."
            )
        if network.num_addresses > 1024:
            return None, (
                f"refused: {network.with_prefixlen} has "
                f"{network.num_addresses} addresses; the maximum is /22 "
                "(1024 addresses)"
            )
        return network, ""

    def _lanmap_command(self, arg: str, sink: ConsolePane) -> None:
        network, error = self._local_network(arg)
        if network is None:
            self._out(sink, error, self.palette["error"])
            self.toast(error, "error", timeout=9)
            return
        self.push_screen(
            ConfirmModal(
                f"Scan {network.with_prefixlen}?",
                "LAN census uses nmap -sn. Only scan networks you own or "
                "have explicit permission to test.",
            ),
            lambda ok: self._start_lan_census(network) if ok else None,
        )

    def _start_lan_census(self, network: ipaddress.IPv4Network) -> None:
        self.apply_mode("f3", focus=False)
        self.recon_pane.write(
            Text(
                f"  LAN CENSUS {network.with_prefixlen} · nmap -sn",
                style=f"bold {self.palette['primary']}",
            )
        )
        self.run_worker(
            self._lan_census(network),
            group="lanmap",
            exclusive=True,
            exit_on_error=False,
        )

    async def _lan_census(self, network: ipaddress.IPv4Network) -> None:
        command = f"nmap -sn -T4 {network.with_prefixlen}"
        try:
            argv, _ = build_command(command, self.env_name, self.cwd)
        except Exception as exc:
            self.recon_pane.write(
                Text(f"  census failed: {exc}", style=self.palette["error"])
            )
            return
        proc: Optional[asyncio.subprocess.Process] = None
        output = b""
        try:
            proc = await asyncio.create_subprocess_exec(
                *argv,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
                env={**os.environ, "WSL_UTF8": "1", "TERM": "xterm-256color"},
            )
            self.procs.add(proc)
            output, _ = await asyncio.wait_for(
                proc.communicate(), timeout=240
            )
        except asyncio.TimeoutError:
            if proc is not None:
                self._kill_process_now(proc)
            self.recon_pane.write(
                Text(
                    "  census timed out after 240 seconds",
                    style=self.palette["error"],
                )
            )
            return
        except Exception as exc:
            self.recon_pane.write(
                Text(
                    f"  census failed: {type(exc).__name__}: {exc}",
                    style=self.palette["error"],
                )
            )
            return
        finally:
            if proc is not None:
                self.procs.discard(proc)

        text = (output or b"").decode("utf-8", "replace")
        devices = parse_nmap_ping(text)
        if devices:
            table = Table(
                title=f"LAN CENSUS {network.with_prefixlen}",
                title_style=f"bold {self.palette['primary']}",
                border_style=self.palette["secondary"],
                show_lines=False,
            )
            table.add_column("IP", style=self.palette["accent"])
            table.add_column("HOST", style=self.palette["fg"])
            table.add_column("MAC / VENDOR", style=self.palette["secondary"])
            for device in devices:
                mac_vendor = device["mac"] or "—"
                if device["vendor"]:
                    mac_vendor += f" · {device['vendor']}"
                table.add_row(
                    device["ip"],
                    device["host"] or "—",
                    mac_vendor,
                )
            self.recon_pane.write(table)
            self.recon_pane.write(
                Text(
                    f"  devices up: {len(devices)}",
                    style=f"bold {self.palette['success']}",
                )
            )
            self.toast(f"{len(devices)} devices up on {network.with_prefixlen}")
        else:
            self.recon_pane.write(
                Text(
                    "  no devices parsed; raw output:",
                    style=self.palette["warning"],
                )
            )
            for line in text.splitlines()[-20:]:
                self.recon_pane.write(Text("  " + line))

    def _world_command(self, sink: ConsolePane) -> None:
        self._out(
            sink,
            "fetching public IP/ASN and the World Bank internet estimate…",
            self.palette["secondary"],
        )
        self.run_worker(
            self._world_async(sink),
            group="world",
            exclusive=True,
            exit_on_error=False,
        )

    async def _world_async(self, sink: ConsolePane) -> None:
        data = await asyncio.to_thread(fetch_world_context)
        palette = self.palette
        text = Text()
        text.append("INTERNET CONTEXT\n", style=f"bold {palette['primary']}")
        text.append("  public IP   ", style=palette["secondary"])
        text.append(data.get("ip", "unavailable") + "\n", style=palette["accent"])
        if data.get("asn") or data.get("org"):
            text.append("  ASN / org   ", style=palette["secondary"])
            text.append(
                f"{data.get('asn', '')} {data.get('org', '')}".strip() + "\n",
                style=palette["fg"],
            )
        if data.get("city") or data.get("country"):
            text.append("  location    ", style=palette["secondary"])
            text.append(
                ", ".join(
                    part
                    for part in (data.get("city"), data.get("country"))
                    if part
                )
                + "\n",
                style=palette["fg"],
            )
        users = data.get("users")
        pct = data.get("pct")
        population = data.get("population")
        year = data.get("year")
        if users is not None:
            text.append("  global est. ", style=palette["secondary"])
            text.append(
                f"~{users / 1_000_000_000:.2f}B internet users",
                style=f"bold {palette['success']}",
            )
            if pct is not None:
                text.append(f" ({pct:.1f}% of population)", style=palette["fg"])
            if population:
                text.append(
                    f" · population ~{population / 1_000_000_000:.2f}B",
                    style=palette["secondary"],
                )
            if year:
                text.append(f" · World Bank {year}", style=palette["secondary"])
            text.append("\n")
        else:
            text.append(
                "  global est.  World Bank estimate unavailable\n",
                style=palette["warning"],
            )
        text.append(
            "\n  note: this is a passive internet-user estimate, not a device "
            "census. A global nmap scan cannot count every connected computer "
            "(NAT, firewalls, IPv6, offline devices).\n",
            style=palette["secondary"],
        )
        sink.write(text)

    def _wifi_command(self, arg: str, sink: ConsolePane) -> None:
        mode = arg.strip().lower()
        if mode in ("", "toggle"):
            action: Callable[[], tuple[bool, str]] = toggle_wifi
            self._out(sink, "toggling Wi-Fi adapter…", self.palette["secondary"])
        elif mode in ("status", "show", "info"):
            action = wifi_status
        elif mode in ("on", "enable"):
            action = lambda: set_wifi(True)
        elif mode in ("off", "disable"):
            action = lambda: set_wifi(False)
        else:
            self._out(
                sink,
                "usage: wifi [status|on|off|toggle]",
                self.palette["warning"],
            )
            return
        self.run_worker(
            self._wifi_async(action, sink),
            group="wifi",
            exclusive=True,
        )

    async def _wifi_async(
        self,
        action: Callable[[], tuple[bool, str]],
        sink: ConsolePane,
    ) -> None:
        ok, message = await asyncio.to_thread(action)
        self._out(
            sink,
            message or ("done" if ok else "failed"),
            self.palette["success"] if ok else self.palette["error"],
        )
        self.toast(
            message or ("Wi-Fi command complete" if ok else "Wi-Fi command failed"),
            "information" if ok else "error",
            timeout=7,
        )

    def handle_builtin(self, line: str, sink: ConsolePane) -> bool:
        parts = line.split(None, 1)
        head = parts[0].lower()
        arg = parts[1].strip() if len(parts) > 1 else ""
        palette = self.palette

        if head in ("exit", "quit", ":q"):
            self.action_quit_deck()
            return True
        if head in ("help", "?"):
            self.push_screen(HelpModal())
            return True
        if head in ("clear", "cls"):
            sink.clear_log()
            return True
        if head in ("theme", "themes"):
            if not arg:
                self._out(sink, f"theme: {self.theme_key}")
                self._out(
                    sink,
                    "available: " + ", ".join(THEME_ORDER),
                    palette["secondary"],
                )
                return True
            self.apply_theme(arg)
            return True
        if head == "mode":
            if not arg:
                self._out(sink, f"mode: {self.mode}")
                return True
            self.apply_mode(arg)
            return True
        if head in ("host", "windows", "win"):
            self.set_env("host")
            return True
        if head == "distro":
            if not arg:
                names = ", ".join(d.name for d in self.distros) or "none"
                self._out(sink, f"distros: {names}")
                self._out(sink, f"current: {self.env_label()}")
                return True
            if arg.lower() in ("host", "windows", "win"):
                self.set_env("host")
                return True
            distro = resolve_distro(arg, self.distros)
            if distro is None:
                self.toast(f"no WSL distro matches '{arg}'", "error")
                return True
            self.set_env(distro.name)
            return True
        if head == "recon":
            if not arg:
                self.apply_mode("f3")
                self.focus_recon()
                return True
            self._run_recon(arg)
            return True
        if head == "ports":
            self._run_recon(
                f"nmap -sT -Pn --top-ports 100 {arg or '127.0.0.1'}"
            )
            return True
        if head in ("lanmap", "census", "lan"):
            self._lanmap_command(arg, sink)
            return True
        if head == "netscan":
            network, error = self._local_network(arg)
            if network is None:
                self._out(sink, error, palette["error"])
                self.toast(error, "error", timeout=9)
                return True
            self._run_recon(f"nmap -sn {network.with_prefixlen}")
            return True
        if head in ("world", "internet", "global"):
            self._world_command(sink)
            return True
        if head == "scan":
            self._run_recon(
                f"nmap -sT -Pn --top-ports 100 {arg or '127.0.0.1'}"
            )
            return True
        if head == "dns":
            domain = arg or "example.com"
            if self.env_name == "host":
                self._run_recon(
                    f"Resolve-DnsName {domain} | Format-Table -AutoSize"
                )
            else:
                self._run_recon(f"dig +short {domain} A")
            return True
        if head == "http":
            url = arg or "https://example.com"
            tool = "curl.exe" if self.env_name == "host" else "curl"
            self._run_recon(f"{tool} -sS -I {url}")
            return True
        if head == "trace":
            host = arg or "example.com"
            if self.env_name == "host":
                self._run_recon(f"tracert {host}")
            else:
                self._run_recon(f"traceroute {host}")
            return True
        if head == "wifi":
            self._wifi_command(arg, sink)
            return True
        if head in ("ops", "commands", "library"):
            self.action_open_ops()
            return True
        if head in ("scripts", "custom", "myscripts"):
            self.action_open_scripts()
            return True
        if head in ("labdeps", "webdeps"):
            self._install_lab_tools()
            return True
        if head in ("deps",):
            self.check_toolchain(offer=True)
            return True
        if head == "cd":
            if not arg or arg == "~":
                self.cwd = str(HOME) if self.env_name == "host" else "~"
            elif self.env_name == "host":
                target = Path(os.path.expandvars(os.path.expanduser(arg)))
                if not target.is_dir():
                    self.toast(f"not a directory: {target}", "error")
                    return True
                self.cwd = str(target)
            else:
                self.cwd = arg
            self.refresh_prompt()
            self._out(sink, self.cwd, palette["secondary"])
            return True
        if head == "pwd":
            self._out(sink, self.cwd)
            return True
        if head == "ps":
            self._print_processes(sink, arg)
            return True
        if head == "kill":
            try:
                pid = int(arg)
            except ValueError:
                self.toast("usage: kill <pid>", "warning")
                return True
            self.kill_async(pid)
            return True
        if head == "env":
            if not arg or arg.lower() in ("menu", "switch", "select", "envs"):
                self.action_env_menu()
                return True
            if arg.lower() in ("vars", "list", "show", "variables"):
                self.push_screen(EnvModal())
                return True
            if "=" in arg:
                name, _, value = arg.partition("=")
                name = name.strip()
                if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name):
                    self.toast("invalid variable name", "error")
                    return True
                os.environ[name] = value
                self.run_worker(self._persist_env(name, value), group="env")
                self._out(sink, f"{name} set for this session", palette["success"])
            else:
                self._out(sink, f"{arg}={os.environ.get(arg, '(unset)')}")
            return True
        if head == "sysinfo":
            self._print_sysinfo(sink)
            return True
        if head == "metrics":
            self._print_metrics(sink)
            return True
        if head in ("config", "configdir"):
            DATA_DIR.mkdir(parents=True, exist_ok=True)
            open_in_explorer(DATA_DIR)
            return True
        if head == "history":
            for index, entry in enumerate(sink.history_lines(), 1):
                self._out(sink, f"{index:3d}  {entry}")
            return True
        if head == "version":
            self._out(sink, f"{APP_NAME} {APP_VERSION} · textual {textual.__version__}")
            return True
        if head in ("banner", "logo"):
            self.banner()
            return True
        if head == "popup":
            self.toast(arg or "popup", "information", timeout=8)
            return True
        if head == "update":
            self.toast(
                "to update, re-run run.ps1 -Update or the irm one-liner",
                "information",
                timeout=8,
            )
            return True
        return False

    async def _persist_env(self, name: str, value: str) -> None:
        ok, message = await asyncio.to_thread(set_user_env, name, value)
        self.toast(
            f"{name} persisted" if ok else f"cannot persist {name}: {message}",
            "information" if ok else "error",
            timeout=7,
        )

    def _print_processes(self, sink: ConsolePane, needle: str = "") -> None:
        palette = self.palette
        rows = self._proc_cache
        if needle:
            needle = needle.lower()
            rows = [
                row
                for row in rows
                if needle in row["name"].lower() or needle in str(row["pid"])
            ]
        table = Table.grid(padding=(0, 2))
        table.add_column("PID", justify="right")
        table.add_column("NAME")
        table.add_column("CPU", justify="right")
        table.add_column("MEM", justify="right")
        table.add_column("USER", style=palette["secondary"])
        for row in rows[:18]:
            table.add_row(
                str(row["pid"]),
                clip(row["name"], 26),
                f"{row['cpu']:.1f}",
                human_bytes(row["mem"]).replace(" ", ""),
                row["user"],
            )
        sink.write(table)

    def _print_sysinfo(self, sink: ConsolePane) -> None:
        snapshot = self._snapshot
        if snapshot is None:
            self.toast("telemetry not ready yet", "warning")
            return
        palette = self.palette
        used, total, pct = snapshot["ram"]
        gb = 1024 ** 3
        self._out(sink, f"env      {self.env_label()}")
        self._out(sink, f"cpu      {snapshot['cpu']:.1f}% · {snapshot['ncores']} threads")
        self._out(sink, f"ram      {used / gb:.1f}/{total / gb:.1f} GB ({pct:.0f}%)")
        self._out(
            sink,
            f"io       disk R {human_rate(snapshot['diskr'])} "
            f"W {human_rate(snapshot['diskw'])}",
        )
        self._out(
            sink,
            f"net      ↓ {human_rate(snapshot['netd'])} ↑ {human_rate(snapshot['netu'])}",
        )
        self._out(sink, f"lan      {snapshot['lan'] or '—'}")
        self._out(sink, f"wan      {self.public_ip}", palette["secondary"])
        self._out(sink, f"uptime   {fmt_uptime(snapshot['uptime'])}")

    def _print_metrics(self, sink: ConsolePane) -> None:
        proc = psutil.Process()
        try:
            rss = proc.memory_info().rss / (1024 ** 2)
            threads = proc.num_threads()
        except Exception:
            rss = 0.0
            threads = 0
        uptime = time.time() - self._started
        self._out(
            sink,
            f"rss {rss:.1f} MB · threads {threads} · children {len(proc.children(recursive=True))}",
        )
        self._out(
            sink,
            f"python {sys.version.split()[0]} · textual {textual.__version__} "
            f"· psutil {psutil.__version__}",
        )
        self._out(
            sink,
            f"uptime {uptime:.0f}s · mode {self.mode} · theme {self.theme_key} "
            f"· env {self.env_name}",
        )

    # -- toolchain -------------------------------------------------------- #

    def check_toolchain(self, offer: bool = True) -> None:
        if self.env_name == "host":
            statuses = {
                tool: bool(shutil.which(tool)) for tool in HOST_TOOLS
            }
            self.tool_status["host"] = statuses
            self._render_snapshot()
            missing = [tool for tool, ok in statuses.items() if not ok]
            if offer:
                if missing:
                    self.toast("missing host tools: " + ", ".join(missing), "warning")
                else:
                    self.toast("host toolchain complete")
            return
        self.run_worker(
            self._check_wsl_tools(offer),
            group="deps",
            exclusive=True,
            exit_on_error=False,
        )

    async def _check_wsl_tools(self, offer: bool) -> None:
        distro = self.env_name
        palette = self.palette
        self._out(
            self.shell_pane,
            f"scanning {distro} toolchain…",
            palette["secondary"],
        )
        script = (
            "for t in " + " ".join(TOOLS) + "; do "
            'command -v "$t" >/dev/null 2>&1 && echo "OK $t" || echo "MISS $t"; '
            "done"
        )
        argv = [
            wsl_exe() or "wsl.exe",
            "-d",
            distro,
            "--",
            "bash",
            "-lc",
            script,
        ]
        try:
            proc = await asyncio.create_subprocess_exec(
                *argv,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
                env={**os.environ, "WSL_UTF8": "1"},
            )
            self.procs.add(proc)
            try:
                output, _ = await asyncio.wait_for(proc.communicate(), timeout=25)
            finally:
                self.procs.discard(proc)
        except asyncio.TimeoutError:
            try:
                proc.kill()
            except Exception:
                pass
            self.toast(f"toolchain scan timed out for {distro}", "error")
            return
        except Exception as exc:
            self.toast(f"toolchain scan failed: {exc}", "error")
            return
        statuses: dict[str, bool] = {}
        for line in (output or b"").decode("utf-8", "replace").splitlines():
            if line.startswith("OK "):
                statuses[line[3:].strip()] = True
            elif line.startswith("MISS "):
                statuses[line[5:].strip()] = False
        if not statuses:
            self._out(self.shell_pane, "no tool data returned", palette["warning"])
            return
        self.tool_status[distro] = statuses
        self._render_snapshot()
        missing = [tool for tool in TOOLS if statuses.get(tool) is False]
        if missing:
            self._out(
                self.shell_pane,
                "missing: " + ", ".join(missing),
                palette["warning"],
            )
            self.toast(f"{len(missing)} tools missing in {distro}", "warning")
            if offer and self.env_name == distro:
                self.push_screen(
                    ConfirmModal(
                        "Install missing tools?",
                        f"wsl -d {distro} -u root apt-get install -y "
                        + " ".join(TOOL_PACKAGES),
                    ),
                    lambda ok: self._install_tools(distro) if ok else None,
                )
        else:
            self._out(self.shell_pane, "toolchain complete ✓", palette["success"])
            self.toast(f"{distro} toolchain is complete")

    def _install_tools(self, distro: str) -> None:
        command = (
            "export DEBIAN_FRONTEND=noninteractive; "
            "apt-get update -y && apt-get install -y "
            + " ".join(TOOL_PACKAGES)
        )
        argv = [
            wsl_exe() or "wsl.exe",
            "-d",
            distro,
            "-u",
            "root",
            "--",
            "bash",
            "-lc",
            command,
        ]
        self._out(
            self.shell_pane,
            f"installing tools in {distro} (root)…",
            self.palette["secondary"],
        )
        self._stream_args(argv, command, self.shell_pane, f"wsl:{distro} (root)")

    def _install_lab_tools(self) -> None:
        if self.env_name == "host":
            self.toast(
                "labdeps installs Linux web-assessment tools inside WSL; "
                "switch environment with Ctrl+K",
                "warning",
                timeout=8,
            )
            return
        self.push_screen(
            ConfirmModal(
                "Install optional web assessment tools?",
                "nikto, whatweb, gobuster, ffuf, dirb in "
                f"{self.env_name}. Authorized testing only.",
            ),
            lambda ok: self._do_lab_install() if ok else None,
        )

    def _do_lab_install(self) -> None:
        distro = self.env_name
        command = (
            "export DEBIAN_FRONTEND=noninteractive; "
            "apt-get update -y; "
            'for p in nikto whatweb gobuster ffuf dirb wpscan; do '
            'apt-get install -y "$p" || true; done'
        )
        argv = [
            wsl_exe() or "wsl.exe",
            "-d",
            distro,
            "-u",
            "root",
            "--",
            "bash",
            "-lc",
            command,
        ]
        self._out(
            self.shell_pane,
            f"installing optional lab tools in {distro} (root)…",
            self.palette["secondary"],
        )
        self._stream_args(argv, command, self.shell_pane, f"wsl:{distro} (root)")

    # -- quick controls --------------------------------------------------- #

    def quick_action(self, key: str) -> None:
        if key == "ops":
            self.action_open_ops()
        elif key == "scripts":
            self.action_open_scripts()
        elif key == "env":
            self.push_screen(EnvModal())
        elif key == "tools":
            self.check_toolchain(offer=True)
        elif key == "config":
            DATA_DIR.mkdir(parents=True, exist_ok=True)
            open_in_explorer(DATA_DIR)
        else:
            self.run_worker(self._quick_async(key), group="quick", exclusive=True)

    async def _quick_async(self, key: str) -> None:
        actions: dict[str, Callable[[], tuple[bool, str]]] = {
            "wifi": toggle_wifi,
            "bluetooth": toggle_bluetooth,
            "vol_up": lambda: volume_key("up"),
            "vol_down": lambda: volume_key("down"),
            "vol_mute": lambda: volume_key("mute"),
            "power_high": lambda: set_power_plan("high"),
            "power_saver": lambda: set_power_plan("saver"),
        }
        action = actions.get(key)
        if action is None:
            return
        ok, message = await asyncio.to_thread(action)
        self.toast(message or ("done" if ok else "failed"), "information" if ok else "error", timeout=7)

    # -- actions ---------------------------------------------------------- #

    def action_quit_deck(self) -> None:
        self._terminate_all()
        self.exit(0)

    def action_interrupt(self) -> None:
        active = [proc for proc in self.procs if proc.returncode is None]
        if not active:
            self.toast("nothing is running", "warning")
            return
        for proc in active:
            self._interrupted.add(proc)
            self._kill_process_now(proc)
        self.toast(f"interrupted {len(active)} process(es)", "warning")

    def action_mode_f1(self) -> None:
        self.apply_mode("f1")

    def action_mode_f2(self) -> None:
        self.apply_mode("f2")

    def action_mode_f3(self) -> None:
        self.apply_mode("f3")

    def action_show_help(self) -> None:
        self.push_screen(HelpModal())

    def action_env_menu(self) -> None:
        self.push_screen(
            DistroScreen(self.distros, self.env_name, dict(self.palette)),
            self._env_menu_done,
        )

    def _env_menu_done(self, result: Optional[str]) -> None:
        if result and result != "__install__":
            self.set_env(result)

    def action_open_ops(self) -> None:
        if isinstance(self.screen, OpsModal):
            return
        self.push_screen(
            OpsModal(self.env_name, dict(self.palette)),
            self._ops_done,
        )

    def action_open_scripts(self) -> None:
        if isinstance(self.screen, (ScriptsModal, ScriptEditorModal)):
            return
        self.push_screen(
            ScriptsModal(self.env_name, dict(self.palette)),
            self._ops_done,
        )

    def _ops_done(self, selection: Optional[OpSelection]) -> None:
        if selection is None:
            return
        if selection.active:
            self.push_screen(
                ConfirmModal(
                    "Authorized security testing?",
                    "Run this only against systems and networks you own or "
                    "have explicit written permission to test. Continue?",
                ),
                lambda ok: self._prepare_op(selection) if ok else None,
            )
            return
        self._prepare_op(selection)

    def _prepare_op(self, selection: OpSelection) -> None:
        command = selection.command.replace("{lan}", self._default_subnet())
        if "{target}" in command:
            default = selection.target_default

            def finish(value: Optional[str]) -> None:
                if value is None:
                    return
                target = value.strip() or default
                self._execute_op(
                    selection, command.replace("{target}", target)
                )

            self.push_screen(
                PromptModal("Target host or IP", default),
                finish,
            )
            return
        self._execute_op(selection, command)

    def _execute_op(self, selection: OpSelection, command: str) -> None:
        if selection.action == "insert":
            if selection.channel == "recon":
                self.apply_mode("f3", focus=False)
                self.recon_pane.set_command(command)
            else:
                self.shell_pane.set_command(command)
                self.focus_shell()
            self.toast("command inserted · edit and press Enter")
            return
        if selection.channel == "recon":
            self._run_recon(command)
        else:
            self.shell_pane.submit_text(command)

    def action_cycle_theme(self) -> None:
        index = THEME_ORDER.index(self.theme_key)
        self.apply_theme(THEME_ORDER[(index + 1) % len(THEME_ORDER)])

    def action_focus_procs(self) -> None:
        if self.mode != "f1":
            self.apply_mode("f1", announce=False, focus=False)
        if self.size.width < 122:
            self.toast("widen the terminal to show the process table", "warning")
            return
        try:
            self.query_one("#procsearch", Input).focus()
        except Exception:
            pass

    def action_clear_console(self) -> None:
        try:
            focused = self.focused
            if isinstance(focused, ShellInput) and focused.id == "reconin":
                self.recon_pane.clear_log()
            else:
                self.shell_pane.clear_log()
        except Exception:
            pass

    def action_recon_ports(self) -> None:
        self.apply_mode("f3", focus=False)
        self.recon_pane.set_command("nmap -sT -Pn --top-ports 100 127.0.0.1")

    def action_recon_dns(self) -> None:
        self.apply_mode("f3", focus=False)
        self.recon_pane.set_command("dig +short example.com A")

    def action_recon_sweep(self) -> None:
        self.apply_mode("f3", focus=False)
        self.recon_pane.set_command(f"nmap -sn {self._default_subnet()}")

    # -- chrome ----------------------------------------------------------- #

    def banner(self) -> None:
        palette = self.palette
        text = Text()
        text.append("  ▚ ", style=palette["accent"])
        text.append(f"{APP_NAME} {APP_VERSION}\n", style=f"bold {palette['primary']}")
        text.append("  ", style="")
        text.append(self.env_label(), style=palette["accent"])
        text.append("  ·  ", style=palette["secondary"])
        text.append("Ctrl+T", style=palette["primary"])
        text.append(" theme  ", style=palette["secondary"])
        text.append("Ctrl+K", style=palette["primary"])
        text.append(" env  ", style=palette["secondary"])
        text.append("F1", style=palette["primary"])
        text.append(" deck  ", style=palette["secondary"])
        text.append("F2", style=palette["primary"])
        text.append(" terminal  ", style=palette["secondary"])
        text.append("F3", style=palette["primary"])
        text.append(" recon\n", style=palette["secondary"])
        text.append("  type ", style=palette["secondary"])
        text.append("help", style=palette["accent"])
        text.append(" for commands · ", style=palette["secondary"])
        text.append("deps", style=palette["accent"])
        text.append(" to verify tools · ", style=palette["secondary"])
        text.append("exit", style=palette["accent"])
        text.append(" to close\n", style=palette["secondary"])
        try:
            self.shell_pane.write(text)
        except Exception:
            pass

    def on_unmount(self) -> None:
        try:
            self.config.theme = self.theme_key
            self.config.env = self.env_name
            self.config.mode = self.mode
            self.config.save()
        except Exception:
            pass
        self._terminate_all()
        try:
            self.shell_pane.clear_log()
        except Exception:
            pass


# === MAIN ===


def restore_console() -> None:
    """Best-effort restoration of the Windows console after the alt-screen."""
    try:
        if IS_WINDOWS:
            import ctypes

            kernel32 = ctypes.windll.kernel32
            handle = kernel32.GetStdHandle(-11)
            mode = ctypes.c_uint32()
            if kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
                kernel32.SetConsoleMode(handle, mode.value | 0x0004)
    except Exception:
        pass
    try:
        sys.stdout.write("\x1b[0m\x1b[?25h")
        sys.stdout.flush()
    except Exception:
        pass


def doctor() -> int:
    from importlib.metadata import PackageNotFoundError, version

    def pkg(name: str) -> str:
        try:
            return version(name)
        except PackageNotFoundError:
            return "missing"

    print(f"{APP_NAME} doctor")
    print(f"  version      {APP_VERSION}")
    print(f"  python       {sys.version.split()[0]}  ({sys.executable})")
    print(f"  platform     {sys.platform}")
    print(f"  textual      {pkg('textual')}")
    print(f"  rich         {pkg('rich')}")
    print(f"  psutil       {pkg('psutil')}")
    size = shutil.get_terminal_size((120, 40))
    print(f"  terminal     {size.columns}x{size.lines}")
    print(f"  data dir     {DATA_DIR}")
    print(f"  config       {CONFIG_PATH}")
    print(f"  config file  {'present' if CONFIG_PATH.exists() else 'absent'}")
    try:
        rss = psutil.Process().memory_info().rss / (1024 ** 2)
        print(f"  rss          {rss:.1f} MB")
    except Exception:
        pass
    print("")
    print("WSL")
    exe = wsl_exe()
    print(f"  wsl.exe      {exe or 'not found'}")
    distros = scan_wsl()
    if distros:
        for distro in distros:
            print(
                f"  distro       {distro.name}  {distro.tag}  {distro.state}"
                + ("  (default)" if distro.default else "")
            )
    else:
        print("  distro       none detected")
        print("  hint         elevated: wsl --install -d Ubuntu")
        print("               then:     wsl --set-version Ubuntu 1")
    print("")
    print("Host tools")
    for tool in HOST_TOOLS:
        print(f"  {tool:<12} {'yes' if shutil.which(tool) else 'no'}")
    print("")
    print("ctrl+q quits the deck; 'exit' does the same from the shell prompt.")
    return 0


async def selftest() -> int:
    """Headless smoke test used by CI and by run.ps1 -SelfTest."""
    import tempfile

    global SCRIPTS_DIR

    os.environ["CYBERDECK_NO_CONFIG"] = "1"
    app = CyberDeckApp(
        env_name="host",
        theme_key="matrix",
        distros=[],
        show_selector=False,
        mode="f1",
        wan=False,
    )
    sample = Path(tempfile.gettempdir()) / "cyberdeck-selftest.py"
    sample.write_text("import os\nprint('deck')\n", encoding="utf-8")
    async with app.run_test(size=(140, 45)) as pilot:
        await pilot.pause()
        assert app.query_one("#shellout", RichLog)
        assert app.query_one("#sysinfo", Static)
        assert app.query_one("#netinfo", Static)
        for mode in ("f2", "f3", "f1"):
            app.apply_mode(mode)
            await pilot.pause()
        for key in THEME_ORDER:
            app.apply_theme(key)
            await pilot.pause()
        app.apply_theme("matrix")
        app.query_one(FilePanel).preview(sample)
        await pilot.pause()
        app.query_one(TerminalPane).submit_text("theme cyberpunk")
        await pilot.pause()
        app.query_one(TerminalPane).submit_text("mode f1")
        await pilot.pause()
        app.push_screen(HelpModal())
        await pilot.pause()
        app.pop_screen()
        await pilot.pause()
        app.push_screen(PromptModal("selftest", "value"))
        await pilot.pause()
        app.pop_screen()
        await pilot.pause()
        app.push_screen(
            DistroScreen(
                [Distro("kali-linux", "Running", 1, True)],
                "host",
                app.palette,
            )
        )
        await pilot.pause()
        app.pop_screen()
        await pilot.pause()
        app.action_env_menu()
        await pilot.pause()
        assert isinstance(app.screen, DistroScreen)
        app.pop_screen()
        await pilot.pause()
        await pilot.press("f4")
        await pilot.pause()
        assert isinstance(app.screen, OpsModal)
        ops = app.screen
        ops.query_one("#opsfilter", Input).value = "whois"
        await pilot.pause()
        assert any("WHOIS" in entry.title.upper() for entry in ops.entries)
        app.pop_screen()
        await pilot.pause()
        app._ops_done(
            OpSelection("insert", "echo ops-insert", "shell", "127.0.0.1")
        )
        await pilot.pause()
        assert app.query_one("#shellin", ShellInput).value == "echo ops-insert"
        app.query_one("#shellin", ShellInput).value = ""
        wsl_ops = OpsModal("kali-linux", app.palette)
        assert all(entry.platform != "host" for entry in wsl_ops.all_entries)
        app._ops_done(
            OpSelection("run", "echo {target}", "shell", "127.0.0.1")
        )
        await pilot.pause()
        assert isinstance(app.screen, PromptModal)
        app.pop_screen()
        await pilot.pause()
        app._ops_done(
            OpSelection("run", "echo active", "shell", "127.0.0.1", True)
        )
        await pilot.pause()
        assert isinstance(app.screen, ConfirmModal)
        app.pop_screen()
        await pilot.pause()

        original_scripts = SCRIPTS_DIR
        script_root = Path(
            tempfile.mkdtemp(prefix="cyberdeck-selftest-scripts-")
        )
        SCRIPTS_DIR = script_root
        try:
            await pilot.press("ctrl+g")
            await pilot.pause()
            assert isinstance(app.screen, ScriptsModal)
            await pilot.press("a")
            await pilot.pause()
            assert isinstance(app.screen, ScriptEditorModal)
            editor = app.screen
            editor.query_one("#scriptname", Input).value = "selftest-script"
            editor.query_one("#scriptbody", TextArea).text = (
                'Write-Output "script-ok"'
            )
            editor.action_save()
            await pilot.pause()
            await asyncio.sleep(0.4)
            assert any(
                item.name == "selftest-script"
                for item in list_custom_scripts("host")
            )
            app.pop_screen()
            await pilot.pause()
            app.action_open_ops()
            await pilot.pause()
            assert isinstance(app.screen, OpsModal)
            await pilot.press("ctrl+g")
            await asyncio.sleep(0.4)
            assert isinstance(app.screen, ScriptsModal)
            app.pop_screen()
            await pilot.pause()
        finally:
            SCRIPTS_DIR = original_scripts
            shutil.rmtree(script_root, ignore_errors=True)
        assert app._default_subnet().endswith("/24")
        assert app._local_network("192.168.1.0/24")[0] is not None
        assert app._local_network("8.8.8.0/24")[0] is None
        assert app._local_network("10.0.0.0/8")[0] is None
        sample_nmap = (
            "Nmap scan report for router (192.168.1.1)\n"
            "Host is up.\n"
            "MAC Address: AA:BB:CC:DD:EE:FF (Test Vendor)\n"
            "Nmap scan report for 192.168.1.42\n"
            "Host is up.\n"
        )
        parsed = parse_nmap_ping(sample_nmap)
        assert len(parsed) == 2, parsed
        assert parsed[0]["host"] == "router" and parsed[0]["vendor"] == "Test Vendor"
        assert parse_args(["--distro", "host"]).distro == "host"
        app.action_recon_ports()
        await pilot.pause()
        assert app.query_one("#reconin", ShellInput).value.startswith("nmap")
        app.apply_mode("f1")
        await pilot.pause()
        app.query_one(FilePanel).preview(sample)
        await pilot.pause()
        app.query_one(TerminalPane).submit_text("echo cyberdeck-selftest")
        await asyncio.sleep(2.5)
        shell_text = "\n".join(
            strip.text
            for strip in app.query_one("#shellout", RichLog).lines
        )
        assert "cyberdeck-selftest" in shell_text, shell_text
        assert "done" in shell_text, shell_text
        wsl_argv, wsl_label = build_command("echo hi", "kali-linux", "~")
        assert wsl_label == "wsl:kali-linux", wsl_label
        assert "kali-linux" in wsl_argv and wsl_argv[-1] == "echo hi", wsl_argv
        assert resolve_distro("kali", [Distro("kali-linux", "Running", 1)]) is not None
        assert resolve_distro("nope", [Distro("kali-linux", "Running", 1)]) is None
        assert kill_pid(os.getpid())[0] is False
        app.distros = [Distro("kali-linux", "Running", 1)]
        app.set_env("kali-linux", announce=False, save=False, check=False)
        assert app.env_name == "kali-linux"
        app.set_env("host", announce=False, save=False, check=False)
        assert app.env_name == "host"
        app.apply_theme("matrix")
    try:
        sample.unlink()
    except OSError:
        pass
    print(
        f"selftest ok · textual {textual.__version__} · "
        f"psutil {psutil.__version__} · python {sys.version.split()[0]}"
    )
    return 0


def parse_args(argv: Optional[list[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="cyberdeck",
        description="Terminal command center for Windows, WSL and the local host.",
    )
    group = parser.add_mutually_exclusive_group()
    group.add_argument(
        "--distro",
        metavar="NAME",
        help="start in a WSL distro (kali, ubuntu, host or an exact distro name)",
    )
    group.add_argument(
        "--host", action="store_true", help="start in the Windows host environment"
    )
    parser.add_argument(
        "--theme", choices=list(THEME_ORDER), help="initial theme"
    )
    parser.add_argument(
        "--mode", choices=["f1", "f2", "f3"], help="initial layout"
    )
    parser.add_argument(
        "--no-selector",
        action="store_true",
        help="skip the environment selector and use the saved environment",
    )
    parser.add_argument(
        "--no-wan",
        action="store_true",
        help="do not look up the public IP address",
    )
    parser.add_argument(
        "--reset", action="store_true", help="delete the saved configuration first"
    )
    parser.add_argument(
        "--doctor", action="store_true", help="print environment diagnostics and exit"
    )
    parser.add_argument(
        "--selftest", action="store_true", help="run a headless UI smoke test and exit"
    )
    parser.add_argument(
        "--version", action="version", version=f"{APP_NAME} {APP_VERSION}"
    )
    return parser.parse_args(argv)


def main(argv: Optional[list[str]] = None) -> int:
    args = parse_args(argv)
    if args.reset:
        try:
            CONFIG_PATH.unlink(missing_ok=True)
        except Exception:
            pass
    if args.doctor:
        return doctor()
    if args.selftest:
        try:
            return asyncio.run(selftest())
        except Exception:
            traceback.print_exc()
            return 1

    config = Config.load()
    theme_key = args.theme or config.theme
    mode = args.mode or config.mode
    warning = ""

    distro_host = bool(
        args.distro
        and args.distro.strip().lower() in ("host", "windows", "win")
    )
    distros = [] if (args.host or distro_host) else scan_wsl()
    show_selector = False
    if args.host:
        env_name = "host"
    elif args.distro:
        if args.distro.strip().lower() in ("host", "windows", "win"):
            env_name = "host"
        else:
            distro = resolve_distro(args.distro, distros)
            if distro is None:
                env_name = "host"
                warning = (
                    f"No WSL distro matches '{args.distro}'. "
                    "Run doctor or install one with: wsl --install -d Ubuntu"
                )
            else:
                env_name = distro.name
    elif args.no_selector or not config.selector:
        saved = config.env
        if saved == "host" or any(d.name == saved for d in distros):
            env_name = saved
        else:
            env_name = "host"
    else:
        env_name = config.env
        show_selector = True

    app = CyberDeckApp(
        env_name=env_name,
        theme_key=theme_key,
        distros=distros,
        show_selector=show_selector,
        mode=mode,
        wan=config.wan and not args.no_wan,
        startup_warning=warning,
    )
    try:
        app.run()
        return 0
    except KeyboardInterrupt:
        return 130
    except Exception:
        try:
            DATA_DIR.mkdir(parents=True, exist_ok=True)
            CRASH_LOG.write_text(traceback.format_exc(), encoding="utf-8")
        except Exception:
            pass
        traceback.print_exc()
        print(f"\n{APP_NAME} crashed. Details: {CRASH_LOG}")
        return 1
    finally:
        restore_console()


if __name__ == "__main__":
    raise SystemExit(main())



