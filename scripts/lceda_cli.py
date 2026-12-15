#!/usr/bin/env python3
"""Guarded, single-shot calls to the official EasyEDA Pro desktop CLI."""
from __future__ import annotations

import argparse
import base64
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import zipfile

MIN_VERSION = (4, 1, 70)
DOC_TYPES = {"sch": 1, "pcb": 3}


class CliError(RuntimeError):
    pass


def windows_executables():
    import winreg

    key = r"Software\Microsoft\Windows\CurrentVersion\Uninstall"
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            with winreg.OpenKey(hive, key) as root:
                for i in range(winreg.QueryInfoKey(root)[0]):
                    try:
                        with winreg.OpenKey(root, winreg.EnumKey(root, i)) as app:
                            name = winreg.QueryValueEx(app, "DisplayName")[0]
                            if isinstance(name, str) and ("嘉立创EDA" in name or "lceda-pro" in name.lower()):
                                folder = winreg.QueryValueEx(app, "InstallLocation")[0]
                                if folder and Path(folder).is_absolute():
                                    yield Path(folder) / "lceda-pro.exe"
                    except OSError:
                        continue
        except OSError:
            continue


def windows_version(exe):
    # Legacy releases launch the GUI even for --help. Read PE metadata first.
    import ctypes
    from ctypes import wintypes

    version = ctypes.WinDLL("version")
    size = version.GetFileVersionInfoSizeW(str(exe), None)
    if not size:
        raise CliError(f"Cannot read version of {exe}")
    data = ctypes.create_string_buffer(size)
    info = ctypes.POINTER(wintypes.DWORD)()
    length = wintypes.UINT()
    if not version.GetFileVersionInfoW(str(exe), 0, size, data):
        raise CliError(f"Cannot read version of {exe}")
    if not version.VerQueryValueW(data, "\\", ctypes.byref(info), ctypes.byref(length)):
        raise CliError(f"No file version in {exe}")
    return info[2] >> 16, info[2] & 65535, info[3] >> 16


def executable(explicit=None):
    override = explicit or os.getenv("LCEDA_PRO_EXE")
    if override:
        candidates = [Path(override).expanduser()]
    else:
        candidates = []
        if sys.platform == "win32":
            candidates.extend(windows_executables())
        found = shutil.which("lceda-pro")
        if found and Path(found).is_absolute():
            candidates.append(Path(found))
        if sys.platform == "win32":
            for base in ("ProgramFiles", "LOCALAPPDATA"):
                if os.getenv(base):
                    folder = Path(os.environ[base])
                    if base == "LOCALAPPDATA":
                        folder /= "Programs"
                    candidates.append(folder / "lceda-pro" / "lceda-pro.exe")
    issues = []
    for path in dict.fromkeys(candidates):
        if not path.is_file():
            issues.append(f"{path} missing")
            continue
        if sys.platform == "win32":
            try:
                version = windows_version(path)
            except CliError as exc:
                issues.append(str(exc))
                continue
            if version < MIN_VERSION:
                issues.append(f"{path} is too old ({'.'.join(map(str, version))})")
                continue
        return str(path.resolve())
    raise CliError("EasyEDA Pro desktop >=4.1.70 required. Set --exe or LCEDA_PRO_EXE. "
                   + " | ".join(issues))


def invoke_cli(exe, arguments, *, code=None, timeout=60):
    command = [exe, *arguments]
    if code is not None:
        command.extend(["--code-file", "-", "--timeout", str(timeout * 1000)])
    try:
        result = subprocess.run(command, input=code.encode("utf-8") if code is not None else None,
                                capture_output=True, timeout=timeout + 15, check=False)
    except subprocess.TimeoutExpired as exc:
        raise CliError("CLI timed out. Execution may still be running. Inspect before retry.") from exc
    try:
        response = json.loads(result.stdout.decode("utf-8-sig"))
    except (ValueError, UnicodeError) as exc:
        detail = (result.stderr or result.stdout)[:500].decode("utf-8", "replace")
        raise CliError(f"Invalid CLI response (exit {result.returncode}): {detail}") from exc
    if not isinstance(response, dict):
        raise CliError("Expected an official CLI response object")
    if result.returncode or response.get("ok") is not True or "value" not in response:
        raise CliError(f"CLI exit {result.returncode}: {response.get('error', 'missing ok/value')}")
    return response["value"]


