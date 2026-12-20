"""Optional Windows managers for ncodex. Standard-library only; no privileged actions."""
from __future__ import annotations

import concurrent.futures
import json
import os
import platform
import re
import shutil
import subprocess
import time
import uuid
from datetime import datetime
from pathlib import Path

MAX_OUTPUT = 24000
MAX_TIMEOUT = 120
SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "__pycache__", "bin", "obj", "dist", "build", ".next", "target"}


def _json(value):
    return json.dumps(value, ensure_ascii=False, indent=2, default=str)[:MAX_OUTPUT]


def _run(argv, cwd=None, timeout=25):
    try:
        p = subprocess.run(argv, cwd=str(cwd) if cwd else None, capture_output=True,
                           text=True, encoding="utf-8", errors="replace",
                           timeout=min(max(int(timeout), 1), MAX_TIMEOUT),
                           stdin=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return {"exit_code": p.returncode, "stdout": (p.stdout or "")[-60000:],
                "stderr": (p.stderr or "")[-10000:]}
    except subprocess.TimeoutExpired:
        return {"exit_code": None, "error": f"Команда превысила лимит {timeout} секунд"}
    except OSError as e:
        return {"exit_code": None, "error": f"{type(e).__name__}: {e}"}


def _ps(script, timeout=25):
    exe = shutil.which("pwsh") or shutil.which("powershell") or "powershell.exe"
    encoded = __import__("base64").b64encode(script.encode("utf-16-le")).decode("ascii")
    return _run([exe, "-NoLogo", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                 "-EncodedCommand", encoded], timeout=timeout)


def _ps_json(script, timeout=25):
    wrapped = ("$ErrorActionPreference='Stop'; $ProgressPreference='SilentlyContinue'; "
               "[Console]::OutputEncoding=New-Object System.Text.UTF8Encoding($false); "
               "$__ncodexResult = & { " + script + " }; "
               "if ($null -eq $__ncodexResult) { 'null' } else { ConvertTo-Json -InputObject $__ncodexResult -Depth 7 -Compress }")
    r = _ps(wrapped, timeout)
    if r.get("exit_code") != 0:
        return {"error": r.get("stderr") or r.get("error") or "PowerShell завершился с ошибкой"}
    raw = r.get("stdout", "").strip()
    try:
        return json.loads(raw) if raw else None
    except ValueError:
        return {"raw": raw[-8000:]}


def _path(value, roots):
    if not value:
        raise ValueError("Не указан путь")
    p = Path(os.path.expandvars(os.path.expanduser(str(value)))).resolve()
    allowed = []
    for root in roots or []:
        try:
            allowed.append(Path(os.path.expandvars(os.path.expanduser(str(root)))).resolve())
        except (OSError, ValueError):
            pass
    if allowed and not any(os.path.commonpath([str(p), str(r)]).casefold() == str(r).casefold()
                            for r in allowed if _same_drive(p, r)):
        raise ValueError(f"Путь вне разрешённых рабочих папок: {p}")
    if not p.exists():
        raise ValueError(f"Путь не существует: {p}")
    return p


def _same_drive(a, b):
    try:
        return os.path.splitdrive(str(a))[0].casefold() == os.path.splitdrive(str(b))[0].casefold()
    except Exception:
        return False


def _state_file(state_dir, name):
    p = Path(state_dir) / name
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


def _load_json(path, default):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return default


def _save_json(path, value):
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, p)


