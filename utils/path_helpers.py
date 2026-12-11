import os
import re
import subprocess


def get_safe_path(path: str) -> str:
    r"""
    处理 Windows 下的长路径问题 (绕过 MAX_PATH 260 字符限制)
    返回带有 \\?\ 前缀的绝对路径。
    """
    if os.name != 'nt' or not path:
        return path
        
    abs_path = os.path.abspath(path)
    
    # 网络共享路径 \\server\share 需要转换为 \\?\UNC\server\share
    if abs_path.startswith('\\\\') and not abs_path.startswith('\\\\?\\'):
        return '\\\\?\\UNC\\' + abs_path[2:]
        
    # 普通本地路径 C:\a\b 转为 \\?\C:\a\b
    if not abs_path.startswith('\\\\?\\'):
        return '\\\\?\\' + abs_path
        
    return abs_path


def _strip_long_path_prefix(path: str) -> str:
    r"""移除 Windows \\?\ 前缀以便进行标准路径对比"""
    if path.startswith('\\\\?\\UNC\\'):
        return '\\\\' + path[8:]
    if path.startswith('\\\\?\\'):
        return path[4:]
    return path


_WIN_RESERVED_RE = re.compile(
    r'^(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(\..*)?$', re.IGNORECASE
)


def sanitize_filename(name: str) -> str:
    """
    清理云端单个文件或文件夹名称，防止包含路径分隔符、'..' 或 Windows 保留设备名导致路径穿越或拒绝服务。
    """
    if not name:
        return "_"
    # 替换路径分隔符、空字节及 Windows 非法字符
    cleaned = re.sub(r'[/\\:\x00<>"|?*]', '_', name).strip()
    if cleaned in ('', '.', '..'):
        return f"_{cleaned}_"
    if _WIN_RESERVED_RE.match(cleaned):
        return f"_{cleaned}"
    return cleaned


def resolve_safe_subpath(base_dir: str, relative_path: str) -> str:
    """
    安全拼接本地基目录与相对路径，校验解析后的路径必须位于 base_dir 内部（防止 Path Traversal），
    并返回经过 get_safe_path 处理的路径。
    """
    if not base_dir:
        raise ValueError("base_dir 不能为空")

    clean_base = os.path.realpath(_strip_long_path_prefix(os.path.abspath(base_dir)))
    # 拒绝包含绝对盘符或根路径的 relative_path
    rel_norm = relative_path.lstrip("/\\")
    candidate = os.path.realpath(os.path.join(clean_base, rel_norm))

    try:
        common = os.path.commonpath([clean_base, candidate])
    except ValueError:
        raise ValueError(f"检测到跨盘符路径穿越风险: {relative_path}")

    if common != clean_base:
        raise ValueError(f"检测到非法路径穿越风险: {relative_path}")

    return get_safe_path(candidate)


_GDRIVE_ID_RE = re.compile(r'^[a-zA-Z0-9_-]{1,256}$')


def validate_gdrive_id(item_id: str) -> str:
    """
    校验 Google Drive 文件夹/文件 ID 格式，防止命令行参数注入（如以 '-' 开头）或 API 查询注入。
    """
    if not item_id:
        return ""
    item_id = item_id.strip()
    if item_id == "root":
        return "root"
    if not _GDRIVE_ID_RE.match(item_id) or item_id.startswith("-"):
        raise ValueError(f"非法的 Google Drive ID 格式: {item_id!r}")
    return item_id


def get_user_data_dir(app_name: str = "GDriveSync") -> str:
    """
    获取当前操作系统标准的用户可写数据目录（当安装目录如 Program Files 或 macOS .app 只读时作兜底）。
    """
    if os.name == 'nt':
        base = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA") or os.path.expanduser("~")
        return os.path.join(base, app_name)
    import sys
    if sys.platform == 'darwin':
        return os.path.join(os.path.expanduser("~"), "Library", "Application Support", app_name)
    base = os.environ.get("XDG_DATA_HOME") or os.path.join(os.path.expanduser("~"), ".local", "share")
    return os.path.join(base, app_name)


