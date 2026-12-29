"""Give Task mode of the Gemini desktop app its thinking levels, by adding a script to the app; `restore` undoes it.

SPDX-License-Identifier: GPL-3.0-or-later (see LICENSE in this folder)

Only `src/preload.js` in app.asar changes, and the checksum of that archive which Gemini.exe carries. The original
files are copied to the backup folder first. An update of the app brings its own files, so the patch is gone then.
"""

import argparse
import hashlib
import json
import os
import pathlib
import re
import shutil
import struct
import subprocess
import sys
import time


BLOCK_SIZE = 4 * 1024 * 1024
PATCH_START = "\n;/*GEMINI_TASK_THINKING_PATCH_START*/\n"
PATCH_END = "\n;/*GEMINI_TASK_THINKING_PATCH_END*/\n"
INTEGRITY_PATTERN = re.compile(
    rb'(\{"file":"resources\\\\app\.asar","alg":"SHA256","value":")([0-9a-f]{64})("\})'
)
SCRIPT_DIR = pathlib.Path(__file__).resolve().parent
INJECT_TEMPLATE_PATH = SCRIPT_DIR / "task_thinking_inject.js"
# Never next to this script: the originals belong to Google, and this folder is part of a public repository.
BACKUP_ROOT = pathlib.Path(os.environ.get("GEMINIDOCK_STATE_DIR") or pathlib.Path(os.environ.get("LOCALAPPDATA", ""), "geminidock")) / "gemini-original"


def default_gemini_root() -> pathlib.Path:
    local_app_data = os.environ.get("LOCALAPPDATA", "")
    return pathlib.Path(local_app_data) / "Google" / "Gemini"


def parse_version_tuple(dir_name: str) -> tuple[int, ...]:
    raw = dir_name[4:] if dir_name.startswith("app-") else dir_name
    parts = []
    for token in raw.split("."):
        try:
            parts.append(int(token))
        except ValueError:
            parts.append(0)
    return tuple(parts)


def resolve_app_dir(explicit: str | None) -> pathlib.Path:
    if explicit:
        candidate = pathlib.Path(explicit).resolve()
        if not (candidate / "Gemini.exe").is_file() or not (candidate / "resources" / "app.asar").is_file():
            raise FileNotFoundError(f"Invalid Gemini app directory: {candidate}")
        return candidate

    root = default_gemini_root()
    candidates = [
        d
        for d in root.glob("app-*")
        if d.is_dir() and (d / "Gemini.exe").is_file() and (d / "resources" / "app.asar").is_file()
    ]
    if not candidates:
        raise FileNotFoundError(f"No Gemini Desktop installation found under {root}")
    candidates.sort(key=lambda d: parse_version_tuple(d.name), reverse=True)
    return candidates[0]


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def build_file_integrity(data: bytes) -> dict:
    blocks = []
    if len(data) == 0:
        blocks.append(sha256_hex(b""))
    else:
        for i in range(0, len(data), BLOCK_SIZE):
            blocks.append(sha256_hex(data[i : i + BLOCK_SIZE]))
    return {
        "algorithm": "SHA256",
        "hash": sha256_hex(data),
        "blockSize": BLOCK_SIZE,
        "blocks": blocks,
    }


def read_asar(asar_path: pathlib.Path) -> tuple[dict, bytes, bytes]:
    raw = asar_path.read_bytes()
    if len(raw) < 16:
        raise ValueError("app.asar is truncated")
    a, b, c, json_len = struct.unpack("<IIII", raw[:16])
    if a != 4 or b != c + 4 or 16 + json_len > len(raw):
        raise ValueError(f"Unexpected ASAR header layout: {(a, b, c, json_len)}")
    header_json_bytes = raw[16 : 16 + json_len]
    data_offset = 8 + b
    header = json.loads(header_json_bytes.decode("utf-8"))
    return header, header_json_bytes, raw[data_offset:]


def collect_packed_files(node: dict, prefix: str = "") -> list[tuple[str, dict]]:
    items = []
    for name, entry in node.get("files", {}).items():
        rel = f"{prefix}/{name}" if prefix else name
        if "files" in entry:
            items.extend(collect_packed_files(entry, rel))
        elif not entry.get("unpacked", False):
            items.append((rel, entry))
    return items