def system_manager(args):
    action = str(args.get("action", "overview")).lower()
    if action not in {"overview", "cpu", "memory", "gpu", "disks", "network", "drivers", "temperatures"}:
        raise ValueError("Действие: overview, cpu, memory, gpu, disks, network, drivers, temperatures")
    queries = {
        "cpu": "Get-CimInstance Win32_Processor | Select-Object Name,Manufacturer,NumberOfCores,NumberOfLogicalProcessors,MaxClockSpeed,LoadPercentage",
        "memory": "$os=Get-CimInstance Win32_OperatingSystem; [pscustomobject]@{TotalGB=[math]::Round($os.TotalVisibleMemorySize/1MB,2);FreeGB=[math]::Round($os.FreePhysicalMemory/1MB,2);UsedPercent=[math]::Round(100-($os.FreePhysicalMemory/$os.TotalVisibleMemorySize*100),1);PhysicalModules=@(Get-CimInstance Win32_PhysicalMemory | Select-Object Manufacturer,PartNumber,Capacity,Speed)}",
        "gpu": "Get-CimInstance Win32_VideoController | Select-Object Name,AdapterRAM,DriverVersion,DriverDate,VideoModeDescription",
        "disks": "Get-CimInstance Win32_LogicalDisk -Filter 'DriveType=3' | Select-Object DeviceID,VolumeName,FileSystem,@{n='SizeGB';e={[math]::Round($_.Size/1GB,1)}},@{n='FreeGB';e={[math]::Round($_.FreeSpace/1GB,1)}},@{n='FreePercent';e={if($_.Size){[math]::Round($_.FreeSpace/$_.Size*100,1)}else{0}}}",
        "network": "Get-NetAdapter -ErrorAction SilentlyContinue | Select-Object Name,InterfaceDescription,Status,LinkSpeed,MacAddress, ifIndex",
        "drivers": "Get-CimInstance Win32_PnPSignedDriver | Select-Object DeviceName,DriverVersion,DriverDate,Manufacturer,DeviceClass | Sort-Object DeviceClass,DeviceName | Select-Object -First 100",
        "temperatures": "try { Get-CimInstance -Namespace root/wmi -ClassName MSAcpi_ThermalZoneTemperature -ErrorAction Stop | Select-Object InstanceName,@{n='Celsius';e={[math]::Round($_.CurrentTemperature/10-273.15,1)}} } catch { [pscustomobject]@{available=$false;reason='ACPI thermal sensors are not exposed by this PC/driver'} }",
    }
    if action == "overview":
        batch = (
            "[pscustomobject]@{"
            "computer=(Get-CimInstance Win32_ComputerSystem | Select-Object Name,Manufacturer,Model,SystemType,TotalPhysicalMemory);"
            "os=(Get-CimInstance Win32_OperatingSystem | Select-Object Caption,Version,BuildNumber,OSArchitecture,LastBootUpTime);"
            f"cpu=({queries['cpu']});"
            f"gpu=({queries['gpu']});"
            f"memory=(& {{ {queries['memory']} }});"
            f"disks=@({queries['disks']});"
            f"network_adapters=@({queries['network']});"
            f"temperatures=(& {{ {queries['temperatures']} }})"
            "}"
        )
        result = _ps_json(batch, timeout=30)
        if isinstance(result, dict):
            result["collected_at"] = datetime.now().astimezone().isoformat(timespec="seconds")
    else:
        result = {"action": action, "data": _ps_json(queries[action])}
    return _json(result)