def make_code(args):
    target = {"action": args.action}
    if args.action != "probe":
        target.update(project=args.project, document=args.document, docType=DOC_TYPES[args.type])
    body = Path(__file__).with_name("lceda_document.js").read_text(encoding="utf-8")
    script = ""
    if args.action == "run":
        if not args.write:
            raise CliError("A custom JS file requires --write even if intended only to read")
        target.update(baseline(args))
        script = args.code_file.read_text(encoding="utf-8-sig")
        if not script.strip():
            raise CliError("Empty code file")
    return (f"const target = {json.dumps(target)};\n"
            f"async function userAction(checkTarget) {{\n{script}\n}}\n" + body)


def verify_source(source, args):
    if not isinstance(source, str) or not source.strip():
        raise CliError("Empty document source")
    first, _, records = source.partition("\n")
    header, separator, payload = first.partition("||")
    try:
        if not separator or json.loads(header).get("type") != "DOCHEAD":
            raise CliError("Unsupported document header")
        info, _ = json.JSONDecoder().raw_decode(payload)
        expected = "PCB" if args.type == "pcb" else "SCH_PAGE"
        if info.get("docType") != expected or info.get("uuid") != args.document:
            raise CliError("Source header does not match the selected document")
    except (ValueError, AttributeError) as exc:
        raise CliError("Invalid document header") from exc
    # DOCHEAD.client/version/updateTime change on every read, even without edits.
    return hashlib.sha256(records.encode("utf-8")).hexdigest()


def baseline(args):
    try:
        receipt = json.loads(args.baseline.read_text(encoding="utf-8-sig"))
        doc = receipt["active"]
        if (receipt["action"] != "source" or receipt["status"] != "COMPLETED"
                or receipt["session"] != args.session or not doc["tabId"]
                or doc["parentProjectUuid"] != args.project or doc["uuid"] != args.document
                or doc["documentType"] != DOC_TYPES[args.type]):
            raise CliError("Baseline belongs to another session or document")
        digest = verify_source(receipt["data"]["source"], args)
        if receipt["data"].get("recordsSha256", digest) != digest:
            raise CliError("Baseline file changed since capture")
        return {"expectedTab": doc["tabId"], "recordsSha256": digest}
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        raise CliError("Expected a source receipt from the current session") from exc


def save_gerber(data, path):
    try:
        content = base64.b64decode(data["base64"], validate=True)
        if not content or len(content) != data["size"]:
            raise CliError("Gerber size mismatch")
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            entries = [item.filename for item in archive.infolist() if not item.is_dir() and item.file_size]
            if not entries or archive.testzip() is not None:
                raise CliError("Empty or damaged Gerber ZIP")
    except (KeyError, TypeError, ValueError, zipfile.BadZipFile) as exc:
        raise CliError(f"Invalid Gerber data: {exc}") from exc
    with path.open("xb") as handle:
        handle.write(content)
    return {"file": str(path.resolve()), "size": len(content), "entries": entries,
            "sha256": hashlib.sha256(content).hexdigest()}