def extract_asar_file(header: dict, payload: bytes, rel_path: str) -> tuple[dict, bytes]:
    node = header
    for part in rel_path.split("/"):
        node = node["files"][part]
    offset = int(node["offset"])
    size = int(node["size"])
    return node, payload[offset : offset + size]


def repack_asar_with_replacement(
    asar_path: pathlib.Path, target_rel_path: str, new_bytes: bytes
) -> tuple[bytes, str, str]:
    header, old_header_json_bytes, old_payload = read_asar(asar_path)
    old_header_hash = sha256_hex(old_header_json_bytes)

    packed = collect_packed_files(header)
    packed.sort(key=lambda item: int(item[1]["offset"]))

    new_chunks = []
    cursor = 0
    replaced = False

    for rel, entry in packed:
        if rel == target_rel_path:
            content = new_bytes
            entry["size"] = len(content)
            entry["offset"] = str(cursor)
            entry["integrity"] = build_file_integrity(content)
            replaced = True
        else:
            old_off = int(entry["offset"])
            old_sz = int(entry["size"])
            content = old_payload[old_off : old_off + old_sz]
            entry["offset"] = str(cursor)
        new_chunks.append(content)
        cursor += len(content)

    if not replaced:
        raise KeyError(f"{target_rel_path} not found inside {asar_path}")

    new_header_json_bytes = json.dumps(header, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    new_header_hash = sha256_hex(new_header_json_bytes)
    json_len = len(new_header_json_bytes)
    aligned_len = (json_len + 3) & ~3
    pad_len = aligned_len - json_len
    c = aligned_len + 4
    b = c + 4
    prefix = struct.pack("<IIII", 4, b, c, json_len)
    new_asar = prefix + new_header_json_bytes + (b"\x00" * pad_len) + b"".join(new_chunks)
    return new_asar, old_header_hash, new_header_hash


def read_exe_asar_hash(exe_bytes: bytes) -> tuple[str, int]:
    matches = list(INTEGRITY_PATTERN.finditer(exe_bytes))
    if len(matches) != 1:
        raise ValueError(f"Expected 1 ELECTRONASAR integrity entry in Gemini.exe, found {len(matches)}")
    m = matches[0]
    return m.group(2).decode("ascii"), m.start(2)


def build_preload_snippet(default_level: str) -> str:
    inject_src = INJECT_TEMPLATE_PATH.read_text(encoding="utf-8")
    inject_src = inject_src.replace("__DEFAULT_LEVEL__", default_level)
    encoded_js = json.dumps(inject_src)
    wrapper = (
        "(()=>{try{"
        "const _el=require('electron');"
        "if(window===window.top&&window.location&&window.location.protocol==='https:'&&window.location.hostname==='gemini.google.com'){"
        f"_el.webFrame.executeJavaScript({encoded_js}).catch(()=>{{}});"
        "}"
        "}catch{}})();"
    )
    return PATCH_START + wrapper + PATCH_END


def strip_existing_patch(preload_text: str) -> tuple[str, bool]:
    pattern = re.compile(
        re.escape(PATCH_START) + r".*?" + re.escape(PATCH_END),
        re.DOTALL,
    )
    if not pattern.search(preload_text):
        return preload_text, False
    return pattern.sub("", preload_text), True


def is_gemini_running() -> list[dict]:
    cmd = [
        "powershell",
        "-NoProfile",
        "-Command",
        "Get-Process -Name 'Gemini','GeminiAppLauncher','GeminiConnector' -ErrorAction SilentlyContinue | Select-Object Id,ProcessName | ConvertTo-Json -Compress",
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    out = proc.stdout.strip()
    if not out:
        return []
    parsed = json.loads(out)
    return parsed if isinstance(parsed, list) else [parsed]


def stop_gemini_processes() -> None:
    subprocess.run(
        [
            "powershell",
            "-NoProfile",
            "-Command",
            "Get-Process -Name 'Gemini','GeminiAppLauncher','GeminiConnector' -ErrorAction SilentlyContinue | Stop-Process -Force",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    for _ in range(25):
        if not is_gemini_running():
            return
        time.sleep(0.2)
    raise RuntimeError("Failed to stop running Gemini processes")


def start_gemini(app_dir: pathlib.Path) -> None:
    exe_path = app_dir / "Gemini.exe"
    subprocess.Popen(
        [str(exe_path)],
        cwd=str(app_dir),
        creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP,
        close_fds=True,
    )


def backup_paths_for(app_dir: pathlib.Path) -> tuple[pathlib.Path, pathlib.Path]:
    dest_dir = BACKUP_ROOT / app_dir.name
    return dest_dir / "app.asar.orig", dest_dir / "Gemini.exe.orig"


def ensure_backup(app_dir: pathlib.Path) -> tuple[pathlib.Path, pathlib.Path]:
    asar_bak, exe_bak = backup_paths_for(app_dir)
    if asar_bak.is_file() and exe_bak.is_file():
        return asar_bak, exe_bak
    if verify_installation(app_dir)["patched"]:  # these files are not the originals any more
        raise RuntimeError(f"{app_dir.name} 已经打过补丁，但 {asar_bak.parent} 里没有原始文件。用 --backup-dir 指明当时的备份文件夹")
    asar_bak.parent.mkdir(parents=True, exist_ok=True)
    for original, copy in ((app_dir / "resources" / "app.asar", asar_bak), (app_dir / "Gemini.exe", exe_bak)):
        part = copy.with_suffix(".part")
        shutil.copy2(original, part)
        os.replace(part, copy)
    return asar_bak, exe_bak


def verify_installation(app_dir: pathlib.Path) -> dict:
    asar_path = app_dir / "resources" / "app.asar"
    exe_path = app_dir / "Gemini.exe"
    header, header_json_bytes, payload = read_asar(asar_path)
    header_hash = sha256_hex(header_json_bytes)

    preload_node, preload_bytes = extract_asar_file(header, payload, "src/preload.js")
    preload_text = preload_bytes.decode("utf-8")
    actual_preload_hash = sha256_hex(preload_bytes)
    expected_preload_hash = preload_node.get("integrity", {}).get("hash", "")
    preload_blocks_ok = preload_node.get("integrity", {}).get("blocks", []) == build_file_integrity(preload_bytes)["blocks"]

    main_node, main_bytes = extract_asar_file(header, payload, "src/main.js")
    main_hash_ok = sha256_hex(main_bytes) == main_node.get("integrity", {}).get("hash", "")

    exe_bytes = exe_path.read_bytes()
    exe_hash, _ = read_exe_asar_hash(exe_bytes)

    patched = PATCH_START.strip() in preload_text and PATCH_END.strip() in preload_text
    asar_bak, exe_bak = backup_paths_for(app_dir)

    return {
        "app_dir": str(app_dir),
        "version": app_dir.name,
        "patched": patched,
        "header_hash": header_hash,
        "exe_hash": exe_hash,
        "exe_hash_match": header_hash == exe_hash,
        "preload_size": len(preload_bytes),
        "preload_hash_match": actual_preload_hash == expected_preload_hash and preload_blocks_ok,
        "main_hash_match": main_hash_ok,
        "backup_present": asar_bak.is_file() and exe_bak.is_file(),
        "running_processes": len(is_gemini_running()),
    }


def apply_patch(app_dir: pathlib.Path, default_level: str, restart: bool, dry_run: bool) -> dict:
    asar_path = app_dir / "resources" / "app.asar"
    exe_path = app_dir / "Gemini.exe"

    before = verify_installation(app_dir)
    if not before["exe_hash_match"] or not before["preload_hash_match"] or not before["main_hash_match"]:
        raise RuntimeError(f"Pre-patch integrity check failed: {json.dumps(before, ensure_ascii=False)}")

    header, _, payload = read_asar(asar_path)
    _, preload_bytes = extract_asar_file(header, payload, "src/preload.js")
    base_preload, _ = strip_existing_patch(preload_bytes.decode("utf-8"))
    patched_preload_bytes = (base_preload + build_preload_snippet(default_level)).encode("utf-8")
    if patched_preload_bytes == preload_bytes:
        return before

    new_asar_bytes, old_header_hash, new_header_hash = repack_asar_with_replacement(
        asar_path, "src/preload.js", patched_preload_bytes
    )

    exe_bytes = exe_path.read_bytes()
    exe_hash, hash_offset = read_exe_asar_hash(exe_bytes)
    if exe_hash != old_header_hash:
        raise RuntimeError(f"Gemini.exe hash mismatch: {exe_hash} != {old_header_hash}")

    new_exe_bytes = bytearray(exe_bytes)
    new_exe_bytes[hash_offset : hash_offset + 64] = new_header_hash.encode("ascii")

    if dry_run:
        return {
            "dry_run": True,
            "app_dir": str(app_dir),
            "default_level": default_level,
            "old_header_hash": old_header_hash,
            "new_header_hash": new_header_hash,
            "old_preload_size": len(preload_bytes),
            "new_preload_size": len(patched_preload_bytes),
            "old_asar_size": asar_path.stat().st_size,
            "new_asar_size": len(new_asar_bytes),
            "exe_size_unchanged": len(new_exe_bytes) == len(exe_bytes),
        }

    asar_bak, exe_bak = ensure_backup(app_dir)

    running = is_gemini_running()
    if running:
        if not restart:
            raise RuntimeError("Gemini 正开着。加上 --restart 会先关掉它，改完再打开")
        stop_gemini_processes()

    asar_tmp = asar_path.with_suffix(".asar.patchtmp")
    exe_tmp = exe_path.with_suffix(".exe.patchtmp")
    try:
        asar_tmp.write_bytes(new_asar_bytes)
        exe_tmp.write_bytes(bytes(new_exe_bytes))
        os.replace(asar_tmp, asar_path)
        os.replace(exe_tmp, exe_path)
    except Exception:
        for tmp in (asar_tmp, exe_tmp):
            if tmp.exists():
                tmp.unlink(missing_ok=True)
        shutil.copy2(asar_bak, asar_path)
        shutil.copy2(exe_bak, exe_path)
        raise

    after = verify_installation(app_dir)
    if not (after["patched"] and after["exe_hash_match"] and after["preload_hash_match"] and after["main_hash_match"]):
        shutil.copy2(asar_bak, asar_path)
        shutil.copy2(exe_bak, exe_path)
        raise RuntimeError(f"Post-patch verification failed, rolled back: {json.dumps(after, ensure_ascii=False)}")

    if restart:
        start_gemini(app_dir)

    return after


def restore_backup(app_dir: pathlib.Path, restart: bool) -> dict:
    asar_bak, exe_bak = backup_paths_for(app_dir)
    if not asar_bak.is_file() or not exe_bak.is_file():
        raise FileNotFoundError(f"{asar_bak.parent} 里没有 {app_dir.name} 的原始文件。备份在别处就用 --backup-dir 指明")

    if is_gemini_running():
        if not restart:
            raise RuntimeError("Gemini 正开着。加上 --restart 会先关掉它，还原后再打开")
        stop_gemini_processes()

    shutil.copy2(asar_bak, app_dir / "resources" / "app.asar")
    shutil.copy2(exe_bak, app_dir / "Gemini.exe")

    after = verify_installation(app_dir)
    if restart:
        start_gemini(app_dir)
    return after


def main() -> int:
    global BACKUP_ROOT
    parser = argparse.ArgumentParser(description="Patch Windows Gemini Desktop to unlock Task thinking levels.")
    parser.add_argument("action", choices=["status", "apply", "restore", "verify"])
    parser.add_argument("--app-dir", default=None)
    parser.add_argument("--backup-dir", type=pathlib.Path, default=BACKUP_ROOT, help="where the original files are kept")
    parser.add_argument("--default-level", choices=["low", "medium", "high"], default="high")
    parser.add_argument("--restart", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    BACKUP_ROOT = args.backup_dir
    try:
        app_dir = resolve_app_dir(args.app_dir)
        if args.action in ("status", "verify"):
            res = verify_installation(app_dir)
        elif args.action == "apply":
            res = apply_patch(app_dir, args.default_level, args.restart, args.dry_run)
        else:
            res = restore_backup(app_dir, args.restart)
    except (OSError, RuntimeError, ValueError, KeyError) as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 2

    print(json.dumps(res, indent=2, ensure_ascii=False))
    if args.action == "verify":
        ok = res["exe_hash_match"] and res["preload_hash_match"] and res["main_hash_match"]
        return 0 if ok else 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