def software_manager(args):
    action = str(args.get("action", "list")).lower()
    query = str(args.get("query", "")).strip()
    package_id = str(args.get("package_id", "")).strip()
    confirm = bool(args.get("confirm", False))
    winget = shutil.which("winget")
    if action == "list":
        limit = min(max(int(args.get("limit", 70)), 1), 150)
        result = _ps_json(r"""
$paths=@('HKLM:\Software\Microsoft\Windows\CurrentVersion\Uninstall\*','HKLM:\Software\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall\*','HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\*')
Get-ItemProperty $paths -ErrorAction SilentlyContinue | Where-Object DisplayName | Select-Object DisplayName,DisplayVersion,Publisher,InstallDate,InstallLocation | Sort-Object DisplayName | Select-Object -First LIMIT_PLACEHOLDER
""".replace("LIMIT_PLACEHOLDER", str(limit)), 40)
        return _json({"installed_programs": result, "winget_available": bool(winget),
                      "tip": "Для поиска каталога winget используй action=search."})
    if action == "search":
        if not winget:
            return _json({"error": "winget не найден. Установи App Installer из Microsoft Store."})
        if not query:
            raise ValueError("Для search укажи query")
        return _json(_run([winget, "search", query, "--accept-source-agreements"], timeout=45))
    if action not in {"install", "update", "update_all", "uninstall"}:
        raise ValueError("Действие: list, search, install, update, update_all, uninstall")
    if action != "update_all" and not package_id:
        raise ValueError("Для операции укажи точный package_id из winget search")
    preview = {"action": action, "package_id": package_id or None, "confirm_required": True,
               "command": (["winget", action, "--id", package_id, "--exact"] if action != "update_all"
                           else ["winget", "upgrade", "--all"])}
    if not confirm:
        return _json({"dry_run": True, "planned": preview,
                      "message": "Ничего не изменено. Повтори вызов с confirm=true для выполнения."})
    if not winget:
        return _json({"error": "winget не найден"})
    if action == "install":
        argv = [winget, "install", "--id", package_id, "--exact", "--accept-package-agreements", "--accept-source-agreements"]
    elif action == "update":
        argv = [winget, "upgrade", "--id", package_id, "--exact", "--accept-package-agreements", "--accept-source-agreements"]
    elif action == "update_all":
        argv = [winget, "upgrade", "--all", "--accept-package-agreements", "--accept-source-agreements"]
    else:
        argv = [winget, "uninstall", "--id", package_id, "--exact", "--accept-source-agreements"]
    return _json({"planned": preview, "result": _run(argv, timeout=MAX_TIMEOUT)})


def network_manager(args):
    action = str(args.get("action", "diagnose")).lower()
    scripts = {
        "adapters": "Get-NetAdapter -IncludeHidden -ErrorAction SilentlyContinue | Select-Object Name,InterfaceDescription,Status,LinkSpeed,MacAddress,ifIndex",
        "ip": "Get-NetIPConfiguration | ForEach-Object { [pscustomobject]@{InterfaceAlias=$_.InterfaceAlias; IPv4Address=(@($_.IPv4Address | ForEach-Object IPAddress) -join ','); IPv4Gateway=(@($_.IPv4DefaultGateway | ForEach-Object NextHop) -join ','); DNSServer=(@($_.DNSServer.ServerAddresses) -join ',')} }",
        "dns": "Get-DnsClientServerAddress | Where-Object ServerAddresses | Select-Object InterfaceAlias,AddressFamily,ServerAddresses",
        "routes": "Get-NetRoute -ErrorAction SilentlyContinue | Sort-Object RouteMetric | Select-Object -First 80 DestinationPrefix,NextHop,InterfaceAlias,RouteMetric",
        "wifi": "netsh wlan show interfaces",
    }
    if action in scripts:
        if action == "wifi":
            return _json(_run(["netsh", "wlan", "show", "interfaces"]))
        return _json(_ps_json(scripts[action]))
    if action == "diagnose":
        ps_batch = (
            "[pscustomobject]@{"
            f"adapters=@({scripts['adapters']});"
            f"ip_configuration=@({scripts['ip']});"
            f"dns_servers=@({scripts['dns']});"
            "default_gateway=@(Get-NetRoute -DestinationPrefix '0.0.0.0/0' -ErrorAction SilentlyContinue | Select-Object -First 5 InterfaceAlias,NextHop,RouteMetric);"
            "https_status=(& { try { (Invoke-WebRequest -Uri 'https://www.microsoft.com' -Method Head -TimeoutSec 6 -UseBasicParsing -ErrorAction Stop).StatusCode } catch { $_.Exception.Message } })"
            "}"
        )
        with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
            f_ps = pool.submit(_ps_json, ps_batch, 20)
            f_dns = pool.submit(_run, ["nslookup", "www.microsoft.com"], None, 12)
            f_ping = pool.submit(_run, ["ping", "-n", "3", "-w", "1200", "1.1.1.1"], None, 10)
            ps_res = f_ps.result()
            out = dict(ps_res) if isinstance(ps_res, dict) else {"ps_result": ps_res}
            out["dns_test"] = f_dns.result()
            out["internet_ping"] = f_ping.result()
        return _json(out)
    if action == "latency":
        host = str(args.get("host", "1.1.1.1")).strip()
        if not re.fullmatch(r"[A-Za-z0-9.-]{1,253}", host):
            raise ValueError("Некорректное имя хоста")
        return _json(_run(["ping", "-n", "5", "-w", "1800", host], timeout=15))
    raise ValueError("Действие: diagnose, adapters, ip, dns, routes, wifi, latency")