def is_directory_writable(dir_path: str) -> bool:
    """检测目录对当前用户是否可创建/写入文件。"""
    if not dir_path:
        return False
    try:
        os.makedirs(dir_path, exist_ok=True)
        probe = os.path.join(dir_path, f".write_probe_{os.getpid()}")
        with open(probe, "w", encoding="utf-8") as f:
            f.write("ok")
        os.remove(probe)
        return True
    except Exception:
        return False


def _get_windows_current_user_sid() -> str:
    """
    通过 Win32 OpenProcessToken + ConvertSidToStringSidW 获取当前进程用户的精确 SID（如 S-1-5-21-...-1001）。
    避免使用裸 USERNAME 调用 icacls 时在「计算机名 == 用户名」（如 YD\\YD）等场景下
    被解析为机器域 SID，导致当前用户自身被拒绝访问（Errno 13 / Access is denied）。
    """
    if os.name != 'nt':
        return ""
    try:
        import ctypes
        from ctypes import wintypes

        advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

        kernel32.GetCurrentProcess.argtypes = []
        kernel32.GetCurrentProcess.restype = wintypes.HANDLE
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL
        kernel32.LocalFree.argtypes = [wintypes.HLOCAL]
        kernel32.LocalFree.restype = wintypes.HLOCAL

        advapi32.OpenProcessToken.argtypes = [
            wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)
        ]
        advapi32.OpenProcessToken.restype = wintypes.BOOL
        advapi32.GetTokenInformation.argtypes = [
            wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)
        ]
        advapi32.GetTokenInformation.restype = wintypes.BOOL
        advapi32.ConvertSidToStringSidW.argtypes = [
            wintypes.LPVOID, ctypes.POINTER(wintypes.LPWSTR)
        ]
        advapi32.ConvertSidToStringSidW.restype = wintypes.BOOL

        class _SID_AND_ATTRIBUTES(ctypes.Structure):
            _fields_ = [("Sid", wintypes.LPVOID), ("Attributes", wintypes.DWORD)]

        class _TOKEN_USER(ctypes.Structure):
            _fields_ = [("User", _SID_AND_ATTRIBUTES)]

        token = wintypes.HANDLE()
        if not advapi32.OpenProcessToken(kernel32.GetCurrentProcess(), 0x0008, ctypes.byref(token)):
            return ""
        try:
            needed = wintypes.DWORD(0)
            advapi32.GetTokenInformation(token, 1, None, 0, ctypes.byref(needed))
            if not needed.value:
                return ""
            buf = ctypes.create_string_buffer(needed.value)
            if not advapi32.GetTokenInformation(token, 1, buf, needed, ctypes.byref(needed)):
                return ""
            tu = ctypes.cast(buf, ctypes.POINTER(_TOKEN_USER)).contents
            str_sid = wintypes.LPWSTR()
            if not advapi32.ConvertSidToStringSidW(tu.User.Sid, ctypes.byref(str_sid)):
                return ""
            try:
                sid = str_sid.value or ""
                return sid if sid.startswith("S-1-5-") else ""
            finally:
                kernel32.LocalFree(str_sid)
        finally:
            kernel32.CloseHandle(token)
    except Exception:
        pass

    try:
        res = subprocess.run(
            ["whoami", "/user", "/fo", "csv", "/nh"],
            capture_output=True,
            timeout=5,
            creationflags=0x08000000,
        )
        if res.returncode == 0 and res.stdout:
            text = res.stdout.decode("utf-8", errors="ignore").strip()
            for part in reversed(text.split(",")):
                cand = part.strip().strip('"')
                if cand.startswith("S-1-5-"):
                    return cand
    except Exception:
        pass
    return ""