def execute(args):
    exe = executable(args.exe)
    report = {"action": args.action, "executable": exe}
    if args.action in ("doctor", "sessions"):
        command = ["doctor"] if args.action == "doctor" else ["session", "list"]
        value = invoke_cli(exe, command)
        if args.action == "doctor":
            if not isinstance(value, dict) or not isinstance(value.get("connected"), bool):
                raise CliError("Invalid doctor response")
            if value.get("versionMatch") is False:
                raise CliError("Running editor and CLI versions differ")
        elif not isinstance(value, list):
            raise CliError("Invalid session list")
        report["data"] = value
        return report

    code = make_code(args)
    report["session"] = args.session
    value = invoke_cli(exe, ["invoke", "--session", args.session], code=code, timeout=args.timeout)
    if not isinstance(value, dict):
        raise CliError("Missing editor result")
    if args.action == "probe":
        if not value.get("version") or not isinstance(value.get("documents"), list):
            raise CliError("Invalid probe response")
        report["data"] = value
        return report

    doc = value.get("active")
    if (not isinstance(doc, dict) or not doc.get("tabId")
            or doc.get("parentProjectUuid") != args.project or doc.get("uuid") != args.document
            or doc.get("documentType") != DOC_TYPES[args.type]):
        raise CliError("Unexpected document in response")
    data = value.get("data")
    if not isinstance(data, dict):
        raise CliError("Missing operation result")
    if args.action == "run" and data.get("verified") is not True:
        raise CliError("No verification result from custom script")
    if args.action == "drc" and not isinstance(data.get("passed"), bool):
        raise CliError("Missing DRC verdict")
    if args.action == "source":
        data["recordsSha256"] = verify_source(data.get("source"), args)
    if args.action == "select" and data.get("ready") is not True:
        raise CliError("Document selection not confirmed")
    if args.action == "gerber":
        data = save_gerber(data, args.file)
    report.update(active=doc, data=data)
    return report


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    for name in ("doctor", "sessions", "probe", "select", "source", "drc", "gerber", "run"):
        action = actions.add_parser(name)
        action.add_argument("--exe", help="Path to the official desktop executable")
        action.add_argument("--out", type=Path, help="New JSON receipt path")
        if name in ("doctor", "sessions"):
            continue
        action.add_argument("--session", required=True)
        action.add_argument("--timeout", type=int, default=60, help="Invocation timeout in seconds")
        if name == "probe":
            continue
        action.add_argument("--project", required=True)
        action.add_argument("--document", required=True)
        action.add_argument("--type", choices=DOC_TYPES, required=True)
        if name == "gerber":
            action.add_argument("--file", type=Path, required=True, help="New Gerber ZIP path")
        if name == "run":
            action.add_argument("--baseline", type=Path, required=True,
                                help="Source JSON receipt from the target tab before this write")
            action.add_argument("--code-file", type=Path, required=True)
            action.add_argument("--write", action="store_true", required=True,
                                help="Permit running a trusted JS file against the selected document")
    args = parser.parse_args(argv)
    if not 1 <= getattr(args, "timeout", 60) <= 86400:
        parser.error("--timeout must be 1 to 86400 seconds")
    for key in ("session", "project", "document"):
        if hasattr(args, key) and not getattr(args, key).strip():
            parser.error(f"Empty --{key}")
    if args.action == "gerber" and args.type != "pcb":
        parser.error("Gerber requires --type pcb")
    if args.action == "gerber" and args.out and args.out.resolve() == args.file.resolve():
        parser.error("JSON and Gerber paths must differ")
    for path in (args.out, getattr(args, "file", None)):
        if path and (path.exists() or path.is_symlink() or not path.parent.is_dir()):
            parser.error(f"Use a new file in an existing directory: {path}")
    return args


def main(argv=None):
    args = parse_args(argv)
    receipt = None
    try:
        if args.out:
            receipt = args.out.open("x", encoding="utf-8")
        report = execute(args)
        failed_check = args.action == "drc" and not report["data"]["passed"]
        report["status"] = "DRC_FAILED" if failed_check else "COMPLETED"
        if args.action == "doctor" and not report["data"]["connected"]:
            report["status"] = "EDITOR_NOT_RUNNING"
        status = 1 if failed_check else 0
    except (OSError, CliError, UnicodeError) as exc:
        report = {"status": "ERROR", "action": args.action, "error": str(exc)}
        for key in ("session", "project", "document", "type"):
            if hasattr(args, key):
                report[key] = getattr(args, key)
        if args.action == "run":
            report["notice"] = "Inspect current state before retrying. No automatic retry."
        status = 2
    payload = json.dumps(report, ensure_ascii=False, indent=2)
    if receipt:
        with receipt:
            receipt.write(payload + "\n")
        print(json.dumps({"status": report["status"], "receipt": str(args.out),
                          "error": report.get("error")}, ensure_ascii=False))
    else:
        print(payload)
    return status


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