PROJECT_MARKERS = {
    "package.json": "node", "pyproject.toml": "python", "requirements.txt": "python",
    "Pipfile": "python", "Cargo.toml": "rust", "go.mod": "go", "*.sln": "dotnet",
    "*.csproj": "dotnet", "pom.xml": "java-maven", "build.gradle": "java-gradle",
    "build.gradle.kts": "java-gradle", "CMakeLists.txt": "cmake", "Makefile": "make",
    "composer.json": "php", "Gemfile": "ruby",
}


def _project_info(path):
    markers = []
    for name, kind in PROJECT_MARKERS.items():
        if "*" in name:
            found = list(path.glob(name))[:5]
            markers.extend((f.name, kind) for f in found)
        elif (path / name).is_file():
            markers.append((name, kind))
    kinds = sorted({k for _, k in markers})
    return {"path": str(path), "name": path.name, "types": kinds,
            "markers": [m for m, _ in markers], "git": (path / ".git").exists()}


def _walk_projects(root, max_depth=4, max_items=1500):
    found, count = [], 0
    for base, dirs, files in os.walk(root):
        rel = Path(base).relative_to(root)
        depth = len(rel.parts)
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS and not d.startswith(".")]
        count += 1
        if depth > max_depth or count > max_items:
            dirs[:] = []
            continue
        if any((Path(base) / marker).is_file() for marker in (
            "package.json", "pyproject.toml", "requirements.txt", "Cargo.toml", "go.mod",
            "pom.xml", "build.gradle", "build.gradle.kts", "CMakeLists.txt", "Makefile",
            "composer.json", "Gemfile")) or list(Path(base).glob("*.csproj")) or list(Path(base).glob("*.sln")):
            found.append(_project_info(Path(base)))
            dirs[:] = []
    return found


