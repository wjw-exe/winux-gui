#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Winux GUI v4.6 - 简易文件管理器
=================================
基于 PySide6 的双面板文件管理器，全中文界面。
修复: 鼠标快速滚动导致未响应 (debounce + 目录统计缓存 + 延迟加载)
修复: QFileSystemModel 信号名 (使用 rowsAboutToBeRemoved)
修复: 包管理器搜索结果提取 Id 列，安装/卸载使用正确的包标识符
修复: ILabel -> QLabel (NameError 修复)
"""

import sys
import os
import platform
import shutil
import subprocess
import re
import json
from datetime import datetime
from enum import Enum

import requests
from bs4 import BeautifulSoup
from PySide6 import QtWidgets, QtCore
from PySide6.QtCore import (
    Qt, QDir, QFileInfo, QSettings, QThread, Signal, QObject,
    QSortFilterProxyModel, QTimer
)
from PySide6.QtGui import QAction, QKeySequence, QShortcut, QFont
from PySide6.QtWidgets import (
    QApplication, QMainWindow, QSplitter, QListView,
    QFileSystemModel, QVBoxLayout, QHBoxLayout, QWidget, QLabel,
    QStatusBar, QMenuBar, QMenu, QToolBar, QPushButton,
    QComboBox, QCheckBox, QMessageBox, QInputDialog, QLineEdit,
    QDialog, QTextEdit, QPlainTextEdit, QFileDialog, QFormLayout,
    QDialogButtonBox, QTabWidget, QTreeView, QListWidget, QListWidgetItem,
    QProgressBar, QDockWidget, QGroupBox, QGridLayout, QFrame,
    QTableWidget, QTableWidgetItem, QHeaderView
)

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
try:
    import html2text_core
except ImportError:
    html2text_core = None


APP_NAME = "Winux 文件管理器"
APP_VERSION = "4.6"


# ============================================================
#  工具函数
# ============================================================

def format_size(size_bytes):
    if size_bytes < 1024:
        return f"{size_bytes} 字节"
    size = size_bytes / 1024
    if size < 1024:
        return f"{size:.1f} KB"
    size /= 1024
    if size < 1024:
        return f"{size:.1f} MB"
    size /= 1024
    if size < 1024:
        return f"{size:.1f} GB"
    size /= 1024
    return f"{size:.1f} TB"


def format_time(ts):
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M")


def time_str():
    return datetime.now().strftime("%H:%M:%S")


def safe_html_to_text(html, url=""):
    if html2text_core is not None:
        try:
            return html2text_core.html_to_plain_text(html, url=url)
        except Exception as e:
            return f"[解析错误: {type(e).__name__}: {e}]"
    try:
        soup = BeautifulSoup(html, "html.parser")
        for tag in soup(["script", "style", "noscript", "head"]):
            tag.decompose()
        text = soup.get_text("\n")
        text = re.sub(r"\n{3,}", "\n\n", text).strip()
        if not text:
            return "[未能提取到可见文本]"
        if url:
            text = f"来源: {url}\n{'=' * 60}\n\n" + text
        return text
    except Exception as e:
        return f"[解析失败: {e}]"


def run_cmd(cmd, timeout=60, cwd=None):
    try:
        result = subprocess.run(
            cmd, capture_output=True, timeout=timeout, cwd=cwd,
            encoding='utf-8', errors='replace', shell=False
        )
        return result.returncode, result.stdout, result.stderr
    except subprocess.TimeoutExpired:
        return -1, "", "命令执行超时"
    except Exception as e:
        return -1, "", f"执行错误: {type(e).__name__}: {e}"


def run_cmd_streaming(cmd, callback=None, timeout=120, cwd=None):
    try:
        proc = subprocess.Popen(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            cwd=cwd, encoding='utf-8', errors='replace', shell=False
        )
        output = []
        for line in proc.stdout:
            line = line.rstrip('\n').rstrip('\r')
            output.append(line)
            if callback:
                callback(line)
        proc.wait(timeout=timeout)
        return proc.returncode, '\n'.join(output), ""
    except subprocess.TimeoutExpired:
        try:
            proc.kill()
        except Exception:
            pass
        return -1, "", "命令执行超时"
    except Exception as e:
        return -1, "", f"执行错误: {type(e).__name__}: {e}"


# ============================================================
#  剪贴板
# ============================================================

class Clipboard:
    def __init__(self):
        self.clear()

    def clear(self):
        self.items = []
        self.operation = None
        self.source_panel = None

    def set(self, items, operation, source_panel=None):
        self.items = list(items)
        self.operation = operation
        self.source_panel = source_panel

    def has_data(self):
        return len(self.items) > 0

    def is_cross_panel(self, current_panel):
        if not self.source_panel or not current_panel:
            return False
        return self.source_panel != current_panel


clipboard = Clipboard()


# ============================================================
#  后台任务线程
# ============================================================

class TaskType(Enum):
    COPY = "复制"
    MOVE = "移动"
    DELETE = "删除"
    SEARCH = "搜索"
    FETCH_URL = "抓取网页"
    PKG_SEARCH = "搜索软件包"
    PKG_INSTALL = "安装软件包"
    PKG_UNINSTALL = "卸载软件包"
    PKG_UPDATE = "更新软件包"
    PKG_LIST = "列出已安装"


class FileTaskWorker(QThread):
    progress = Signal(int, int, str)
    log = Signal(str, str)
    finished_ok = Signal(bool, str)

    def __init__(self, task_type, items, dest_dir=None, parent=None):
        super().__init__(parent)
        self.task_type = task_type
        self.items = items
        self.dest_dir = dest_dir
        self._cancelled = False

    def cancel(self):
        self._cancelled = True

    def run(self):
        total = len(self.items)
        success_count = 0
        fail_count = 0
        errors = []
        for i, src in enumerate(self.items):
            if self._cancelled:
                self.log.emit("WARN", f"任务已取消，已处理 {success_count}/{total}")
                break
            try:
                base = os.path.basename(src)
                op_name = self.task_type.value
                if self.task_type == TaskType.DELETE:
                    self.log.emit("INFO", f"[{op_name}] {src}")
                    if os.path.isdir(src):
                        shutil.rmtree(src)
                    else:
                        os.remove(src)
                    self.log.emit("INFO", f"  已删除: {base}")
                elif self.task_type in (TaskType.COPY, TaskType.MOVE):
                    dst = os.path.join(self.dest_dir, base)
                    if os.path.exists(dst):
                        stem, ext = os.path.splitext(base)
                        counter = 1
                        while os.path.exists(dst):
                            dst = os.path.join(self.dest_dir, f"{stem}_{counter}{ext}")
                            counter += 1
                    self.log.emit("INFO", f"[{op_name}] {base} -> {dst}")
                    if self.task_type == TaskType.COPY:
                        if os.path.isdir(src):
                            shutil.copytree(src, dst)
                        else:
                            shutil.copy2(src, dst)
                    else:
                        shutil.move(src, dst)
                    self.log.emit("INFO", f"  完成: {os.path.basename(dst)}")
                success_count += 1
            except OSError as e:
                fail_count += 1
                err_msg = f"  失败: {e}"
                self.log.emit("ERROR", err_msg)
                errors.append(err_msg)
            except Exception as e:
                fail_count += 1
                err_msg = f"  失败: {type(e).__name__}: {e}"
                self.log.emit("ERROR", err_msg)
                errors.append(err_msg)
            self.progress.emit(i + 1, total, base)
        msg = f"{self.task_type.value}完成: 成功 {success_count}, 失败 {fail_count}"
        if fail_count > 0:
            msg += "\n错误:\n" + "\n".join(errors[:5])
        self.finished_ok.emit(fail_count == 0, msg)


class SearchWorker(QThread):
    found = Signal(str, str, int)
    log = Signal(str, str)
    finished_ok = Signal(int)

    def __init__(self, root, keyword, parent=None):
        super().__init__(parent)
        self.root = root
        self.keyword = keyword.lower()
        self._cancelled = False

    def cancel(self):
        self._cancelled = True

    def run(self):
        count = 0
        self.log.emit("INFO", f"开始搜索: '{self.keyword}' 从 {self.root}")
        try:
            for dirpath, dirnames, filenames in os.walk(self.root):
                if self._cancelled:
                    break
                for d in dirnames:
                    if self.keyword in d.lower():
                        full = os.path.join(dirpath, d)
                        self.found.emit(full, "dir", 0)
                        count += 1
                for f in filenames:
                    if self._cancelled:
                        break
                    if self.keyword in f.lower():
                        full = os.path.join(dirpath, f)
                        try:
                            sz = os.path.getsize(full)
                        except OSError:
                            sz = 0
                        self.found.emit(full, "file", sz)
                        count += 1
        except Exception as e:
            self.log.emit("ERROR", f"搜索出错: {e}")
        self.log.emit("INFO", f"搜索结束，共找到 {count} 项")
        self.finished_ok.emit(count)


class FetchUrlWorker(QThread):
    log = Signal(str, str)
    progress = Signal(int, int, str)
    finished_ok = Signal(bool, str)

    def __init__(self, url, parent=None):
        super().__init__(parent)
        self.url = url
        self._cancelled = False

    def cancel(self):
        self._cancelled = True

    def _detect_and_fix_encoding(self, resp):
        if resp.encoding and resp.encoding.lower() not in ("iso-8859-1", "latin-1"):
            return resp.text
        try:
            meta_soup = BeautifulSoup(resp.content[:2000], "html.parser")
            for meta in meta_soup.find_all("meta"):
                charset = meta.get("charset")
                if charset:
                    enc = charset.strip().lower()
                    if enc not in ("iso-8859-1", "latin-1", "latin1"):
                        resp.encoding = enc
                        return resp.text
                if meta.get("http-equiv", "").lower() == "content-type":
                    content = meta.get("content", "")
                    m = re.search(r'charset=["\s]*([\w\-]+)', content, re.I)
                    if m:
                        enc = m.group(1).strip().lower()
                        if enc not in ("iso-8859-1", "latin-1", "latin1"):
                            resp.encoding = enc
                            return resp.text
        except Exception:
            pass
        if resp.apparent_encoding and resp.apparent_encoding.lower() not in ("iso-8859-1", "latin-1"):
            resp.encoding = resp.apparent_encoding
        else:
            resp.encoding = "utf-8"
        return resp.text

    def run(self):
        url = self.url.strip()
        self.log.emit("INFO", f"开始抓取: {url}")
        self.progress.emit(0, 2, "连接中...")
        try:
            if not re.match(r"^[a-zA-Z]+://", url):
                url = "https://" + url
            headers = {
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
                "Accept": "text/html,application/xhtml+xml,*/*",
                "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
            }
            resp = requests.get(url, headers=headers, timeout=15, allow_redirects=True, verify=True)
            resp.raise_for_status()
            html = self._detect_and_fix_encoding(resp)
            self.progress.emit(1, 2, "解析HTML...")
            if self._cancelled:
                self.finished_ok.emit(False, "已取消")
                return
            text = safe_html_to_text(html, url=url)
            if self._cancelled:
                self.finished_ok.emit(False, "已取消")
                return
            self.progress.emit(2, 2, "完成")
            self.log.emit("INFO", f"抓取成功: {len(text)} 字符")
            self.finished_ok.emit(True, text)
        except requests.exceptions.Timeout:
            self.log.emit("ERROR", f"抓取超时: {url}")
            self.finished_ok.emit(False, f"错误: 连接超时\n\nURL: {url}")
        except requests.exceptions.ConnectionError as e:
            self.log.emit("ERROR", f"连接失败: {e}")
            self.finished_ok.emit(False, f"错误: 无法连接到服务器\n\nURL: {url}")
        except requests.exceptions.HTTPError as e:
            code = e.response.status_code if e.response else "?"
            reason = e.response.reason if e.response else ""
            self.log.emit("ERROR", f"HTTP 错误 {code}: {url}")
            self.finished_ok.emit(False, f"错误: HTTP {code} {reason}\n\nURL: {url}")
        except requests.exceptions.SSLError as e:
            self.log.emit("ERROR", f"SSL 错误: {e}")
            self.finished_ok.emit(False, f"错误: SSL 证书验证失败\n\nURL: {url}")
        except Exception as e:
            self.log.emit("ERROR", f"抓取异常 {type(e).__name__}: {e}")
            self.finished_ok.emit(False, f"错误: {type(e).__name__}: {e}")


# ============================================================
#  包管理器后端
# ============================================================

class PackageInfo:
    """软件包信息数据类"""
    def __init__(self, name="", pkg_id="", version="", description=""):
        self.name = name
        self.pkg_id = pkg_id or name
        self.version = version
        self.description = description

    def display_id(self):
        return self.pkg_id if self.pkg_id else self.name


class PackageManager:
    def __init__(self):
        self.system = platform.system().lower()
        self.manager = self._detect_manager()
        self.name = self.manager or "unknown"

    def _detect_manager(self):
        if self.system == "windows":
            for cmd in ["winget", "choco", "scoop"]:
                if shutil.which(cmd):
                    return cmd
            return None
        elif self.system == "linux":
            for cmd in ["apt", "apt-get", "dnf", "yum", "pacman", "zypper", "apk"]:
                if shutil.which(cmd):
                    return cmd if cmd != "apt-get" else "apt"
            return None
        elif self.system == "darwin":
            return "brew" if shutil.which("brew") else None
        return None

    def is_available(self):
        return self.manager is not None

    def _build_search_cmd(self, query):
        m = self.manager
        if m == "winget": return ["winget", "search", "--name", query]
        if m == "choco": return ["choco", "search", query, "-y", "--limit", "50"]
        if m == "scoop": return ["scoop", "search", query]
        if m == "apt": return ["apt-cache", "search", query]
        if m in ("dnf", "yum"): return [m, "search", query]
        if m == "pacman": return ["pacman", "-Ss", query]
        if m == "zypper": return ["zypper", "search", query]
        if m == "apk": return ["apk", "search", query]
        if m == "brew": return ["brew", "search", query]
        return None

    def _build_install_cmd(self, pkg_id):
        m = self.manager
        if m == "winget": return ["winget", "install", "--id", pkg_id, "--silent", "--accept-package-agreements", "--accept-source-agreements"]
        if m == "choco": return ["choco", "install", pkg_id, "-y"]
        if m == "scoop": return ["scoop", "install", pkg_id]
        if m == "apt": return ["sudo", "apt-get", "install", "-y", pkg_id]
        if m in ("dnf", "yum"): return ["sudo", m, "install", "-y", pkg_id]
        if m == "pacman": return ["sudo", "pacman", "-S", "--noconfirm", pkg_id]
        if m == "zypper": return ["sudo", "zypper", "install", "-y", pkg_id]
        if m == "apk": return ["sudo", "apk", "add", pkg_id]
        if m == "brew": return ["brew", "install", pkg_id]
        return None

    def _build_uninstall_cmd(self, pkg_id):
        m = self.manager
        if m == "winget": return ["winget", "uninstall", "--id", pkg_id]
        if m == "choco": return ["choco", "uninstall", pkg_id, "-y"]
        if m == "scoop": return ["scoop", "uninstall", pkg_id]
        if m == "apt": return ["sudo", "apt-get", "remove", "-y", pkg_id]
        if m in ("dnf", "yum"): return ["sudo", m, "remove", "-y", pkg_id]
        if m == "pacman": return ["sudo", "pacman", "-R", "--noconfirm", pkg_id]
        if m == "zypper": return ["sudo", "zypper", "remove", "-y", pkg_id]
        if m == "apk": return ["sudo", "apk", "del", pkg_id]
        if m == "brew": return ["brew", "uninstall", pkg_id]
        return None

    def _build_update_all_cmd(self):
        m = self.manager
        if m == "winget": return ["winget", "upgrade", "--all", "--silent"]
        if m == "choco": return ["choco", "upgrade", "all", "-y"]
        if m == "scoop": return ["scoop", "update", "*"]
        if m == "apt": return ["sudo", "apt-get", "upgrade", "-y"]
        if m == "dnf": return ["sudo", "dnf", "upgrade", "-y"]
        if m == "yum": return ["sudo", "yum", "update", "-y"]
        if m == "pacman": return ["sudo", "pacman", "-Syu", "--noconfirm"]
        if m == "zypper": return ["sudo", "zypper", "update", "-y"]
        if m == "apk": return ["sudo", "apk", "upgrade"]
        if m == "brew": return ["brew", "upgrade"]
        return None

    def _build_list_installed_cmd(self):
        m = self.manager
        if m == "winget": return ["winget", "list"]
        if m == "choco": return ["choco", "list", "-l", "-y"]
        if m == "scoop": return ["scoop", "list"]
        if m == "apt": return ["dpkg", "-l"]
        if m in ("dnf", "yum"): return [m, "list", "installed"]
        if m == "pacman": return ["pacman", "-Q"]
        if m == "zypper": return ["zypper", "search", "-i"]
        if m == "apk": return ["apk", "list", "--installed"]
        if m == "brew": return ["brew", "list"]
        return None

    def parse_search_output(self, output):
        results = []
        lines = output.strip().split('\n')
        m = self.manager

        for line in lines:
            line = line.rstrip('\r')
            stripped = line.strip()
            if not stripped:
                continue
            if stripped.startswith(("Name", "名称", "---", "WARNING", "==>", "::", "Listing", "#", "[", "The", "注意", "此")):
                continue
            if re.match(r'^[\-\=\|]+$', stripped):
                continue

            if m == "winget":
                boundaries = list(re.finditer(r'\s{2,}', stripped))
                if len(boundaries) >= 1:
                    first_b = boundaries[0]
                    name = stripped[:first_b.start()].strip()
                    rest = stripped[first_b.end():]
                    rest_boundaries = list(re.finditer(r'\s{2,}', rest))
                    if len(rest_boundaries) >= 2:
                        b1 = rest_boundaries[-1]
                        b2 = rest_boundaries[-2]
                        source = rest[b1.end():].strip()
                        version = rest[b2.end():b1.start()].strip()
                        pkg_id = rest[:b2.start()].strip()
                    elif len(rest_boundaries) == 1:
                        b1 = rest_boundaries[0]
                        right = rest[b1.end():].strip()
                        left = rest[:b1.start()].strip()
                        if re.match(r'^[a-zA-Z]+$', right):
                            source = right
                            vm = re.search(r'([\d][\d\.\-+~:]*)$', left)
                            if vm:
                                version = vm.group(1)
                                pkg_id = left[:vm.start()].strip()
                            else:
                                pkg_id = left
                        else:
                            version = right
                            pkg_id = left
                            source = ""
                    else:
                        pkg_id = rest.strip()
                        version = ""
                        source = ""
                    if not pkg_id:
                        pkg_id = name
                    if name and pkg_id and not name.startswith("["):
                        results.append(PackageInfo(name=name, pkg_id=pkg_id, version=version, description=source))

            elif m == "apt":
                if "/" in stripped and not stripped.startswith(("Sorting", "Package")):
                    parts = stripped.split()
                    if parts:
                        name_with_repo = parts[0]
                        name = name_with_repo.split("/")[0] if "/" in name_with_repo else name_with_repo
                        version = parts[1] if len(parts) > 1 else ""
                        results.append(PackageInfo(name=name, pkg_id=name, version=version, description=""))
                elif " - " in stripped:
                    p = stripped.split(" - ", 1)
                    name = p[0].strip()
                    desc = p[1].strip()
                    results.append(PackageInfo(name=name, pkg_id=name, version="", description=desc))

            elif m in ("dnf", "yum"):
                if ":" in stripped and not stripped.startswith(("Last", "=", "已")):
                    parts = stripped.split(":", 1)
                    name = parts[0].strip()
                    desc = parts[1].strip() if len(parts) > 1 else ""
                    results.append(PackageInfo(name=name, pkg_id=name, version="", description=desc))

            elif m == "pacman":
                if "/" in stripped:
                    clean = re.sub(r'\[.*?\]', '', stripped).strip()
                    parts = clean.split(None, 2)
                    if len(parts) >= 2:
                        nv = parts[0].split("/")
                        name = nv[1] if len(nv) == 2 else parts[0]
                        version = parts[1]
                        desc = parts[2].strip() if len(parts) > 2 else ""
                        results.append(PackageInfo(name=name, pkg_id=name, version=version, description=desc))

            elif m == "brew":
                results.append(PackageInfo(name=stripped, pkg_id=stripped))

            elif m == "choco":
                if "|" in stripped:
                    parts = stripped.split("|")
                    if len(parts) >= 2:
                        results.append(PackageInfo(name=parts[0].strip(), pkg_id=parts[0].strip(), version=parts[1].strip()))
                elif stripped:
                    results.append(PackageInfo(name=stripped, pkg_id=stripped))

            elif m == "scoop":
                parts = stripped.split(None, 1)
                if parts:
                    results.append(PackageInfo(name=parts[0].strip(), pkg_id=parts[0].strip(), description=parts[1].strip() if len(parts)>1 else ""))
            else:
                results.append(PackageInfo(name=stripped, pkg_id=stripped))

        seen = set()
        unique = []
        for info in results:
            key = info.pkg_id.lower()
            if key not in seen:
                seen.add(key)
                unique.append(info)
        return unique[:100]

    def parse_installed_output(self, output):
        m = self.manager
        results = []
        lines = output.strip().split('\n')

        for line in lines:
            line = line.rstrip('\r').strip()
            if not line:
                continue
            if line.startswith(("Desired", "名称", "Name", "|", "====", "---", "WARNING", "==>", "::", "Listing", "#", "[", "The")):
                continue
            if re.match(r'^[\-\=\|]+$', line):
                continue

            if m == "winget":
                parts = re.split(r'\s{2,}', line)
                if len(parts) >= 2 and not parts[0].startswith("["):
                    results.append(PackageInfo(name=parts[0].strip(), pkg_id=parts[1].strip(), version=parts[2].strip() if len(parts)>2 else ""))
            elif m == "apt":
                if line.startswith("ii"):
                    parts = line.split(None, 4)
                    if len(parts) >= 3:
                        results.append(PackageInfo(name=parts[1].strip(), pkg_id=parts[1].strip(), version=parts[2].strip(), description=parts[4].strip() if len(parts)>4 else ""))
            elif m in ("dnf", "yum"):
                if not line.startswith(("Installed", "已", "=")):
                    parts = line.split()
                    if len(parts) >= 2:
                        results.append(PackageInfo(name=parts[0].strip(), pkg_id=parts[0].strip(), version=parts[1].strip()))
            elif m == "pacman":
                if "/" in line:
                    parts = line.split()
                    if parts:
                        nv = parts[0].split("/")
                        name = nv[1] if len(nv) == 2 else parts[0]
                        version = parts[1] if len(parts) > 1 else ""
                        desc = " ".join(parts[2:]) if len(parts) > 2 else ""
                        results.append(PackageInfo(name=name, pkg_id=name, version=version, description=desc))
            elif m == "brew":
                results.append(PackageInfo(name=line, pkg_id=line))
            elif m == "choco":
                if "|" in line:
                    parts = line.split("|")
                    if len(parts) >= 2:
                        results.append(PackageInfo(name=parts[0].strip(), pkg_id=parts[0].strip(), version=parts[1].strip()))
            elif m == "scoop":
                results.append(PackageInfo(name=line, pkg_id=line))
            else:
                results.append(PackageInfo(name=line, pkg_id=line))

        seen = set()
        unique = []
        for info in results:
            key = info.pkg_id.lower()
            if key not in seen:
                seen.add(key)
                unique.append(info)
        return unique[:500]


# ============================================================
#  包管理器工作线程
# ============================================================

class PackageWorker(QThread):
    log = Signal(str, str)
    progress = Signal(int, int, str)
    search_result = Signal(object)
    finished_ok = Signal(bool, str)

    def __init__(self, operation, pkg_manager, query="", parent=None):
        super().__init__(parent)
        self.operation = operation
        self.pm = pkg_manager
        self.query = query
        self._cancelled = False

    def cancel(self):
        self._cancelled = True

    def run(self):
        op_name = self.operation.value
        self.log.emit("INFO", f"开始{op_name}: {self.query}")
        if self.operation == TaskType.PKG_SEARCH:
            cmd = self.pm._build_search_cmd(self.query)
            if not cmd:
                self.finished_ok.emit(False, "不支持的包管理器")
                return
            self.log.emit("INFO", f"执行: {' '.join(cmd)}")
            code, stdout, stderr = run_cmd(cmd, timeout=60)
            if self._cancelled:
                self.finished_ok.emit(False, "已取消")
                return
            if code != 0 and not stdout:
                self.finished_ok.emit(False, f"搜索失败:\n{stderr[:500]}")
                return
            results = self.pm.parse_search_output(stdout)
            self.log.emit("INFO", f"找到 {len(results)} 个结果")
            for i, info in enumerate(results):
                if self._cancelled:
                    break
                self.search_result.emit(info)
                self.progress.emit(i + 1, len(results), info.name)
            self.finished_ok.emit(True, f"搜索完成，共 {len(results)} 个结果")

        elif self.operation == TaskType.PKG_INSTALL:
            pkg_id = self.query
            cmd = self.pm._build_install_cmd(pkg_id)
            if not cmd:
                self.finished_ok.emit(False, "无法构建安装命令")
                return
            self.log.emit("INFO", f"执行: {' '.join(cmd)}")
            if self.pm.manager in ("apt", "dnf", "yum", "pacman", "zypper", "apk"):
                self.log.emit("WARN", "此操作需要管理员权限 (sudo)")
            code, stdout, stderr = run_cmd(cmd, timeout=600)
            if self._cancelled:
                self.finished_ok.emit(False, "已取消")
                return
            for line in stdout.split('\n')[:100]:
                if line.strip():
                    self.log.emit("INFO", f"  {line.strip()}")
            if code == 0:
                self.finished_ok.emit(True, f"安装成功: {pkg_id}")
            else:
                err_msg = (stderr or stdout)[:500]
                self.finished_ok.emit(False, f"安装失败:\n{err_msg}")

        elif self.operation == TaskType.PKG_UNINSTALL:
            pkg_id = self.query
            cmd = self.pm._build_uninstall_cmd(pkg_id)
            if not cmd:
                self.finished_ok.emit(False, "无法构建卸载命令")
                return
            self.log.emit("INFO", f"执行: {' '.join(cmd)}")
            code, stdout, stderr = run_cmd(cmd, timeout=300)
            if self._cancelled:
                self.finished_ok.emit(False, "已取消")
                return
            for line in stdout.split('\n')[:50]:
                if line.strip():
                    self.log.emit("INFO", f"  {line.strip()}")
            if code == 0:
                self.finished_ok.emit(True, f"卸载成功: {pkg_id}")
            else:
                err_msg = (stderr or stdout)[:500]
                self.finished_ok.emit(False, f"卸载失败:\n{err_msg}")

        elif self.operation == TaskType.PKG_UPDATE:
            cmd = self.pm._build_update_all_cmd()
            if not cmd:
                self.finished_ok.emit(False, "无法构建更新命令")
                return
            self.log.emit("INFO", f"执行: {' '.join(cmd)}")
            self.log.emit("WARN", "更新所有包可能需要较长时间...")
            code, stdout, stderr = run_cmd(cmd, timeout=1800)
            if self._cancelled:
                self.finished_ok.emit(False, "已取消")
                return
            for line in stdout.split('\n')[:100]:
                if line.strip():
                    self.log.emit("INFO", f"  {line.strip()}")
            if code == 0:
                self.finished_ok.emit(True, "系统更新完成")
            else:
                err_msg = (stderr or stdout)[:500]
                self.finished_ok.emit(False, f"更新失败:\n{err_msg}")

        elif self.operation == TaskType.PKG_LIST:
            cmd = self.pm._build_list_installed_cmd()
            if not cmd:
                self.finished_ok.emit(False, "无法获取已安装列表")
                return
            self.log.emit("INFO", f"执行: {' '.join(cmd)}")
            code, stdout, stderr = run_cmd(cmd, timeout=60)
            if self._cancelled:
                self.finished_ok.emit(False, "已取消")
                return
            if code != 0 and not stdout:
                self.finished_ok.emit(False, f"获取失败:\n{stderr[:500]}")
                return
            results = self.pm.parse_installed_output(stdout)
            self.log.emit("INFO", f"已安装 {len(results)} 个包")
            for i, info in enumerate(results):
                if self._cancelled:
                    break
                self.search_result.emit(info)
                self.progress.emit(i + 1, len(results), info.name)
            self.finished_ok.emit(True, f"已加载 {len(results)} 个已安装包")


# ============================================================
#  日志面板
# ============================================================

class LogPanel(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(2, 2, 2, 2)
        layout.setSpacing(2)
        header = QHBoxLayout()
        header.addWidget(QLabel("后台日志"))
        header.addStretch()
        self.clear_btn = QPushButton("清除")
        self.clear_btn.clicked.connect(self._clear)
        header.addWidget(self.clear_btn)
        layout.addLayout(header)
        self.log_view = QPlainTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setFont(QFont("Monospace", 10))
        self.log_view.setMaximumBlockCount(5000)
        layout.addWidget(self.log_view, 1)
        self.progress_label = QLabel("无活动任务")
        self.progress_bar = QProgressBar()
        self.progress_bar.setVisible(False)
        self.cancel_btn = QPushButton("取消任务")
        self.cancel_btn.setVisible(False)
        self.cancel_btn.clicked.connect(self._cancel_task)
        prog = QHBoxLayout()
        prog.addWidget(self.progress_label, 1)
        prog.addWidget(self.progress_bar)
        prog.addWidget(self.cancel_btn)
        layout.addLayout(prog)
        self._current_worker = None

    def _clear(self):
        self.log_view.clear()

    def _cancel_task(self):
        if self._current_worker:
            self._current_worker.cancel()
            self.log("WARN", "正在取消任务...")

    def set_worker(self, worker):
        self._current_worker = worker
        self.progress_bar.setVisible(True)
        self.progress_bar.setValue(0)
        self.cancel_btn.setVisible(True)
        self.progress_label.setText("任务运行中...")

    def clear_worker(self):
        self._current_worker = None
        self.progress_bar.setVisible(False)
        self.progress_bar.setValue(0)
        self.cancel_btn.setVisible(False)
        self.progress_label.setText("无活动任务")

    def log(self, level, message):
        line = f"[{time_str()}] [{level}] {message}"
        self.log_view.appendPlainText(line)
        sb = self.log_view.verticalScrollBar()
        sb.setValue(sb.maximum())

    def on_progress(self, current, total, name):
        self.progress_bar.setMaximum(total if total > 0 else 1)
        self.progress_bar.setValue(current)
        self.progress_label.setText(f"进度: {current}/{total} - {name}")

    def on_finished(self, success, message):
        self.log("INFO" if success else "ERROR", message)
        self.clear_worker()


# ============================================================
#  全局文件搜索面板
# ============================================================

class SearchPanel(QWidget):
    item_activated = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(2, 2, 2, 2)
        layout.setSpacing(2)
        bar = QHBoxLayout()
        bar.addWidget(QLabel("搜索:"))
        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText("输入文件名关键字...")
        self.search_input.returnPressed.connect(self._start_search)
        bar.addWidget(self.search_input, 1)
        self.search_btn = QPushButton("搜索")
        self.search_btn.clicked.connect(self._start_search)
        bar.addWidget(self.search_btn)
        self.stop_btn = QPushButton("停止")
        self.stop_btn.clicked.connect(self._stop_search)
        self.stop_btn.setEnabled(False)
        bar.addWidget(self.stop_btn)
        layout.addLayout(bar)
        root = QHBoxLayout()
        root.addWidget(QLabel("目录:"))
        self.root_input = QLineEdit(QDir.homePath())
        root.addWidget(self.root_input, 1)
        self.browse_btn = QPushButton("浏览")
        self.browse_btn.clicked.connect(self._browse_root)
        root.addWidget(self.browse_btn)
        layout.addLayout(root)
        self.result_label = QLabel("未搜索")
        layout.addWidget(self.result_label)
        self.result_list = QListWidget()
        self.result_list.itemDoubleClicked.connect(self._on_item_activated)
        layout.addWidget(self.result_list, 1)
        self._worker = None
        self._log_callback = None

    def _browse_root(self):
        p = QFileDialog.getExistingDirectory(self, "选择搜索目录", self.root_input.text())
        if p:
            self.root_input.setText(p)

    def _start_search(self):
        kw = self.search_input.text().strip()
        root = self.root_input.text().strip()
        if not kw or not os.path.isdir(root):
            QMessageBox.warning(self, "错误", "请输入关键字并选择有效目录")
            return
        self._stop_search()
        self.result_list.clear()
        self.result_label.setText(f"搜索中: '{kw}' ...")
        self.search_btn.setEnabled(False)
        self.stop_btn.setEnabled(True)
        self._worker = SearchWorker(root, kw)
        self._worker.found.connect(self._on_found)
        self._worker.log.connect(self._on_log)
        self._worker.finished_ok.connect(self._on_finished)
        self._worker.start()

    def _stop_search(self):
        if self._worker and self._worker.isRunning():
            self._worker.cancel()
            self._worker.wait(3000)
        self.search_btn.setEnabled(True)
        self.stop_btn.setEnabled(False)

    def _on_found(self, path, ftype, size):
        icon = "[DIR] " if ftype == "dir" else "[FILE]"
        sz = "" if ftype == "dir" else f" ({format_size(size)})"
        item = QListWidgetItem(f"{icon} {path}{sz}")
        item.setData(Qt.UserRole, path)
        self.result_list.addItem(item)

    def _on_log(self, level, msg):
        if self._log_callback:
            self._log_callback(level, msg)

    def _on_finished(self, count):
        self.result_label.setText(f"搜索完成，共 {count} 项")
        self.search_btn.setEnabled(True)
        self.stop_btn.setEnabled(False)
        self._worker = None

    def _on_item_activated(self, item):
        p = item.data(Qt.UserRole)
        if p:
            self.item_activated.emit(p)

    def set_log_callback(self, cb):
        self._log_callback = cb

    def shutdown(self):
        self._stop_search()


# ============================================================
#  纯文本网络浏览器
# ============================================================

class TextBrowser(QWidget):
    log_signal = Signal(str, str)

    def __init__(self, parent=None):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(2, 2, 2, 2)
        layout.setSpacing(2)
        self.title_label = QLabel("文本浏览器 (未浏览)")
        layout.addWidget(self.title_label)
        bar = QHBoxLayout()
        bar.addWidget(QLabel("网址:"))
        self.url_input = QLineEdit()
        self.url_input.setPlaceholderText("输入网址，如 baidu.com")
        self.url_input.returnPressed.connect(self._start_fetch)
        bar.addWidget(self.url_input, 1)
        self.go_btn = QPushButton("转到")
        self.go_btn.clicked.connect(self._start_fetch)
        bar.addWidget(self.go_btn)
        self.stop_btn = QPushButton("停止")
        self.stop_btn.setEnabled(False)
        self.stop_btn.clicked.connect(self._stop_fetch)
        bar.addWidget(self.stop_btn)
        layout.addLayout(bar)
        self.text_view = QPlainTextEdit()
        self.text_view.setReadOnly(True)
        self.text_view.setFont(QFont("Monospace", 11))
        self.text_view.setLineWrapMode(QPlainTextEdit.WidgetWidth)
        layout.addWidget(self.text_view, 1)
        self.info_label = QLabel("")
        layout.addWidget(self.info_label)
        self.current_url = ""
        self._worker = None
        self._max_chars = 200000

    def load_url(self, url):
        if not url:
            return
        self.url_input.setText(url)
        self._start_fetch()

    def clear(self):
        self.current_url = ""
        self.text_view.clear()
        self.title_label.setText("文本浏览器 (未浏览)")
        self.info_label.setText("")

    def _start_fetch(self):
        url = self.url_input.text().strip()
        if not url:
            return
        self._stop_fetch(quiet=True)
        self.text_view.clear()
        self.title_label.setText(f"正在加载: {url} ...")
        self.info_label.setText("连接中...")
        self.go_btn.setEnabled(False)
        self.stop_btn.setEnabled(True)
        self._worker = FetchUrlWorker(url)
        self._worker.log.connect(self._on_log)
        self._worker.progress.connect(self._on_progress)
        self._worker.finished_ok.connect(self._on_finished)
        self._worker.start()

    def _stop_fetch(self, quiet=False):
        if self._worker is not None:
            w = self._worker
            self._worker = None
            w.cancel()
            w.wait(3000)
            try:
                w.deleteLater()
            except Exception:
                pass
            if not quiet:
                self.info_label.setText("已取消")
                self.title_label.setText("文本浏览器 (已取消)")
        self.go_btn.setEnabled(True)
        self.stop_btn.setEnabled(False)

    def _on_log(self, level, msg):
        self.log_signal.emit(level, f"[浏览器] {msg}")

    def _on_progress(self, c, t, n):
        self.info_label.setText(f"状态: {n}")

    def _on_finished(self, success, result_text):
        self.go_btn.setEnabled(True)
        self.stop_btn.setEnabled(False)
        if self._worker is None:
            return
        self._worker = None
        url = self.url_input.text().strip()
        self.current_url = url
        if success:
            display = result_text[:self._max_chars]
            if len(result_text) > self._max_chars:
                display += f"\n\n[内容过长，仅显示前 {format_size(self._max_chars)}]"
            self.text_view.setPlainText(display)
            first = next((l.strip() for l in display.split("\n")
                          if l.strip() and not l.startswith("=") and not l.startswith("-")), "")
            if len(first) > 80:
                first = first[:80] + "..."
            self.title_label.setText(f"已加载: {first or url}")
            self.info_label.setText(f"来源: {url} | 字符数: {len(result_text)}")
        else:
            self.text_view.setPlainText(result_text)
            self.title_label.setText(f"加载失败: {url}")

    def shutdown(self):
        self._stop_fetch(quiet=True)


# ============================================================
#  文件面板（含盘符选择 + 防抖滚动优化）
# ============================================================

class FilePanel(QWidget):
    directory_changed = Signal(str)
    file_activated = Signal(str)
    selection_changed = Signal(str)
    search_requested = Signal(str)
    clipboard_source_changed = Signal(str)

    def __init__(self, panel_id, parent=None):
        super().__init__(parent)
        self.panel_id = panel_id
        self.model = QFileSystemModel()
        self.model.setRootPath("")
        self.model.setFilter(QDir.AllEntries | QDir.NoDotAndDotDot)
        self.model.sort(0, Qt.AscendingOrder)
        self.proxy_model = QSortFilterProxyModel()
        self.proxy_model.setSourceModel(self.model)
        self.proxy_model.setFilterCaseSensitivity(Qt.CaseInsensitive)
        self.proxy_model.setRecursiveFilteringEnabled(False)
        self.current_path = QDir.homePath()
        self._search_text = ""

        # 防抖: 目录统计缓存
        self._dir_cache = {}
        self._dir_cache_max = 200
        self._dir_cache_order = []

        # 防抖: selection 变化延迟定时器
        self._sel_timer = QTimer(self)
        self._sel_timer.setSingleShot(True)
        self._sel_timer.setInterval(150)
        self._sel_timer.timeout.connect(self._on_selection_debounced)
        self._pending_sel_path = None

        # 防抖: navigate 延迟定时器
        self._nav_timer = QTimer(self)
        self._nav_timer.setSingleShot(True)
        self._nav_timer.setInterval(80)
        self._nav_timer.timeout.connect(self._do_navigate)
        self._pending_nav_path = None

        # UI
        layout = QVBoxLayout(self)
        layout.setContentsMargins(2, 2, 2, 2)
        layout.setSpacing(2)

        drive_bar = QHBoxLayout()
        drive_bar.addWidget(QLabel("盘符:"))
        self.drive_combo = QComboBox()
        self.drive_combo.setMinimumWidth(80)
        self._populate_drives()
        self.drive_combo.currentIndexChanged.connect(self._on_drive_changed)
        drive_bar.addWidget(self.drive_combo)
        drive_bar.addStretch()
        layout.addLayout(drive_bar)

        self.path_label = QLabel(f"[{self.panel_id}] {self.current_path}")
        layout.addWidget(self.path_label)

        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("搜索当前目录...")
        self.search_edit.textChanged.connect(self._on_search_changed)
        self.search_edit.setClearButtonEnabled(True)
        layout.addWidget(self.search_edit)

        self.clip_label = QLabel("")
        layout.addWidget(self.clip_label)

        self.view = QListView()
        self.view.setModel(self.proxy_model)
        self.view.setRootIndex(self._proxy_index(self.current_path))
        self.view.setSelectionMode(QListView.ExtendedSelection)
        self.view.setAlternatingRowColors(False)
        self.view.setContextMenuPolicy(Qt.CustomContextMenu)
        self.view.setUniformItemSizes(True)
        self.view.setLayoutMode(QListView.Batched)
        self.view.setBatchSize(100)
        self.view.doubleClicked.connect(self._on_double_click)
        self.view.activated.connect(self._on_activated)
        self.view.selectionModel().currentChanged.connect(self._on_selection_changed)
        self.view.customContextMenuRequested.connect(self._on_context_menu)
        layout.addWidget(self.view, 1)

        # 关键修复: rowsAboutToBeRemoved (不是 aboutToRemoveRows)
        self.model.directoryLoaded.connect(self._on_directory_loaded)
        self.model.rowsAboutToBeRemoved.connect(lambda: self._invalidate_cache(self.current_path))

    # ---- 防抖: 目录统计缓存 ----
    def _get_dir_stats(self, path):
        if path in self._dir_cache:
            self._dir_cache_order.remove(path)
            self._dir_cache_order.append(path)
            return self._dir_cache[path]
        try:
            items = os.listdir(path)
            dirs = 0
            files = 0
            total = 0
            for name in items:
                p = os.path.join(path, name)
                if os.path.isdir(p):
                    dirs += 1
                else:
                    files += 1
                    try:
                        total += os.path.getsize(p)
                    except OSError:
                        pass
        except OSError:
            dirs, files, total = 0, 0, 0
        self._dir_cache[path] = (dirs, files, total)
        self._dir_cache_order.append(path)
        if len(self._dir_cache_order) > self._dir_cache_max:
            oldest = self._dir_cache_order.pop(0)
            self._dir_cache.pop(oldest, None)
        return dirs, files, total

    def _invalidate_cache(self, path):
        self._dir_cache.pop(path, None)
        if path in self._dir_cache_order:
            self._dir_cache_order.remove(path)

    def _on_directory_loaded(self, path):
        self._get_dir_stats(path)

    # ---- 防抖: 延迟导航 ----
    def navigate_to(self, path):
        if not os.path.isdir(path):
            return
        self._pending_nav_path = os.path.abspath(path)
        self._nav_timer.start()

    def _do_navigate(self):
        path = self._pending_nav_path
        if not path or not os.path.isdir(path):
            return
        self.current_path = path
        self.view.setRootIndex(self._proxy_index(path))
        self.path_label.setText(f"[{self.panel_id}] {path}")
        self.clear_search()
        cur = os.path.splitdrive(path)[0] or ("/" if not platform.system() == "Windows" else "C:\\")
        for i in range(self.drive_combo.count()):
            if self.drive_combo.itemData(i) == cur and self.drive_combo.currentIndex() != i:
                self.drive_combo.blockSignals(True)
                self.drive_combo.setCurrentIndex(i)
                self.drive_combo.blockSignals(False)
                break
        self.directory_changed.emit(path)
        QTimer.singleShot(0, lambda: self._get_dir_stats(path))

    def go_up(self):
        p = os.path.dirname(self.current_path)
        if p and p != self.current_path:
            self.navigate_to(p)

    # ---- 防抖: selection 变化 ----
    def _on_selection_changed(self, cur, prev):
        if not cur.isValid():
            return
        src = self._source_index(cur)
        path = self.model.filePath(src)
        self._pending_sel_path = path
        self._sel_timer.start()

    def _on_selection_debounced(self):
        if self._pending_sel_path:
            self.selection_changed.emit(self._pending_sel_path)

    # ---- 盘符 ----
    def _populate_drives(self):
        self.drive_combo.clear()
        drives = self._get_drives()
        for d in drives:
            self.drive_combo.addItem(d, d)
        cur = os.path.splitdrive(self.current_path)[0] or ("/" if not platform.system() == "Windows" else "C:\\")
        for i in range(self.drive_combo.count()):
            if self.drive_combo.itemData(i) == cur:
                self.drive_combo.setCurrentIndex(i)
                break

    def _get_drives(self):
        drives = []
        if platform.system() == "Windows":
            for letter in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
                d = f"{letter}:\\"
                if os.path.exists(d):
                    drives.append(d)
        else:
            for c in ["/", "/home", "/tmp", "/mnt", "/media", os.path.expanduser("~")]:
                if os.path.exists(c) and c not in drives:
                    drives.append(c)
        return drives if drives else ["/"]

    def _on_drive_changed(self, index):
        if index < 0:
            return
        d = self.drive_combo.itemData(index)
        if d and os.path.exists(d):
            self.navigate_to(d)

    def _proxy_index(self, path):
        return self.proxy_model.mapFromSource(self.model.index(path))

    def _source_index(self, proxy_index):
        return self.proxy_model.mapToSource(proxy_index)

    def _on_search_changed(self, text):
        self._search_text = text.strip()
        self.proxy_model.setFilterWildcard("*" + self._search_text + "*")
        self.search_requested.emit(self._search_text)

    def clear_search(self):
        self.search_edit.clear()

    def update_clipboard_hint(self):
        if not clipboard.has_data():
            self.clip_label.setText("")
            return
        op_name = "复制" if clipboard.operation == 'copy' else "剪切"
        src_name = clipboard.source_panel or "?"
        count = len(clipboard.items)
        is_cross = clipboard.is_cross_panel(self.panel_id)
        cross_mark = " [跨面板]" if is_cross else ""
        names = ", ".join(os.path.basename(p) for p in clipboard.items[:3])
        if count > 3:
            names += f" 等{count}项"
        prefix = ">>> " if is_cross else ""
        self.clip_label.setText(f"{prefix}待{op_name} ({count}项): {names}  来源: {src_name}面板{cross_mark}")

    # ---- 右键菜单 ----
    def _on_context_menu(self, pos):
        idx = self.view.indexAt(pos)
        has_sel = len(self.view.selectionModel().selectedRows()) > 0
        has_item = idx.isValid()
        menu = QMenu(self)
        a = QAction("打开", self)
        a.setEnabled(has_item)
        a.triggered.connect(lambda: self._handle_selected(idx))
        menu.addAction(a)
        a = QAction("打开方式...", self)
        a.setEnabled(has_item)
        a.triggered.connect(lambda: self._open_with(idx))
        menu.addAction(a)
        menu.addSeparator()
        a = QAction("重命名", self)
        a.setEnabled(has_item)
        a.triggered.connect(lambda: self._rename_item(idx))
        menu.addAction(a)
        a = QAction("复制", self)
        a.setEnabled(has_sel)
        a.triggered.connect(self._copy_selection)
        menu.addAction(a)
        a = QAction("剪切", self)
        a.setEnabled(has_sel)
        a.triggered.connect(self._cut_selection)
        menu.addAction(a)
        a = QAction("粘贴", self)
        a.setEnabled(clipboard.has_data())
        a.triggered.connect(self._paste_here)
        menu.addAction(a)
        menu.addSeparator()
        a = QAction("删除", self)
        a.setEnabled(has_sel)
        a.triggered.connect(lambda: self.parent()._delete_selected())
        menu.addAction(a)
        menu.addSeparator()
        a = QAction("属性", self)
        a.setEnabled(has_item)
        a.triggered.connect(lambda: self._show_properties(idx))
        menu.addAction(a)
        menu.exec(self.view.mapToGlobal(pos))

    def _handle_selected(self, proxy_index):
        if not proxy_index.isValid():
            return
        src = self._source_index(proxy_index)
        p = self.model.filePath(src)
        self._handle_path(p)

    def _handle_path(self, path):
        if QFileInfo(path).isDir():
            self.navigate_to(path)
        else:
            self.file_activated.emit(path)

    def _open_with(self, proxy_index):
        if not proxy_index.isValid():
            return
        src = self._source_index(proxy_index)
        path = self.model.filePath(src)
        prog, ok = QInputDialog.getText(self, "打开方式", "输入要用来打开的程序名称:")
        if ok and prog.strip():
            try:
                subprocess.Popen([prog.strip(), path])
            except Exception as e:
                QMessageBox.warning(self, "错误", f"无法启动程序:\n{e}")

    def _rename_item(self, proxy_index):
        if not proxy_index.isValid():
            return
        src = self._source_index(proxy_index)
        old = self.model.filePath(src)
        old_name = os.path.basename(old)
        new_name, ok = QInputDialog.getText(self, "重命名", "新名称:", text=old_name)
        if ok and new_name.strip() and new_name != old_name:
            try:
                os.rename(old, os.path.join(os.path.dirname(old), new_name.strip()))
                self.refresh()
            except OSError as e:
                QMessageBox.warning(self, "错误", f"重命名失败:\n{e}")

    def _copy_selection(self):
        paths = self._selected_source_paths()
        if paths:
            clipboard.set(paths, 'copy', source_panel=self.panel_id)
            self.clipboard_source_changed.emit(self.panel_id)

    def _cut_selection(self):
        paths = self._selected_source_paths()
        if paths:
            clipboard.set(paths, 'cut', source_panel=self.panel_id)
            self.clipboard_source_changed.emit(self.panel_id)

    def _paste_here(self):
        if not clipboard.has_data():
            return
        self.parent()._paste_with_thread(list(clipboard.items), clipboard.operation, self.current_path, self.panel_id)

    def _selected_source_paths(self):
        return [self.model.filePath(self._source_index(i)) for i in self.view.selectionModel().selectedRows()]

    def _show_properties(self, proxy_index):
        if not proxy_index.isValid():
            return
        src = self._source_index(proxy_index)
        path = self.model.filePath(src)
        info = QFileInfo(path)
        d = QDialog(self)
        d.setWindowTitle("属性")
        d.setMinimumWidth(350)
        fl = QFormLayout(d)
        fl.addRow("名称:", QLabel(info.fileName()))
        fl.addRow("路径:", QLabel(info.absoluteFilePath()))
        fl.addRow("类型:", QLabel("文件夹" if info.isDir() else "文件"))
        fl.addRow("大小:", QLabel(format_size(info.size())))
        try:
            fl.addRow("创建时间:", QLabel(format_time(info.birthTime().toSecsSinceEpoch())))
        except Exception:
            fl.addRow("创建时间:", QLabel("未知"))
        fl.addRow("修改时间:", QLabel(format_time(info.lastModified().toSecsSinceEpoch())))
        perms = [s for s, fn in [("读", info.isReadable), ("写", info.isWritable), ("执行", info.isExecutable)] if fn()]
        fl.addRow("权限:", QLabel("/".join(perms) if perms else "无"))
        btns = QDialogButtonBox(QDialogButtonBox.Ok)
        btns.accepted.connect(d.accept)
        fl.addRow(btns)
        d.exec()

    def _on_double_click(self, idx):
        self._handle_selected(idx)

    def _on_activated(self, idx):
        self._handle_selected(idx)

    def set_show_hidden(self, show):
        f = QDir.AllEntries | QDir.NoDotAndDotDot | (QDir.Hidden if show else 0)
        self.model.setFilter(f)

    def set_sort_mode(self, mode):
        col = {'name': 0, 'size': 1, 'type': 2, 'time': 3}.get(mode, 0)
        self.model.sort(col, Qt.AscendingOrder)

    def get_current_path(self):
        return self.current_path

    def get_selected_paths(self):
        return self._selected_source_paths()

    def get_current_item_path(self):
        idx = self.view.selectionModel().currentIndex()
        return self.model.filePath(self._source_index(idx)) if idx.isValid() else None

    def refresh(self):
        self._invalidate_cache(self.current_path)
        self.view.setRootIndex(self._proxy_index(self.current_path))
        self._populate_drives()
        QTimer.singleShot(0, lambda: self.model.refresh(self.model.index(self.current_path)))


# ============================================================
#  包管理器面板
# ============================================================

class PackageManagerPanel(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.pm = PackageManager()
        self._worker = None
        self._log_callback = None
        self._initialized = False
        self._packages = []

        layout = QVBoxLayout(self)
        layout.setContentsMargins(2, 2, 2, 2)
        layout.setSpacing(2)

        sb = QHBoxLayout()
        self.status_label = QLabel("检测包管理器中...")
        sb.addWidget(self.status_label)
        sb.addStretch()
        self.refresh_btn = QPushButton("刷新已安装")
        self.refresh_btn.clicked.connect(self._load_installed)
        sb.addWidget(self.refresh_btn)
        layout.addLayout(sb)

        sbar = QHBoxLayout()
        sbar.addWidget(QLabel("搜索:"))
        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText("输入软件名称关键字...")
        self.search_input.returnPressed.connect(self._search_packages)
        sbar.addWidget(self.search_input, 1)
        self.search_btn = QPushButton("搜索")
        self.search_btn.clicked.connect(self._search_packages)
        sbar.addWidget(self.search_btn)
        layout.addLayout(sbar)

        self.result_table = QTableWidget(0, 3)
        self.result_table.setHorizontalHeaderLabels(["包名", "版本", "描述"])
        self.result_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeToContents)
        self.result_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeToContents)
        self.result_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.Stretch)
        self.result_table.setSelectionBehavior(QTableWidget.SelectRows)
        self.result_table.setSelectionMode(QTableWidget.SingleSelection)
        self.result_table.setEditTriggers(QTableWidget.NoEditTriggers)
        layout.addWidget(self.result_table, 1)

        bb = QHBoxLayout()
        self.install_btn = QPushButton("安装选中")
        self.install_btn.clicked.connect(self._install_selected)
        bb.addWidget(self.install_btn)
        self.uninstall_btn = QPushButton("卸载选中")
        self.uninstall_btn.clicked.connect(self._uninstall_selected)
        bb.addWidget(self.uninstall_btn)
        bb.addStretch()
        self.update_all_btn = QPushButton("更新所有包")
        self.update_all_btn.clicked.connect(self._update_all)
        bb.addWidget(self.update_all_btn)
        layout.addLayout(bb)

        self.output_view = QPlainTextEdit()
        self.output_view.setReadOnly(True)
        self.output_view.setFont(QFont("Monospace", 10))
        self.output_view.setMaximumBlockCount(2000)
        self.output_view.setMaximumHeight(150)
        layout.addWidget(self.output_view)

    def set_log_callback(self, cb):
        if self._initialized:
            self._log_callback = cb
            return
        self._log_callback = cb
        self._initialized = True
        self._init_status()

    def _init_status(self):
        if self.pm.is_available():
            self.status_label.setText(f"包管理器: {self.pm.manager} (已就绪)")
            self._log("INFO", f"检测到包管理器: {self.pm.manager}")
            self._load_installed()
        else:
            self.status_label.setText("未检测到支持的包管理器")
            self._log("WARN", "未检测到 winget/choco/scoop/apt/dnf/pacman/brew 等包管理器")
            for b in [self.search_btn, self.install_btn, self.uninstall_btn, self.update_all_btn]:
                b.setEnabled(False)

    def _log(self, level, msg):
        self._do_log(level, msg)
        if self._log_callback:
            try:
                self._log_callback(level, f"[包管理] {msg}")
            except Exception:
                pass

    def _do_log(self, level, msg):
        try:
            ts = time_str()
            self.output_view.appendPlainText(f"[{ts}] [{level}] {msg}")
            sb = self.output_view.verticalScrollBar()
            sb.setValue(sb.maximum())
        except Exception:
            pass

    def _set_worker(self, worker):
        self._worker = worker
        worker.log.connect(self._log)
        worker.progress.connect(self._on_progress)
        worker.search_result.connect(self._on_search_result)
        worker.finished_ok.connect(self._on_finished)
        worker.start()

    def _on_progress(self, c, t, n):
        self._log("INFO", f"进度: {c}/{t} - {n}")

    def _on_search_result(self, info):
        row = self.result_table.rowCount()
        self.result_table.insertRow(row)
        self.result_table.setItem(row, 0, QTableWidgetItem(info.name))
        self.result_table.setItem(row, 1, QTableWidgetItem(info.version))
        self.result_table.setItem(row, 2, QTableWidgetItem(info.description))
        self.result_table.item(row, 0).setData(Qt.UserRole, info.pkg_id)
        self._packages.append(info)

    def _on_finished(self, success, msg):
        self._log("INFO" if success else "ERROR", msg)
        self._worker = None
        for b in [self.search_btn, self.install_btn, self.uninstall_btn, self.update_all_btn, self.refresh_btn]:
            b.setEnabled(True)

    def _stop_worker(self):
        if self._worker and self._worker.isRunning():
            self._worker.cancel()
            self._worker.wait(5000)
            self._worker = None

    def _get_selected_pkg_id(self):
        row = self.result_table.currentRow()
        if row < 0:
            return None
        item = self.result_table.item(row, 0)
        if item is None:
            return None
        pkg_id = item.data(Qt.UserRole)
        if not pkg_id:
            pkg_id = item.text()
        return pkg_id

    def _search_packages(self):
        q = self.search_input.text().strip()
        if not q:
            QMessageBox.information(self, "提示", "请输入要搜索的软件名称")
            return
        if not self.pm.is_available():
            QMessageBox.warning(self, "错误", "未检测到可用的包管理器")
            return
        self._stop_worker()
        self.result_table.setRowCount(0)
        self._packages = []
        self.search_btn.setEnabled(False)
        self._log("INFO", f"搜索软件包: {q}")
        self._set_worker(PackageWorker(TaskType.PKG_SEARCH, self.pm, q))

    def _install_selected(self):
        pkg_id = self._get_selected_pkg_id()
        if not pkg_id:
            QMessageBox.information(self, "提示", "请先选择一个包")
            return
        row = self.result_table.currentRow()
        display_name = self.result_table.item(row, 0).text() if row >= 0 else pkg_id
        if QMessageBox.question(
            self, "确认安装",
            f"确定要安装 '{display_name}' 吗？\n\n包ID: {pkg_id}\n此操作可能需要管理员权限。",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No
        ) != QMessageBox.Yes:
            return
        self._stop_worker()
        self._log("INFO", f"安装: {display_name} (ID: {pkg_id})")
        self.install_btn.setEnabled(False)
        self._set_worker(PackageWorker(TaskType.PKG_INSTALL, self.pm, pkg_id))

    def _uninstall_selected(self):
        pkg_id = self._get_selected_pkg_id()
        if not pkg_id:
            QMessageBox.information(self, "提示", "请先选择一个包")
            return
        row = self.result_table.currentRow()
        display_name = self.result_table.item(row, 0).text() if row >= 0 else pkg_id
        if QMessageBox.question(
            self, "确认卸载",
            f"确定要卸载 '{display_name}' 吗？\n\n包ID: {pkg_id}",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No
        ) != QMessageBox.Yes:
            return
        self._stop_worker()
        self._log("INFO", f"卸载: {display_name} (ID: {pkg_id})")
        self.uninstall_btn.setEnabled(False)
        self._set_worker(PackageWorker(TaskType.PKG_UNINSTALL, self.pm, pkg_id))

    def _update_all(self):
        if QMessageBox.question(
            self, "确认更新",
            "确定要更新系统所有软件包吗？\n\n此操作可能需要较长时间，且需要管理员权限。",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No
        ) != QMessageBox.Yes:
            return
        self._stop_worker()
        self._log("INFO", "开始更新所有包...")
        self.update_all_btn.setEnabled(False)
        self._set_worker(PackageWorker(TaskType.PKG_UPDATE, self.pm, ""))

    def _load_installed(self):
        if not self.pm.is_available():
            return
        self._stop_worker()
        self.result_table.setRowCount(0)
        self._packages = []
        self.refresh_btn.setEnabled(False)
        self._log("INFO", "加载已安装软件包列表...")
        self._set_worker(PackageWorker(TaskType.PKG_LIST, self.pm, ""))

    def shutdown(self):
        self._stop_worker()


# ============================================================
#  文本编辑器
# ============================================================

class TextEditor(QMainWindow):
    def __init__(self, file_path=None, parent=None):
        super().__init__(parent)
        self.file_path = file_path
        self.resize(700, 500)
        self.editor = QPlainTextEdit()
        self.editor.setFont(QFont("Monospace", 11))
        self.editor.setLineWrapMode(QPlainTextEdit.NoWrap)
        self.setCentralWidget(self.editor)
        self.setWindowTitle(self._title())
        self.status = self.statusBar()
        self.status.showMessage("就绪")
        self._setup_menu()
        QShortcut(QKeySequence("Ctrl+S"), self).activated.connect(self._save)
        QShortcut(QKeySequence("Ctrl+Shift+S"), self).activated.connect(self._save_as)
        QShortcut(QKeySequence("Ctrl+F"), self).activated.connect(self._find)
        QShortcut(QKeySequence("Ctrl+O"), self).activated.connect(self._open_file)
        self.editor.document().modificationChanged.connect(self._on_modified)
        if file_path and os.path.isfile(file_path):
            self._load(file_path)

    def _title(self):
        name = os.path.basename(self.file_path) if self.file_path else "未命名"
        return f"{name}{'*' if self.editor.document().isModified() else ''} - 文本编辑器"

    def _setup_menu(self):
        mb = self.menuBar()
        fm = mb.addMenu("文件(&F)")
        for label, sc, slot in [
            ("打开(&O)", "Ctrl+O", self._open_file),
            ("保存(&S)", "Ctrl+S", self._save),
            ("另存为(&A)...", "Ctrl+Shift+S", self._save_as)
        ]:
            a = QAction(label, self)
            a.setShortcut(sc)
            a.triggered.connect(slot)
            fm.addAction(a)
        fm.addSeparator()
        a = QAction("关闭(&C)", self)
        a.setShortcut("Ctrl+W")
        a.triggered.connect(self.close)
        fm.addAction(a)

        em = mb.addMenu("编辑(&E)")
        for label, sc, slot in [
            ("撤销(&U)", "Ctrl+Z", self.editor.undo),
            ("重做(&R)", "Ctrl+Y", self.editor.redo),
            ("剪切(&T)", "Ctrl+X", self.editor.cut),
            ("复制(&C)", "Ctrl+C", self.editor.copy),
            ("粘贴(&P)", "Ctrl+V", self.editor.paste)
        ]:
            a = QAction(label, self)
            a.setShortcut(sc)
            a.triggered.connect(slot)
            em.addAction(a)
        em.addSeparator()
        a = QAction("查找(&F)...", self)
        a.setShortcut("Ctrl+F")
        a.triggered.connect(self._find)
        em.addAction(a)
        a = QAction("跳转到行(&G)...", self)
        a.setShortcut("Ctrl+G")
        a.triggered.connect(self._goto_line)
        em.addAction(a)

    def _load(self, path):
        try:
            with open(path, 'r', encoding='utf-8', errors='replace') as f:
                self.editor.setPlainText(f.read())
            self.editor.document().setModified(False)
            self.status.showMessage(f"已加载: {path}")
        except Exception as e:
            self.status.showMessage(f"加载失败: {e}")

    def _open_file(self):
        p, _ = QFileDialog.getOpenFileName(self, "打开文件", os.path.expanduser("~"), "所有文件 (*)")
        if p:
            self.file_path = p
            self._load(p)
            self.setWindowTitle(self._title())

    def _save(self):
        if not self.file_path:
            self._save_as()
            return
        try:
            with open(self.file_path, 'w', encoding='utf-8') as f:
                f.write(self.editor.toPlainText())
            self.editor.document().setModified(False)
            self.status.showMessage(f"已保存: {self.file_path}")
        except Exception as e:
            QMessageBox.warning(self, "错误", f"保存失败:\n{e}")

    def _save_as(self):
        p, _ = QFileDialog.getSaveFileName(self, "另存为", os.path.expanduser("~"), "所有文件 (*)")
        if p:
            self.file_path = p
            self._save()
            self.setWindowTitle(self._title())

    def _find(self):
        text, ok = QInputDialog.getText(self, "查找", "输入要查找的文本:")
        if ok and text:
            cur = self.editor.document().find(text, self.editor.textCursor())
            if not cur.isNull():
                self.editor.setTextCursor(cur)
                self.status.showMessage(f"找到: {text}")
            else:
                self.status.showMessage(f"未找到: {text}")

    def _goto_line(self):
        line, ok = QInputDialog.getInt(self, "跳转到行", "行号:", 1, 1, 999999)
        if ok:
            lines = self.editor.toPlainText().split('\n')
            target = min(line, len(lines))
            cur = self.editor.textCursor()
            cur.movePosition(cur.Start)
            for _ in range(target - 1):
                cur.movePosition(cur.Down)
            self.editor.setTextCursor(cur)
            self.status.showMessage(f"已跳转到第 {target} 行")

    def _on_modified(self, m):
        self.setWindowTitle(self._title())

    def closeEvent(self, e):
        if self.editor.document().isModified():
            if QMessageBox.question(
                self, "未保存", "文件尚未保存，确定要关闭吗？",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No
            ) == QMessageBox.No:
                e.ignore()
                return
        e.accept()


# ============================================================
#  主窗口
# ============================================================

class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(f"{APP_NAME} v{APP_VERSION}")
        self.resize(1200, 800)
        self.show_hidden = False
        self.sort_mode = 'name'
        self.editors = []
        self._workers = []

        # 先建 log_panel
        self.log_panel = LogPanel()

        self._setup_ui()
        self._setup_menu()
        self._setup_toolbar()
        self._setup_statusbar()
        self._setup_shortcuts()

        self.settings = QSettings("Winux", "FileManager")
        if self.settings.contains("geometry"):
            self.restoreGeometry(self.settings.value("geometry"))
        if self.settings.contains("splitter_h"):
            self.splitter_h.restoreState(self.settings.value("splitter_h"))
        if self.settings.contains("splitter_v"):
            self.splitter_v.restoreState(self.settings.value("splitter_v"))

        self.left_panel.navigate_to(QDir.homePath())
        self.right_panel.navigate_to(QDir.homePath())

        # 最后才设置包管理器的日志回调
        self.pkg_panel.set_log_callback(self._log_from_pkg)

        self.log_panel.log("INFO", f"{APP_NAME} v{APP_VERSION} 已启动")
        self.log_panel.log("INFO", f"系统: {platform.system()} {platform.release()}")
        if html2text_core is not None:
            self.log_panel.log("INFO", "HTML解析模块: html2text_core")
        else:
            self.log_panel.log("WARN", "HTML解析模块: 内嵌 fallback 模式")

    def closeEvent(self, e):
        for w in self._workers:
            if w.isRunning():
                w.cancel()
                w.wait(2000)
        self._workers.clear()
        self.search_panel.shutdown()
        self.text_browser.shutdown()
        self.pkg_panel.shutdown()
        self.log_panel.log("INFO", "程序退出")
        self.settings.setValue("geometry", self.saveGeometry())
        self.settings.setValue("splitter_h", self.splitter_h.saveState())
        self.settings.setValue("splitter_v", self.splitter_v.saveState())
        e.accept()

    # ---- UI ----
    def _setup_ui(self):
        central = QWidget()
        self.setCentralWidget(central)

        ctrl = QHBoxLayout()
        ctrl.setSpacing(4)
        ctrl.addWidget(QLabel("排序方式:"))
        self.sort_combo = QComboBox()
        for label, mode in [("名称", 'name'), ("大小", 'size'), ("时间", 'time'), ("类型", 'type')]:
            self.sort_combo.addItem(label, mode)
        self.sort_combo.currentIndexChanged.connect(self._on_sort_changed)
        ctrl.addWidget(self.sort_combo)

        self.hidden_check = QCheckBox("显示隐藏文件")
        self.hidden_check.toggled.connect(self._on_hidden_toggled)
        ctrl.addWidget(self.hidden_check)
        ctrl.addStretch()

        self.toggle_search_btn = QPushButton("搜索面板")
        self.toggle_search_btn.setCheckable(True)
        self.toggle_search_btn.toggled.connect(self._toggle_search_panel)
        ctrl.addWidget(self.toggle_search_btn)

        self.toggle_pkg_btn = QPushButton("包管理器")
        self.toggle_pkg_btn.setCheckable(True)
        self.toggle_pkg_btn.toggled.connect(self._toggle_pkg_panel)
        ctrl.addWidget(self.toggle_pkg_btn)

        self.toggle_log_btn = QPushButton("日志面板")
        self.toggle_log_btn.setCheckable(True)
        self.toggle_log_btn.setChecked(True)
        self.toggle_log_btn.toggled.connect(self._toggle_log_panel)
        ctrl.addWidget(self.toggle_log_btn)

        # 垂直分割
        self.splitter_v = QSplitter(Qt.Vertical)

        # 水平分割
        self.splitter_h = QSplitter(Qt.Horizontal)
        self.left_panel = FilePanel('left')
        self.right_panel = FilePanel('right')
        self.splitter_h.addWidget(self.left_panel)
        self.splitter_h.addWidget(self.right_panel)
        self.splitter_h.setSizes([500, 500])

        # 底部 Tab
        self.bottom_tabs = QTabWidget()
        self.bottom_tabs.setTabPosition(QTabWidget.South)

        self.text_browser = TextBrowser()
        self.text_browser.log_signal.connect(self._on_browser_log)
        self.bottom_tabs.addTab(self.text_browser, "文本浏览器")

        self.search_panel = SearchPanel()
        self.search_panel.set_log_callback(self._log_from_search)
        self.search_panel.item_activated.connect(self._on_search_result_activated)
        self.bottom_tabs.addTab(self.search_panel, "文件搜索")

        self.pkg_panel = PackageManagerPanel()
        self.bottom_tabs.addTab(self.pkg_panel, "包管理器")
        self.bottom_tabs.addTab(self.log_panel, "后台日志")
        self.bottom_tabs.setCurrentWidget(self.log_panel)

        bw = QWidget()
        bl = QVBoxLayout(bw)
        bl.setContentsMargins(0, 0, 0, 0)
        bl.addWidget(self.bottom_tabs)

        self.splitter_v.addWidget(self.splitter_h)
        self.splitter_v.addWidget(bw)
        self.splitter_v.setSizes([450, 300])

        main = QVBoxLayout(central)
        main.setContentsMargins(2, 2, 2, 2)
        main.setSpacing(2)
        main.addLayout(ctrl)
        main.addWidget(self.splitter_v, 1)

        # 信号连接
        self.left_panel.directory_changed.connect(self._update_status)
        self.left_panel.file_activated.connect(self._on_file_activated)
        self.left_panel.selection_changed.connect(self._on_selection_changed)
        self.left_panel.search_requested.connect(self._on_search_active)
        self.left_panel.clipboard_source_changed.connect(self._on_clipboard_changed)
        self.right_panel.directory_changed.connect(self._update_status)
        self.right_panel.file_activated.connect(self._on_file_activated)
        self.right_panel.selection_changed.connect(self._on_selection_changed)
        self.right_panel.search_requested.connect(self._on_search_active)
        self.right_panel.clipboard_source_changed.connect(self._on_clipboard_changed)

    def _setup_menu(self):
        mb = self.menuBar()

        fm = mb.addMenu("文件(&F)")
        for label, sc, slot in [
            ("新建文件夹(&N)", "Ctrl+Shift+N", self._create_new_folder),
            ("新建文件(&F)", "Ctrl+N", self._create_new_file)
        ]:
            a = QAction(label, self)
            a.setShortcut(sc)
            a.triggered.connect(slot)
            fm.addAction(a)
        fm.addSeparator()
        a = QAction("打开编辑器(&E)", self)
        a.setShortcut("Ctrl+E")
        a.triggered.connect(self._open_editor_new)
        fm.addAction(a)
        fm.addSeparator()
        a = QAction("刷新(&R)", self)
        a.setShortcut("F5")
        a.triggered.connect(self._refresh_all)
        fm.addAction(a)
        fm.addSeparator()
        a = QAction("退出(&Q)", self)
        a.setShortcut("Ctrl+Q")
        a.triggered.connect(self.close)
        fm.addAction(a)

        em = mb.addMenu("编辑(&E)")
        for label, sc, slot in [
            ("复制(&C)", "Ctrl+C", self._copy_selection),
            ("剪切(&X)", "Ctrl+X", self._cut_selection),
            ("粘贴(&V)", "Ctrl+V", self._paste_here)
        ]:
            a = QAction(label, self)
            a.setShortcut(sc)
            a.triggered.connect(slot)
            em.addAction(a)
        em.addSeparator()
        a = QAction("重命名(&M)", self)
        a.setShortcut("F2")
        a.triggered.connect(self._rename_current)
        em.addAction(a)
        em.addSeparator()
        a = QAction("删除(&D)", self)
        a.setShortcut("Delete")
        a.triggered.connect(self._delete_selected)
        em.addAction(a)

        vm = mb.addMenu("视图(&V)")
        a = QAction("显示隐藏文件(&H)", self)
        a.setShortcut("Ctrl+H")
        a.setCheckable(True)
        a.toggled.connect(self._on_hidden_toggled)
        vm.addAction(a)
        self.act_hidden = a
        vm.addSeparator()
        for label, sc, slot in [
            ("同步另一面板(&S)", "Ctrl+B", self._sync_panels),
            ("交换两侧路径(&W)", "Ctrl+Tab", self._swap_panels)
        ]:
            a = QAction(label, self)
            a.setShortcut(sc)
            a.triggered.connect(slot)
            vm.addAction(a)
        vm.addSeparator()
        for label, slot in [
            ("显示/隐藏日志面板", self._toggle_log_btn_action),
            ("显示/隐藏搜索面板", self._toggle_search_btn_action),
            ("显示/隐藏包管理器", self._toggle_pkg_btn_action)
        ]:
            a = QAction(label, self)
            a.triggered.connect(slot)
            vm.addAction(a)

        sm = mb.addMenu("排序(&O)")
        for label, mode in [("按名称", 'name'), ("按大小", 'size'), ("按时间", 'time'), ("按类型", 'type')]:
            a = QAction(label, self)
            a.triggered.connect(lambda c, m=mode: self._set_sort(m))
            sm.addAction(a)

        bm = mb.addMenu("浏览器(&B)")
        a = QAction("打开浏览器面板", self)
        a.triggered.connect(self._focus_browser)
        bm.addAction(a)
        a = QAction("输入网址...", self)
        a.setShortcut("Ctrl+Shift+U")
        a.triggered.connect(self._prompt_url)
        bm.addAction(a)
        a = QAction("清除内容", self)
        a.triggered.connect(self.text_browser.clear)
        bm.addAction(a)

        pm = mb.addMenu("包管理(&P)")
        a = QAction("打开包管理器面板", self)
        a.triggered.connect(self._focus_pkg)
        pm.addAction(a)
        a = QAction("搜索软件包...", self)
        a.triggered.connect(self._prompt_pkg_search)
        pm.addAction(a)
        a = QAction("刷新已安装列表", self)
        a.triggered.connect(self.pkg_panel._load_installed)
        pm.addAction(a)
        a = QAction("更新所有包", self)
        a.triggered.connect(self.pkg_panel._update_all)
        pm.addAction(a)

        srm = mb.addMenu("搜索(&S)")
        for label, sc, slot in [
            ("全局搜索文件...", "Ctrl+Shift+F", self._open_search_panel),
            ("查找文件...", "Ctrl+F", self._focus_search)
        ]:
            a = QAction(label, self)
            a.setShortcut(sc)
            a.triggered.connect(slot)
            srm.addAction(a)
        a = QAction("清除搜索", self)
        a.triggered.connect(self._clear_search)
        srm.addAction(a)

        hm = mb.addMenu("帮助(&H)")
        a = QAction("关于(&A)", self)
        a.triggered.connect(self._show_about)
        hm.addAction(a)

    def _setup_toolbar(self):
        tb = QToolBar("主工具栏")
        tb.setMovable(False)
        self.addToolBar(tb)
        for label, sc, slot in [
            ("返回上级", "Backspace", self._go_up),
            ("刷新", None, self._refresh_all),
            ("新建文件夹", None, self._create_new_folder),
            ("打开编辑器", None, self._open_editor_new),
            ("复制", None, self._copy_selection),
            ("剪切", None, self._cut_selection),
            ("粘贴", None, self._paste_here),
            ("删除", "Delete", self._delete_selected),
            ("全局搜索", None, self._open_search_panel),
            ("浏览网页", None, self._prompt_url),
            ("包管理器", None, self._focus_pkg)
        ]:
            a = QAction(label, self)
            if sc:
                a.setShortcut(sc)
            a.triggered.connect(slot)
            tb.addAction(a)
            if label in ("粘贴", "删除", "包管理器"):
                tb.addSeparator()

    def _setup_statusbar(self):
        self.statusbar = QStatusBar()
        self.setStatusBar(self.statusbar)
        self.status_left = QLabel("")
        self.statusbar.addWidget(self.status_left, 1)
        self.status_right = QLabel("")
        self.statusbar.addPermanentWidget(self.status_right)

    def _setup_shortcuts(self):
        QShortcut(QKeySequence(Qt.Key_Tab), self).activated.connect(self._toggle_focus)
        QShortcut(QKeySequence(Qt.Key_Delete), self).activated.connect(self._delete_selected)
        QShortcut(QKeySequence("Ctrl+F"), self).activated.connect(self._focus_search)
        QShortcut(QKeySequence("Ctrl+Shift+F"), self).activated.connect(self._open_search_panel)
        QShortcut(QKeySequence("Ctrl+Shift+U"), self).activated.connect(self._prompt_url)
        QShortcut(QKeySequence("Ctrl+Shift+P"), self).activated.connect(self._focus_pkg)

    # ---- 面板控制 ----
    def _toggle_log_panel(self, v):
        self.bottom_tabs.setTabVisible(self.bottom_tabs.indexOf(self.log_panel), v)

    def _toggle_search_panel(self, v):
        i = self.bottom_tabs.indexOf(self.search_panel)
        self.bottom_tabs.setTabVisible(i, v)
        if v:
            self.bottom_tabs.setCurrentWidget(self.search_panel)

    def _toggle_pkg_panel(self, v):
        i = self.bottom_tabs.indexOf(self.pkg_panel)
        self.bottom_tabs.setTabVisible(i, v)
        if v:
            self.bottom_tabs.setCurrentWidget(self.pkg_panel)

    def _toggle_log_btn_action(self):
        self.toggle_log_btn.toggle()

    def _toggle_search_btn_action(self):
        self.toggle_search_btn.toggle()

    def _toggle_pkg_btn_action(self):
        self.toggle_pkg_btn.toggle()

    def _focus_browser(self):
        self.bottom_tabs.setCurrentWidget(self.text_browser)
        self.text_browser.url_input.setFocus()

    def _focus_pkg(self):
        self.toggle_pkg_btn.setChecked(True)
        self.pkg_panel.search_input.setFocus()

    def _prompt_url(self):
        url, ok = QInputDialog.getText(self, "浏览网页", "输入网址 (可省略 http/https):", text="https://")
        if ok and url.strip():
            self.bottom_tabs.setCurrentWidget(self.text_browser)
            self.text_browser.load_url(url.strip())

    def _prompt_pkg_search(self):
        q, ok = QInputDialog.getText(self, "搜索软件包", "输入软件名称:")
        if ok and q.strip():
            self.bottom_tabs.setCurrentWidget(self.pkg_panel)
            self.pkg_panel.search_input.setText(q.strip())
            self.pkg_panel._search_packages()

    def _log_from_search(self, level, msg):
        self.log_panel.log(level, msg)

    def _log_from_pkg(self, level, msg):
        self.log_panel.log(level, msg)

    def _on_browser_log(self, level, msg):
        self.log_panel.log(level, msg)

    # ---- 事件 ----
    def _on_sort_changed(self, idx):
        m = self.sort_combo.currentData()
        self.sort_mode = m
        self.left_panel.set_sort_mode(m)
        self.right_panel.set_sort_mode(m)

    def _on_hidden_toggled(self, checked):
        self.show_hidden = checked
        self.left_panel.set_show_hidden(checked)
        self.right_panel.set_show_hidden(checked)
        self.act_hidden.setChecked(checked)

    def _on_file_activated(self, path):
        if not QFileInfo(path).isFile():
            return
        if self._is_text_file(path):
            self._open_editor(path)
            self.log_panel.log("INFO", f"打开编辑器: {os.path.basename(path)}")
        else:
            self._open_with_system(path)

    def _on_selection_changed(self, path):
        self._pending_status_path = path
        if not hasattr(self, '_status_timer'):
            self._status_timer = QTimer(self)
            self._status_timer.setSingleShot(True)
            self._status_timer.setInterval(150)
            self._status_timer.timeout.connect(self._do_update_status)
        self._status_timer.start()

    def _do_update_status(self):
        p = self.active_panel()
        path = p.get_current_path()
        dirs, files, total = p._get_dir_stats(path)
        self.status_left.setText(f"路径: {path}  |  目录: {dirs}  文件: {files}  总大小: {format_size(total)}")
        sel = p.get_selected_paths()
        if len(sel) == 1:
            info = QFileInfo(sel[0])
            self.status_right.setText(f"选中: {info.fileName()}{'/' if info.isDir() else f' ({format_size(info.size())})'}")
        elif len(sel) > 1:
            self.status_right.setText(f"已选 {len(sel)} 项")
        else:
            self.status_right.setText("")

    def _on_search_active(self, text):
        p = self.sender()
        if p:
            self.status_left.setText(f"搜索: '{text}'  (按 Esc 清除)")

    def _on_clipboard_changed(self, src_id):
        self.left_panel.update_clipboard_hint()
        self.right_panel.update_clipboard_hint()
        if clipboard.has_data():
            op = "复制" if clipboard.operation == 'copy' else "剪切"
            self.log_panel.log("INFO", f"剪贴板: {op} {len(clipboard.items)}项，来源: {src_id}面板")

    def _on_search_result_activated(self, path):
        if not os.path.exists(path):
            return
        if os.path.isdir(path):
            self.active_panel().navigate_to(path)
        else:
            self.active_panel().navigate_to(os.path.dirname(path))

    def _is_text_file(self, path):
        exts = {
            '.txt', '.py', '.js', '.html', '.css', '.json', '.xml', '.yaml', '.yml',
            '.md', '.ini', '.cfg', '.conf', '.sh', '.bat', '.cmd', '.c', '.h',
            '.cpp', '.hpp', '.java', '.go', '.rs', '.rb', '.php', '.sql', '.log',
            '.csv', '.tsv', '.tex', '.r', '.swift', '.kt', '.scala', '.pl', '.lua',
            '.vim', '.gitignore', '.dockerfile'
        }
        if os.path.splitext(path)[1].lower() in exts:
            return True
        try:
            with open(path, 'rb') as f:
                chunk = f.read(512)
            return b'\x00' not in chunk
        except Exception:
            return False

    def _open_with_system(self, path):
        try:
            if platform.system() == "Windows":
                os.startfile(path)
            elif platform.system() == "Darwin":
                os.system(f'open "{path}"')
            else:
                os.system(f'xdg-open "{path}" 2>/dev/null &')
        except Exception:
            pass

    def _open_editor(self, path):
        e = TextEditor(path, parent=self)
        e.show()
        self.editors.append(e)

    def _open_editor_new(self):
        e = TextEditor(None, parent=self)
        e.show()
        self.editors.append(e)

    def _focus_search(self):
        p = self.active_panel()
        p.search_edit.setFocus()
        p.search_edit.selectAll()

    def _open_search_panel(self):
        self.toggle_search_btn.setChecked(True)
        self.search_panel.search_input.setFocus()
        self.search_panel.search_input.selectAll()

    def _clear_search(self):
        self.left_panel.clear_search()
        self.right_panel.clear_search()
        self._do_update_status()

    # ---- 文件操作(后台) ----
    def _paste_with_thread(self, items, operation, dest, src_id):
        is_cross = clipboard.is_cross_panel(src_id)
        op = "复制" if operation == 'copy' else "移动"
        self.log_panel.log("INFO", f"开始{op}: {len(items)}项 -> {dest}{' [跨面板]' if is_cross else ''}")
        tt = TaskType.COPY if operation == 'copy' else TaskType.MOVE
        w = FileTaskWorker(tt, items, dest)
        w.progress.connect(self.log_panel.on_progress)
        w.log.connect(self.log_panel.log)
        w.finished_ok.connect(self._on_paste_finished)
        self.log_panel.set_worker(w)
        self._workers.append(w)
        w.start()

    def _on_paste_finished(self, ok, msg):
        self.log_panel.on_finished(ok, msg)
        self.left_panel.refresh()
        self.right_panel.refresh()
        for w in self._workers:
            if not w.isRunning() and hasattr(w, 'task_type') and w.task_type == TaskType.MOVE and ok:
                clipboard.clear()
                self.left_panel.update_clipboard_hint()
                self.right_panel.update_clipboard_hint()
                break
        self._workers = [w for w in self._workers if w.isRunning()]

    def _delete_with_thread(self, paths):
        self.log_panel.log("INFO", f"开始删除: {len(paths)}项")
        w = FileTaskWorker(TaskType.DELETE, paths)
        w.progress.connect(self.log_panel.on_progress)
        w.log.connect(self.log_panel.log)
        w.finished_ok.connect(self._on_delete_finished)
        self.log_panel.set_worker(w)
        self._workers.append(w)
        w.start()

    def _on_delete_finished(self, ok, msg):
        self.log_panel.on_finished(ok, msg)
        self.left_panel.refresh()
        self.right_panel.refresh()
        self._workers = [w for w in self._workers if w.isRunning()]

    # ---- 文件操作(简单) ----
    def active_panel(self):
        return self.right_panel if self.right_panel.view.hasFocus() else self.left_panel

    def inactive_panel(self):
        ap = self.active_panel()
        return self.right_panel if ap == self.left_panel else self.left_panel

    def _toggle_focus(self):
        if self.left_panel.view.hasFocus():
            self.right_panel.view.setFocus()
        else:
            self.left_panel.view.setFocus()

    def _go_up(self):
        self.active_panel().go_up()

    def _refresh_all(self):
        self.left_panel.refresh()
        self.right_panel.refresh()
        self._do_update_status()

    def _sync_panels(self):
        self.inactive_panel().navigate_to(self.active_panel().get_current_path())

    def _swap_panels(self):
        lp = self.left_panel.get_current_path()
        rp = self.right_panel.get_current_path()
        self.left_panel.navigate_to(rp)
        self.right_panel.navigate_to(lp)

    def _set_sort(self, mode):
        self.sort_combo.setCurrentIndex({'name': 0, 'size': 1, 'time': 2, 'type': 3}[mode])

    def _create_new_folder(self):
        p = self.active_panel()
        name, ok = QInputDialog.getText(self, "新建文件夹", "请输入文件夹名称:")
        if ok and name.strip():
            path = os.path.join(p.get_current_path(), name.strip())
            try:
                os.makedirs(path, exist_ok=False)
                p.refresh()
                self.log_panel.log("INFO", f"已创建文件夹: {path}")
            except OSError as e:
                QMessageBox.warning(self, "错误", f"创建文件夹失败:\n{e}")

    def _create_new_file(self):
        p = self.active_panel()
        name, ok = QInputDialog.getText(self, "新建文件", "请输入文件名称:")
        if ok and name.strip():
            path = os.path.join(p.get_current_path(), name.strip())
            try:
                open(path, 'w').close()
                p.refresh()
                self.log_panel.log("INFO", f"已创建文件: {path}")
            except OSError as e:
                QMessageBox.warning(self, "错误", f"创建文件失败:\n{e}")

    def _copy_selection(self):
        self.active_panel()._copy_selection()

    def _cut_selection(self):
        self.active_panel()._cut_selection()

    def _paste_here(self):
        p = self.active_panel()
        if clipboard.has_data():
            self._paste_with_thread(list(clipboard.items), clipboard.operation, p.get_current_path(), p.panel_id)

    def _rename_current(self):
        p = self.active_panel()
        idx = p.view.selectionModel().currentIndex()
        if idx.isValid():
            p._rename_item(idx)

    def _delete_selected(self):
        p = self.active_panel()
        paths = p.get_selected_paths()
        if not paths:
            cur = p.get_current_item_path()
            if cur:
                paths = [cur]
        if not paths:
            return
        if QMessageBox.question(
            self, "确认删除",
            f"确定要删除以下 {len(paths)} 项吗？\n\n" + "\n".join(os.path.basename(x) for x in paths[:10]) + ("\n..." if len(paths) > 10 else ""),
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No
        ) == QMessageBox.Yes:
            self._delete_with_thread(paths)

    def _show_about(self):
        QMessageBox.about(
            self, "关于",
            f"<b>{APP_NAME}</b><br>版本: v{APP_VERSION}<br>"
            "基于 PySide6 的跨平台文件管理器<br>"
            "图形化包管理器 + 盘符选择 + 纯文本浏览器<br>"
            "防抖滚动优化 + 包管理器 Id 修复<br>"
            "修复: ILabel -> QLabel"
        )

    def _update_status(self):
        self._on_selection_changed(None)


# ============================================================
#  入口
# ============================================================

def main():
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setStyleSheet("""
        * { font-size: 12px; }
        QPlainTextEdit, QTextEdit, QListView, QListWidget, QTableWidget { font-family: Monospace; }
    """)
    win = MainWindow()
    win.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