def ensure_file_accessible(file_path: str) -> bool:
    """
    确保当前用户对目标配置文件及其父目录拥有正常读写权限。
    若检测到旧版本 icacls 误锁定的异常 ACL 或只读/隐藏属性，自动修复为当前用户可读写。
    """
    if not file_path:
        return True
    abs_path = _strip_long_path_prefix(os.path.abspath(file_path))
    parent_dir = os.path.dirname(abs_path)
    if parent_dir and os.path.exists(parent_dir) and os.name == 'nt':
        if not is_directory_writable(parent_dir):
            try:
                subprocess.run(
                    ["icacls", parent_dir, "/reset"],
                    capture_output=True,
                    timeout=5,
                    creationflags=0x08000000,
                )
            except Exception:
                pass

    if not os.path.exists(abs_path):
        return is_directory_writable(parent_dir) if parent_dir else True

    try:
        with open(abs_path, "r+b"):
            return True
    except (PermissionError, OSError):
        pass

    if os.name == 'nt':
        try:
            subprocess.run(
                ["icacls", abs_path, "/reset"],
                capture_output=True,
                timeout=5,
                creationflags=0x08000000,
            )
        except Exception:
            pass
        sid = _get_windows_current_user_sid()
        if sid:
            try:
                subprocess.run(
                    ["icacls", abs_path, "/grant", f"*{sid}:(F)"],
                    capture_output=True,
                    timeout=5,
                    creationflags=0x08000000,
                )
            except Exception:
                pass
        try:
            import ctypes
            ctypes.windll.kernel32.SetFileAttributesW(abs_path, 0x80)  # FILE_ATTRIBUTE_NORMAL
        except Exception:
            pass

    try:
        os.chmod(abs_path, 0o600)
    except Exception:
        pass

    try:
        with open(abs_path, "r+b"):
            return True
    except Exception:
        return False


def set_secure_file_permissions(file_path: str) -> None:
    """
    将包含凭据/Token 的敏感文件权限限制为仅当前用户（及系统/管理员）可读写。
    Windows 下使用精确用户 SID（*S-1-5-...）设置 ACL，并在设置后立即自检读写可用性；
    若出现任何异常立即回退为默认继承权限（/reset），防止误锁文件。
    """
    if not file_path:
        return
    abs_path = _strip_long_path_prefix(os.path.abspath(file_path))
    if not os.path.exists(abs_path):
        return
    try:
        os.chmod(abs_path, 0o600)
        if os.name == 'nt':
            sid = _get_windows_current_user_sid()
            if not sid:
                return
            res = subprocess.run(
                [
                    "icacls", abs_path,
                    "/inheritance:r",
                    "/grant:r", f"*{sid}:(F)",
                    "/grant", "*S-1-5-18:(F)",      # NT AUTHORITY\SYSTEM
                    "/grant", "*S-1-5-32-544:(F)",  # BUILTIN\Administrators
                ],
                capture_output=True,
                timeout=5,
                creationflags=0x08000000,
            )
            need_reset = (res.returncode != 0)
            if not need_reset:
                try:
                    with open(abs_path, "r+b"):
                        pass
                except Exception:
                    need_reset = True
            if need_reset:
                subprocess.run(
                    ["icacls", abs_path, "/reset"],
                    capture_output=True,
                    timeout=5,
                    creationflags=0x08000000,
                )
    except Exception:
        if os.name == 'nt':
            try:
                subprocess.run(
                    ["icacls", abs_path, "/reset"],
                    capture_output=True,
                    timeout=5,
                    creationflags=0x08000000,
                )
            except Exception:
                pass


def sanitize_csv_field(value):
    """
    防止 CSV 公式注入（CSV Injection）：对以 =, +, -, @, Tab, CR 开头的字符串添加单引号前缀。
    """
    if isinstance(value, str) and value and value[0] in ('=', '+', '-', '@', '\t', '\r'):
        return "'" + value
    return value