def developer_manager(args, roots):
    action = str(args.get("action", "scan")).lower()
    path = _path(args.get("path") or (roots[0] if roots else str(Path.home())), roots)
    if action == "scan":
        depth = min(max(int(args.get("max_depth", 4)), 1), 8)
        return _json({"root": str(path), "projects": _walk_projects(path, depth),
                      "note": "Сканирование ограничено глубиной и количеством директорий."})
    if action == "git_status":
        if not (path / ".git").exists():
            raise ValueError(f"В папке нет Git-репозитория: {path}")
        return _json({"status": _run(["git", "status", "--short", "--branch"], path),
                      "recent_commits": _run(["git", "log", "-5", "--oneline", "--decorate"], path)})
    if action == "dependencies":
        info = _project_info(path)
        out = {"project": info}
        if "node" in info["types"] and shutil.which("npm"):
            out["npm"] = _run(["npm", "outdated", "--json"], path, 45)
            out["package_scripts"] = _ps_json("$p=Get-Content -Raw -LiteralPath " + _ps_quote(path / "package.json") + " | ConvertFrom-Json; $p.scripts")
        if "python" in info["types"]:
            req = path / "requirements.txt"
            out["python"] = _run([shutil.which("python") or "python", "-m", "pip", "list", "--outdated", "--format=json"], path, 45)
            if req.exists():
                out["requirements_file"] = str(req)
        if "rust" in info["types"] and shutil.which("cargo"):
            out["cargo"] = _run(["cargo", "tree", "--depth", "1"], path, 60)
        if "go" in info["types"] and shutil.which("go"):
            out["go"] = _run(["go", "list", "-m", "all"], path, 45)
        return _json(out)
    if action not in {"test", "build"}:
        raise ValueError("Действие: scan, git_status, dependencies, test, build")
    if not bool(args.get("confirm", False)):
        return _json({"dry_run": True, "action": action, "project": _project_info(path),
                      "message": "Запуск кода проекта может выполнять произвольные команды. Повтори с confirm=true."})
    info = _project_info(path)
    kinds = info["types"]
    if "node" in kinds:
        if not (path / "package.json").exists():
            raise ValueError("package.json не найден")
        package = _load_json(path / "package.json", {})
        scripts = package.get("scripts") or {}
        script = str(args.get("script") or ("test" if action == "test" else "build"))
        if script not in scripts:
            raise ValueError(f"Скрипт '{script}' не найден. Доступны: {', '.join(scripts)}")
        pm = "npm"
        if (path / "pnpm-lock.yaml").exists() and shutil.which("pnpm"): pm = "pnpm"
        elif (path / "yarn.lock").exists() and shutil.which("yarn"): pm = "yarn"
        elif (path / "bun.lockb").exists() and shutil.which("bun"): pm = "bun"
        argv = [shutil.which(pm) or pm, "run", script]
    elif "python" in kinds:
        argv = [shutil.which("python") or "python", "-m", "pytest"] if action == "test" else [shutil.which("python") or "python", "-m", "compileall", "-q", "."]
    elif "rust" in kinds:
        argv = ["cargo", "test"] if action == "test" else ["cargo", "build"]
    elif "go" in kinds:
        argv = ["go", "test", "./..."] if action == "test" else ["go", "build", "./..."]
    elif "dotnet" in kinds:
        sln = next(iter(path.glob("*.sln")), None)
        proj = next(iter(path.glob("*.csproj")), None)
        target = str(sln or proj or path)
        argv = ["dotnet", "test" if action == "test" else "build", target]
    elif "java-maven" in kinds:
        argv = ["mvn", "test" if action == "test" else "package"]
    elif "java-gradle" in kinds:
        gradle = "gradlew.bat" if (path / "gradlew.bat").exists() else "gradle"
        argv = [gradle, "test" if action == "test" else "build"]
    else:
        raise ValueError(f"Не удалось определить безопасную стандартную команду для {info['types']}")
    return _json({"project": info, "command": argv, "result": _run(argv, path, MAX_TIMEOUT)})


def _ps_quote(path):
    return "'" + str(path).replace("'", "''") + "'"


def workspace_manager(args, roots, state_dir):
    action = str(args.get("action", "list")).lower()
    store = _state_file(state_dir, "workspaces.json")
    data = _load_json(store, {"items": [], "active": None})
    if action == "list":
        return _json(data)
    if action == "add":
        name = str(args.get("name", "")).strip()
        if not name or len(name) > 80:
            raise ValueError("name должен содержать 1–80 символов")
        path = _path(args.get("path"), roots)
        item = {"id": uuid.uuid4().hex[:10], "name": name, "path": str(path),
                "created_at": datetime.now().astimezone().isoformat(timespec="seconds")}
        data["items"] = [x for x in data.get("items", []) if x.get("name", "").casefold() != name.casefold()]
        data["items"].append(item)
        data["active"] = item["id"]
        _save_json(store, data)
        return _json({"added": item, "active": item["id"]})
    if action == "activate":
        ident = str(args.get("id", ""))
        item = next((x for x in data.get("items", []) if x.get("id") == ident), None)
        if not item:
            raise ValueError("Рабочее пространство не найдено")
        data["active"] = ident
        _save_json(store, data)
        return _json({"active": item})
    if action == "remove":
        ident = str(args.get("id", ""))
        if not args.get("confirm", False):
            return _json({"dry_run": True, "id": ident, "message": "Для удаления записи повтори с confirm=true. Файлы проекта не удаляются."})
        before = len(data.get("items", []))
        data["items"] = [x for x in data.get("items", []) if x.get("id") != ident]
        if len(data["items"]) == before:
            raise ValueError("Рабочее пространство не найдено")
        if data.get("active") == ident:
            data["active"] = None
        _save_json(store, data)
        return _json({"removed": ident, "files_untouched": True})
    raise ValueError("Действие: list, add, activate, remove")


