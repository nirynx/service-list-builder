<div align="center">

# ⚡ service-list-builder v2.0

**Strip Windows down to the bare metal without losing your mind.**

[![License: GPL v3](https://img.shields.io/badge/License-GPLv3-blue.svg)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-3776AB.svg?logo=python&logoColor=white)](https://www.python.org/)
[![Platform: Windows 10/11](https://img.shields.io/badge/Windows-10%20%7C%2011-0078D6.svg?logo=windows&logoColor=white)](#)
[![Zero Dependencies](https://img.shields.io/badge/Dependencies-Zero-34d399.svg)](#)

*An upgraded, INI-driven fork of [valleyofdoom/service-list-builder](https://github.com/valleyofdoom/service-list-builder).*

</div>

---

Windows ships with hundreds of background services, telemetry tasks, ETW loggers, and split `svchost.exe` processes chewing through RAM and CPU cycles. **service-list-builder v2.0** keeps the exact `.ini` whitelist/blacklist workflow from the original tool, wraps it in a clean dark-mode desktop UI, adds aggressive process-cutting options, and protects your setup with an automatic baseline backup so you can always roll back.

> **Heads up:** Disabling core Windows services can break features or prevent booting if you get too trigger-happy. Keep a Windows recovery USB around, and never blindly run someone else's aggressive config without checking what you actually use.

---

## What's inside

| Feature | How it helps |
| :--- | :--- |
| **Dark Desktop UI** | Browse every service and kernel driver, filter by running/3rd-party, and toggle `Keep` or `Disable` without guessing registry paths. |
| **100% INI-Driven** | Load, edit, and export `lists.ini` directly. Includes [`student_minimal.ini`](student_minimal.ini) targeting ~45–65 Task Manager processes while keeping Wi-Fi, Eduroam, audio, webcam, Bluetooth, and printing alive. |
| **Aggressive Stripping** | Supports `[disabled_drivers]`, `[ifeo_block]`, `[disabled_tasks]`, `[disabled_autologgers]`, `[rename_binaries]`, and `svchost_merge` (`SvcHostSplitThresholdInKB`). |
| **Immutable Baseline** | Saves your stock Windows state to `backups/baseline_snapshot.json` before touching anything, so rebuilding scripts never overwrites your restore point. |
| **Self-Elevating Scripts** | Generated `.bat` files auto-elevate via `NSudoLG.exe` (`TrustedInstaller`), scrub `LowerFilters`/`UpperFilters`, and prompt cleanly before rebooting. |
| **Zero Dependencies** | Runs natively on Python 3.10+ (`ctypes`, `winreg`, `tkinter`). No `pywin32` install headaches. |

---

## Quick Tutorial

1. **Launch the app** by double-clicking `Launch-ServiceListBuilder.bat` (it asks for Administrator rights automatically), or run `python service_list_builder\main.py` in a terminal.
2. **Load a config** by clicking **Import INI** in the top right. Pick `service_list_builder\lists.ini` to start from scratch, or try `student_minimal.ini` for a daily-driver laptop setup.
3. **Review your hardware** in the **Services** tab. Switch the filter dropdown to **3rd-Party** and double-click any OEM, GPU, audio, or touchpad service you want to keep (`Space` or `Enter` toggles too).
4. **Tweak aggressive extras (optional)** under the **Advanced & Extras** tab to toggle `Merge svchost.exe`, privacy tweaks, IFEO EXE blocks, or scheduled tasks.
5. **Generate & apply** by clicking **Generate Scripts** in the bottom right. Your `Services-Disable.bat`, `Services-Enable.bat`, and `Services-Restore-Baseline.bat` scripts are built into a timestamped folder inside `build/` alongside `NSudoLG.exe`. Run `Services-Disable.bat` (or use **Apply / Restore ▾ → Run Disable Script Now**) and reboot.

<details>
<summary><b>Prefer the command line?</b></summary>

```bat
:: Build scripts from an INI file and auto-fix missing dependencies
python service_list_builder\main.py --config student_minimal.ini --auto-resolve

:: Build and apply immediately (requires Administrator)
python service_list_builder\main.py --config student_minimal.ini --auto-resolve --apply

:: Restore your original Windows baseline
python service_list_builder\main.py --restore-baseline --apply

:: Inspect a service's full dependency tree
python service_list_builder\main.py --get-dependencies WlanSvc --kernel-mode
```

</details>

---

## Offline Recovery (WinRE)

If Windows refuses to boot after an aggressive strip, boot into **Windows Recovery Environment (WinRE)** and open Command Prompt. Open `Services-Restore-Baseline.bat` in Notepad, change `DRIVE_LETTER=C` to whichever drive letter holds your Windows install if it isn't `C:`, save, and run the script directly. It loads the offline `SYSTEM` and `SOFTWARE` hives, restores every service and driver, unloads the hives cleanly, and gets you back to the desktop.

---

## Credits & License

Huge credit to **[valleyofdoom](https://github.com/valleyofdoom)** for creating the original **[service-list-builder](https://github.com/valleyofdoom/service-list-builder)** and the `lists.ini` whitelist + `NSudo` + offline WinRE methodology that made this project possible. Also credit to **[M2Team](https://github.com/M2Team/NSudo)** for `NSudoLG.exe`.

Licensed under the **GNU General Public License v3.0** — see [LICENSE](LICENSE) for details.