def task_automation(args, roots, state_dir):
    action = str(args.get("action", "list")).lower()
    store = _state_file(state_dir, "automations.json")
    data = _load_json(store, {"tasks": []})
    if action == "list":
        return _json(data)
    if action == "create":
        name = str(args.get("name", "")).strip()
        steps = args.get("steps")
        if not name or len(name) > 80:
            raise ValueError("name должен содержать 1–80 символов")
        if not isinstance(steps, list) or not 1 <= len(steps) <= 20:
            raise ValueError("steps должен содержать от 1 до 20 шагов")
        allowed = {"system", "network", "software", "developer", "workspace"}
        normalized = []
        for step in steps:
            if not isinstance(step, dict) or step.get("manager") not in allowed:
                raise ValueError("Каждый шаг должен содержать manager из system/network/software/developer/workspace")
            manager = step["manager"]
            act = str(step.get("action", ""))
            valid = {
                "system": {"overview", "cpu", "memory", "gpu", "disks", "network", "drivers", "temperatures"},
                "network": {"diagnose", "adapters", "ip", "dns", "routes", "wifi", "latency"},
                "software": {"list", "search"},
                "developer": {"scan", "git_status", "dependencies"},
                "workspace": {"list"},
            }
            if act not in valid[manager]:
                raise ValueError(f"Недопустимый read-only шаг: {manager}.{act}")
            normalized.append({"manager": manager, "action": act, "args": dict(step.get("args") or {})})
        item = {"id": uuid.uuid4().hex[:10], "name": name, "steps": normalized,
                "created_at": datetime.now().astimezone().isoformat(timespec="seconds")}
        data["tasks"] = [x for x in data.get("tasks", []) if x.get("name", "").casefold() != name.casefold()]
        data["tasks"].append(item)
        _save_json(store, data)
        return _json({"created": item})
    if action == "delete":
        ident = str(args.get("id", ""))
        if not args.get("confirm", False):
            return _json({"dry_run": True, "id": ident, "message": "Повтори с confirm=true для удаления сценария."})
        old = len(data.get("tasks", []))
        data["tasks"] = [x for x in data.get("tasks", []) if x.get("id") != ident]
        if len(data["tasks"]) == old:
            raise ValueError("Сценарий не найден")
        _save_json(store, data)
        return _json({"deleted": ident})
    if action == "run":
        ident = str(args.get("id", ""))
        item = next((x for x in data.get("tasks", []) if x.get("id") == ident), None)
        if not item:
            raise ValueError("Сценарий не найден")
        results = []
        started = time.monotonic()
        for index, step in enumerate(item["steps"], 1):
            m, a = step["manager"], dict(step.get("args") or {})
            a["action"] = step["action"]
            try:
                if m == "system": result = system_manager(a)
                elif m == "network": result = network_manager(a)
                elif m == "software": result = software_manager(a)
                elif m == "developer": result = developer_manager(a, roots)
                else: result = workspace_manager(a, roots, state_dir)
                results.append({"step": index, "manager": m, "action": step["action"], "result": result})
            except Exception as exc:
                results.append({"step": index, "manager": m, "action": step["action"],
                                "error": f"{type(exc).__name__}: {exc}"})
            if time.monotonic() - started > 240:
                results.append({"stopped": "Превышен общий лимит 240 секунд"})
                break
        return _json({"task": item["name"], "results": results,
                      "duration_seconds": round(time.monotonic() - started, 2)})
    raise ValueError("Действие: list, create, run, delete")
