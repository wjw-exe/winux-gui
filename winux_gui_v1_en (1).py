#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Winux GUI v4.6 - Simple File Manager
====================================
Dual-pane file manager based on PySide6, English UI.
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


APP_NAME = "Winux File Manager"
APP_VERSION = "4.6"


# ============================================================
#  Utility functions
# ============================================================

def format_size(size_bytes):
    if size_bytes < 1024:
        return f"{size_bytes} bytes"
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
            return f"[Parse error: {type(e).__name__}: {e}]"
    try:
        soup = BeautifulSoup(html, "html.parser")
        for tag in soup(["script", "style", "noscript", "head"]):
            tag.decompose()
        text = soup.get_text("\n")
        text = re.sub(r"\n{3,}", "\n\n", text).strip()
        if not text:
            return "[No visible text extracted]"
        if url:
            text = f"Source: {url}\n{'=' * 60}\n\n" + text
        return text
    except Exception as e:
        return f"[Parse failed: {e}]"


def run_cmd(cmd, timeout=60, cwd=None):
    try:
        result = subprocess.run(
            cmd, capture_output=True, timeout=timeout, cwd=cwd,
            encoding='utf-8', errors='replace', shell=False
        )
        return result.returncode, result.stdout, result.stderr
    except subprocess.TimeoutExpired:
        return -1, "", "Command timed out"
    except Exception as e:
        return -1, "", f"Execution error: {type(e).__name__}: {e}"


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
        return -1, "", "Command timed out"
    except Exception as e:
        return -1, "", f"Execution error: {type(e).__name__}: {e}"


# ============================================================
#  Clipboard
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
#  Background task threads
# ============================================================

class TaskType(Enum):
    COPY = "Copy"
    MOVE = "Move"
    DELETE = "Delete"
    SEARCH = "Search"
    FETCH_URL = "Fetch URL"
    PKG_SEARCH = "Search Packages"
    PKG_INSTALL = "Install Package"
    PKG_UNINSTALL = "Uninstall Package"
    PKG_UPDATE = "Update Packages"
    PKG_LIST = "List Installed"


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
                self.log.emit("WARN", f"Task cancelled, processed {success_count}/{total}")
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
                    self.log.emit("INFO", f"  Deleted: {base}")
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
                    self.log.emit("INFO", f"  Done: {os.path.basename(dst)}")
                success_count += 1
            except OSError as e:
                fail_count += 1
                err_msg = f"  Failed: {e}"
                self.log.emit("ERROR", err_msg)
                errors.append(err_msg)
            except Exception as e:
                fail_count += 1
                err_msg = f"  Failed: {type(e).__name__}: {e}"
                self.log.emit("ERROR", err_msg)
                errors.append(err_msg)
            self.progress.emit(i + 1, total, base)
        msg = f"{self.task_type.value} complete: {success_count} succeeded, {fail_count} failed"
        if fail_count > 0:
            msg += "\nErrors:\n" + "\n".join(errors[:5])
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
        self.log.emit("INFO", f"Start search: '{self.keyword}' from {self.root}")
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
            self.log.emit("ERROR", f"Search error: {e}")
        self.log.emit("INFO", f"Search ended, found {count} item(s)")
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
        self.log.emit("INFO", f"Start fetching: {url}")
        self.progress.emit(0, 2, "Connecting...")
        try:
            if not re.match(r"^[a-zA-Z]+://", url):
                url = "https://" + url
            headers = {
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
                "Accept": "text/html,application/xhtml+xml,*/*",
                "Accept-Language": "en-US,en;q=0.9,zh-CN;q=0.8,zh;q=0.7",
            }
            resp = requests.get(url, headers=headers, timeout=15, allow_redirects=True, verify=True)
            resp.raise_for_status()
            html = self._detect_and_fix_encoding(resp)
            self.progress.emit(1, 2, "Parsing HTML...")
            if self._cancelled:
                self.finished_ok.emit(False, "Cancelled")
                return
            text = safe_html_to_text(html, url=url)
            if self._cancelled:
                self.finished_ok.emit(False, "Cancelled")
                return
            self.progress.emit(2, 2, "Done")
            self.log.emit("INFO", f"Fetch success: {len(text)} chars")
            self.finished_ok.emit(True, text)
        except requests.exceptions.Timeout:
            self.log.emit("ERROR", f"Fetch timeout: {url}")
            self.finished_ok.emit(False, f"Error: Connection timed out\n\nURL: {url}")
        except requests.exceptions.ConnectionError as e:
            self.log.emit("ERROR", f"Connection failed: {e}")
            self.finished_ok.emit(False, f"Error: Cannot connect to server\n\nURL: {url}")
        except requests.exceptions.HTTPError as e:
            code = e.response.status_code if e.response else "?"
            reason = e.response.reason if e.response else ""
            self.log.emit("ERROR", f"HTTP error {code}: {url}")
            self.finished_ok.emit(False, f"Error: HTTP {code} {reason}\n\nURL: {url}")
        except requests.exceptions.SSLError as e:
            self.log.emit("ERROR", f"SSL error: {e}")
            self.finished_ok.emit(False, f"Error: SSL certificate verification failed\n\nURL: {url}")
        except Exception as e:
            self.log.emit("ERROR", f"Fetch exception {type(e).__name__}: {e}")
            self.finished_ok.emit(False, f"Error: {type(e).__name__}: {e}")


# ============================================================
#  Package manager backend
# ============================================================

class PackageInfo:
    """Package information data class"""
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
#  Package manager worker thread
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
        self.log.emit("INFO", f"Start {op_name}: {self.query}")
        if self.operation == TaskType.PKG_SEARCH:
            cmd = self.pm._build_search_cmd(self.query)
            if not cmd:
                self.finished_ok.emit(False, "Unsupported package manager")
                return
            self.log.emit("INFO", f"Execute: {' '.join(cmd)}")
            code, stdout, stderr = run_cmd(cmd, timeout=60)
            if self._cancelled:
                self.finished_ok.emit(False, "Cancelled")
                return
            if code != 0 and not stdout:
                self.finished_ok.emit(False, f"Search failed:\n{stderr[:500]}")
                return
            results = self.pm.parse_search_output(stdout)
            self.log.emit("INFO", f"Found {len(results)} result(s)")
            for i, info in enumerate(results):
                if self._cancelled:
                    break
                self.search_result.emit(info)
                self.progress.emit(i + 1, len(results), info.name)
            self.finished_ok.emit(True, f"Search complete, {len(results)} result(s)")

        elif self.operation == TaskType.PKG_INSTALL:
            pkg_id = self.query
            cmd = self.pm._build_install_cmd(pkg_id)
            if not cmd:
                self.finished_ok.emit(False, "Cannot build install command")
                return
            self.log.emit("INFO", f"Execute: {' '.join(cmd)}")
            if self.pm.manager in ("apt", "dnf", "yum", "pacman", "zypper", "apk"):
                self.log.emit("WARN", "This operation requires administrator privileges (sudo)")
            code, stdout, stderr = run_cmd(cmd, timeout=600)
            if self._cancelled:
                self.finished_ok.emit(False, "Cancelled")
                return
            for line in stdout.split('\n')[:100]:
                if line.strip():
                    self.log.emit("INFO", f"  {line.strip()}")
            if code == 0:
                self.finished_ok.emit(True, f"Install success: {pkg_id}")
            else:
                err_msg = (stderr or stdout)[:500]
                self.finished_ok.emit(False, f"Install failed:\n{err_msg}")

        elif self.operation == TaskType.PKG_UNINSTALL:
            pkg_id = self.query
            cmd = self.pm._build_uninstall_cmd(pkg_id)
            if not cmd:
                self.finished_ok.emit(False, "Cannot build uninstall command")
                return
            self.log.emit("INFO", f"Execute: {' '.join(cmd)}")
            code, stdout, stderr = run_cmd(cmd, timeout=300)
            if self._cancelled:
                self.finished_ok.emit(False, "Cancelled")
                return
            for line in stdout.split('\n')[:50]:
                if line.strip():
                    self.log.emit("INFO", f"  {line.strip()}")
            if code == 0:
                self.finished_ok.emit(True, f"Uninstall success: {pkg_id}")
            else:
                err_msg = (stderr or stdout)[:500]
                self.finished_ok.emit(False, f"Uninstall failed:\n{err_msg}")

        elif self.operation == TaskType.PKG_UPDATE:
            cmd = self.pm._build_update_all_cmd()
            if not cmd:
                self.finished_ok.emit(False, "Cannot build update command")
                return
            self.log.emit("INFO", f"Execute: {' '.join(cmd)}")
            self.log.emit("WARN", "Updating all packages may take a long time...")
            code, stdout, stderr = run_cmd(cmd, timeout=1800)
            if self._cancelled:
                self.finished_ok.emit(False, "Cancelled")
                return
            for line in stdout.split('\n')[:100]:
                if line.strip():
                    self.log.emit("INFO", f"  {line.strip()}")
            if code == 0:
                self.finished_ok.emit(True, "System update complete")
            else:
                err_msg = (stderr or stdout)[:500]
                self.finished_ok.emit(False, f"Update failed:\n{err_msg}")

        elif self.operation == TaskType.PKG_LIST:
            cmd = self.pm._build_list_installed_cmd()
            if not cmd:
                self.finished_ok.emit(False, "Cannot get installed list")
                return
            self.log.emit("INFO", f"Execute: {' '.join(cmd)}")
            code, stdout, stderr = run_cmd(cmd, timeout=60)
            if self._cancelled:
                self.finished_ok.emit(False, "Cancelled")
                return
            if code != 0 and not stdout:
                self.finished_ok.emit(False, f"Fetch failed:\n{stderr[:500]}")
                return
            results = self.pm.parse_installed_output(stdout)
            self.log.emit("INFO", f"Installed {len(results)} package(s)")
            for i, info in enumerate(results):
                if self._cancelled:
                    break
                self.search_result.emit(info)
                self.progress.emit(i + 1, len(results), info.name)
            self.finished_ok.emit(True, f"Loaded {len(results)} installed package(s)")


# ============================================================
#  Log panel
# ============================================================

class LogPanel(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(2, 2, 2, 2)
        layout.setSpacing(2)
        header = QHBoxLayout()
        header.addWidget(QLabel("Background Log"))
        header.addStretch()
        self.clear_btn = QPushButton("Clear")
        self.clear_btn.clicked.connect(self._clear)
        header.addWidget(self.clear_btn)
        layout.addLayout(header)
        self.log_view = QPlainTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setFont(QFont("Monospace", 10))
        self.log_view.setMaximumBlockCount(5000)
        layout.addWidget(self.log_view, 1)
        self.progress_label = QLabel("No active task")
        self.progress_bar = QProgressBar()
        self.progress_bar.setVisible(False)
        self.cancel_btn = QPushButton("Cancel Task")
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
            self.log("WARN", "Cancelling task...")

    def set_worker(self, worker):
        self._current_worker = worker
        self.progress_bar.setVisible(True)
        self.progress_bar.setValue(0)
        self.cancel_btn.setVisible(True)
        self.progress_label.setText("Task running...")

    def clear_worker(self):
        self._current_worker = None
        self.progress_bar.setVisible(False)
        self.progress_bar.setValue(0)
        self.cancel_btn.setVisible(False)
        self.progress_label.setText("No active task")

    def log(self, level, message):
        line = f"[{time_str()}] [{level}] {message}"
        self.log_view.appendPlainText(line)
        sb = self.log_view.verticalScrollBar()
        sb.setValue(sb.maximum())

    def on_progress(self, current, total, name):
        self.progress_bar.setMaximum(total if total > 0 else 1)
        self.progress_bar.setValue(current)
        self.progress_label.setText(f"Progress: {current}/{total} - {name}")

    def on_finished(self, success, message):
        self.log("INFO" if success else "ERROR", message)
        self.clear_worker()


# ============================================================
#  Global file search panel
# ============================================================

class SearchPanel(QWidget):
    item_activated = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(2, 2, 2, 2)
        layout.setSpacing(2)
        bar = QHBoxLayout()
        bar.addWidget(QLabel("Search:"))
        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText("Enter filename keyword...")
        self.search_input.returnPressed.connect(self._start_search)
        bar.addWidget(self.search_input, 1)
        self.search_btn = QPushButton("Search")
        self.search_btn.clicked.connect(self._start_search)
        bar.addWidget(self.search_btn)
        self.stop_btn = QPushButton("Stop")
        self.stop_btn.clicked.connect(self._stop_search)
        self.stop_btn.setEnabled(False)
        bar.addWidget(self.stop_btn)
        layout.addLayout(bar)
        root = QHBoxLayout()
        root.addWidget(QLabel("Directory:"))
        self.root_input = QLineEdit(QDir.homePath())
        root.addWidget(self.root_input, 1)
        self.browse_btn = QPushButton("Browse")
        self.browse_btn.clicked.connect(self._browse_root)
        root.addWidget(self.browse_btn)
        layout.addLayout(root)
        self.result_label = QLabel("Not searched")
        layout.addWidget(self.result_label)
        self.result_list = QListWidget()
        self.result_list.itemDoubleClicked.connect(self._on_item_activated)
        layout.addWidget(self.result_list, 1)
        self._worker = None
        self._log_callback = None

    def _browse_root(self):
        p = QFileDialog.getExistingDirectory(self, "Select search directory", self.root_input.text())
        if p:
            self.root_input.setText(p)

    def _start_search(self):
        kw = self.search_input.text().strip()
        root = self.root_input.text().strip()
        if not kw or not os.path.isdir(root):
            QMessageBox.warning(self, "Error", "Please enter a keyword and select a valid directory")
            return
        self._stop_search()
        self.result_list.clear()
        self.result_label.setText(f"Searching: '{kw}' ...")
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
        self.result_label.setText(f"Search complete, found {count} item(s)")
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
#  Plain text web browser
# ============================================================

class TextBrowser(QWidget):
    log_signal = Signal(str, str)

    def __init__(self, parent=None):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(2, 2, 2, 2)
        layout.setSpacing(2)
        self.title_label = QLabel("Text Browser (no page loaded)")
        layout.addWidget(self.title_label)
        bar = QHBoxLayout()
        bar.addWidget(QLabel("URL:"))
        self.url_input = QLineEdit()
        self.url_input.setPlaceholderText("Enter URL, e.g. google.com")
        self.url_input.returnPressed.connect(self._start_fetch)
        bar.addWidget(self.url_input, 1)
        self.go_btn = QPushButton("Go")
        self.go_btn.clicked.connect(self._start_fetch)
        bar.addWidget(self.go_btn)
        self.stop_btn = QPushButton("Stop")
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
        self.title_label.setText("Text Browser (cleared)")
        self.info_label.setText("")

    def _start_fetch(self):
        url = self.url_input.text().strip()
        if not url:
            return
        self._stop_fetch(quiet=True)
        self.text_view.clear()
        self.title_label.setText(f"Loading: {url} ...")
        self.info_label.setText("Connecting...")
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
                self.info_label.setText("Cancelled")
                self.title_label.setText("Text Browser (cancelled)")
        self.go_btn.setEnabled(True)
        self.stop_btn.setEnabled(False)

    def _on_log(self, level, msg):
        self.log_signal.emit(level, f"[Browser] {msg}")

    def _on_progress(self, c, t, n):
        self.info_label.setText(f"Status: {n}")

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
                display += f"\n\n[Content too long, showing first {format_size(self._max_chars)}]"
            self.text_view.setPlainText(display)
            first = next((l.strip() for l in display.split("\n")
                          if l.strip() and not l.startswith("=") and not l.startswith("-")), "")
            if len(first) > 80:
                first = first[:80] + "..."
            self.title_label.setText(f"Loaded: {first or url}")
            self.info_label.setText(f"Source: {url} | Chars: {len(result_text)}")
        else:
            self.text_view.setPlainText(result_text)
            self.title_label.setText(f"Load failed: {url}")

    def shutdown(self):
        self._stop_fetch(quiet=True)


# ============================================================
#  File panel (with drive selector + debounced scroll)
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

        # Debounce: directory stats cache
        self._dir_cache = {}
        self._dir_cache_max = 200
        self._dir_cache_order = []

        # Debounce: selection change delay timer
        self._sel_timer = QTimer(self)
        self._sel_timer.setSingleShot(True)
        self._sel_timer.setInterval(150)
        self._sel_timer.timeout.connect(self._on_selection_debounced)
        self._pending_sel_path = None

        # Debounce: navigate delay timer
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
        drive_bar.addWidget(QLabel("Drive:"))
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
        self.search_edit.setPlaceholderText("Search current directory...")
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

        # Use rowsAboutToBeRemoved (not aboutToRemoveRows)
        self.model.directoryLoaded.connect(self._on_directory_loaded)
        self.model.rowsAboutToBeRemoved.connect(lambda: self._invalidate_cache(self.current_path))

    # ---- Debounce: directory stats cache ----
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

    # ---- Debounce: delayed navigation ----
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

    # ---- Debounce: selection change ----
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

    # ---- Drive ----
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
        op_name = "Copy" if clipboard.operation == 'copy' else "Cut"
        src_name = clipboard.source_panel or "?"
        count = len(clipboard.items)
        is_cross = clipboard.is_cross_panel(self.panel_id)
        cross_mark = " [cross-panel]" if is_cross else ""
        names = ", ".join(os.path.basename(p) for p in clipboard.items[:3])
        if count > 3:
            names += f" ({count} items)"
        prefix = ">>> " if is_cross else ""
        self.clip_label.setText(f"{prefix}Pending {op_name} ({count} items): {names}  Source: {src_name} panel{cross_mark}")

    # ---- Context menu ----
    def _on_context_menu(self, pos):
        idx = self.view.indexAt(pos)
        has_sel = len(self.view.selectionModel().selectedRows()) > 0
        has_item = idx.isValid()
        menu = QMenu(self)
        a = QAction("Open", self)
        a.setEnabled(has_item)
        a.triggered.connect(lambda: self._handle_selected(idx))
        menu.addAction(a)
        a = QAction("Open With...", self)
        a.setEnabled(has_item)
        a.triggered.connect(lambda: self._open_with(idx))
        menu.addAction(a)
        menu.addSeparator()
        a = QAction("Rename", self)
        a.setEnabled(has_item)
        a.triggered.connect(lambda: self._rename_item(idx))
        menu.addAction(a)
        a = QAction("Copy", self)
        a.setEnabled(has_sel)
        a.triggered.connect(self._copy_selection)
        menu.addAction(a)
        a = QAction("Cut", self)
        a.setEnabled(has_sel)
        a.triggered.connect(self._cut_selection)
        menu.addAction(a)
        a = QAction("Paste", self)
        a.setEnabled(clipboard.has_data())
        a.triggered.connect(self._paste_here)
        menu.addAction(a)
        menu.addSeparator()
        a = QAction("Delete", self)
        a.setEnabled(has_sel)
        a.triggered.connect(lambda: self.parent()._delete_selected())
        menu.addAction(a)
        menu.addSeparator()
        a = QAction("Properties", self)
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
        prog, ok = QInputDialog.getText(self, "Open With", "Enter program name:")
        if ok and prog.strip():
            try:
                subprocess.Popen([prog.strip(), path])
            except Exception as e:
                QMessageBox.warning(self, "Error", f"Cannot launch program:\n{e}")

    def _rename_item(self, proxy_index):
        if not proxy_index.isValid():
            return
        src = self._source_index(proxy_index)
        old = self.model.filePath(src)
        old_name = os.path.basename(old)
        new_name, ok = QInputDialog.getText(self, "Rename", "New name:", text=old_name)
        if ok and new_name.strip() and new_name != old_name:
            try:
                os.rename(old, os.path.join(os.path.dirname(old), new_name.strip()))
                self.refresh()
            except OSError as e:
                QMessageBox.warning(self, "Error", f"Rename failed:\n{e}")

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
        d.setWindowTitle("Properties")
        d.setMinimumWidth(350)
        fl = QFormLayout(d)
        fl.addRow("Name:", QLabel(info.fileName()))
        fl.addRow("Path:", QLabel(info.absoluteFilePath()))
        fl.addRow("Type:", QLabel("Folder" if info.isDir() else "File"))
        fl.addRow("Size:", QLabel(format_size(info.size())))
        try:
            fl.addRow("Created:", QLabel(format_time(info.birthTime().toSecsSinceEpoch())))
        except Exception:
            fl.addRow("Created:", QLabel("Unknown"))
        fl.addRow("Modified:", QLabel(format_time(info.lastModified().toSecsSinceEpoch())))
        perms = [s for s, fn in [("Read", info.isReadable), ("Write", info.isWritable), ("Exec", info.isExecutable)] if fn()]
        fl.addRow("Permissions:", QLabel("/".join(perms) if perms else "None"))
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
#  Package manager panel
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
        self.status_label = QLabel("Detecting package manager...")
        sb.addWidget(self.status_label)
        sb.addStretch()
        self.refresh_btn = QPushButton("Refresh Installed")
        self.refresh_btn.clicked.connect(self._load_installed)
        sb.addWidget(self.refresh_btn)
        layout.addLayout(sb)

        sbar = QHBoxLayout()
        sbar.addWidget(QLabel("Search:"))
        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText("Enter package name keyword...")
        self.search_input.returnPressed.connect(self._search_packages)
        sbar.addWidget(self.search_input, 1)
        self.search_btn = QPushButton("Search")
        self.search_btn.clicked.connect(self._search_packages)
        sbar.addWidget(self.search_btn)
        layout.addLayout(sbar)

        self.result_table = QTableWidget(0, 3)
        self.result_table.setHorizontalHeaderLabels(["Package", "Version", "Description"])
        self.result_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeToContents)
        self.result_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeToContents)
        self.result_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.Stretch)
        self.result_table.setSelectionBehavior(QTableWidget.SelectRows)
        self.result_table.setSelectionMode(QTableWidget.SingleSelection)
        self.result_table.setEditTriggers(QTableWidget.NoEditTriggers)
        layout.addWidget(self.result_table, 1)

        bb = QHBoxLayout()
        self.install_btn = QPushButton("Install Selected")
        self.install_btn.clicked.connect(self._install_selected)
        bb.addWidget(self.install_btn)
        self.uninstall_btn = QPushButton("Uninstall Selected")
        self.uninstall_btn.clicked.connect(self._uninstall_selected)
        bb.addWidget(self.uninstall_btn)
        bb.addStretch()
        self.update_all_btn = QPushButton("Update All")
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
            self.status_label.setText(f"Package Manager: {self.pm.manager} (ready)")
            self._log("INFO", f"Detected package manager: {self.pm.manager}")
            self._load_installed()
        else:
            self.status_label.setText("No supported package manager detected")
            self._log("WARN", "No winget/choco/scoop/apt/dnf/pacman/brew detected")
            for b in [self.search_btn, self.install_btn, self.uninstall_btn, self.update_all_btn]:
                b.setEnabled(False)

    def _log(self, level, msg):
        self._do_log(level, msg)
        if self._log_callback:
            try:
                self._log_callback(level, f"[PkgMgr] {msg}")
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
        self._log("INFO", f"Progress: {c}/{t} - {n}")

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
            QMessageBox.information(self, "Notice", "Please enter a package name to search")
            return
        if not self.pm.is_available():
            QMessageBox.warning(self, "Error", "No supported package manager detected")
            return
        self._stop_worker()
        self.result_table.setRowCount(0)
        self._packages = []
        self.search_btn.setEnabled(False)
        self._log("INFO", f"Search package: {q}")
        self._set_worker(PackageWorker(TaskType.PKG_SEARCH, self.pm, q))

    def _install_selected(self):
        pkg_id = self._get_selected_pkg_id()
        if not pkg_id:
            QMessageBox.information(self, "Notice", "Please select a package first")
            return
        row = self.result_table.currentRow()
        display_name = self.result_table.item(row, 0).text() if row >= 0 else pkg_id
        if QMessageBox.question(
            self, "Confirm Install",
            f"Install '{display_name}'?\n\nPackage ID: {pkg_id}\nThis may require administrator privileges.",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No
        ) != QMessageBox.Yes:
            return
        self._stop_worker()
        self._log("INFO", f"Install: {display_name} (ID: {pkg_id})")
        self.install_btn.setEnabled(False)
        self._set_worker(PackageWorker(TaskType.PKG_INSTALL, self.pm, pkg_id))

    def _uninstall_selected(self):
        pkg_id = self._get_selected_pkg_id()
        if not pkg_id:
            QMessageBox.information(self, "Notice", "Please select a package first")
            return
        row = self.result_table.currentRow()
        display_name = self.result_table.item(row, 0).text() if row >= 0 else pkg_id
        if QMessageBox.question(
            self, "Confirm Uninstall",
            f"Uninstall '{display_name}'?\n\nPackage ID: {pkg_id}",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No
        ) != QMessageBox.Yes:
            return
        self._stop_worker()
        self._log("INFO", f"Uninstall: {display_name} (ID: {pkg_id})")
        self.uninstall_btn.setEnabled(False)
        self._set_worker(PackageWorker(TaskType.PKG_UNINSTALL, self.pm, pkg_id))

    def _update_all(self):
        if QMessageBox.question(
            self, "Confirm Update",
            "Update all system packages?\n\nThis may take a long time and requires administrator privileges.",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No
        ) != QMessageBox.Yes:
            return
        self._stop_worker()
        self._log("INFO", "Starting full system update...")
        self.update_all_btn.setEnabled(False)
        self._set_worker(PackageWorker(TaskType.PKG_UPDATE, self.pm, ""))

    def _load_installed(self):
        if not self.pm.is_available():
            return
        self._stop_worker()
        self.result_table.setRowCount(0)
        self._packages = []
        self.refresh_btn.setEnabled(False)
        self._log("INFO", "Loading installed packages...")
        self._set_worker(PackageWorker(TaskType.PKG_LIST, self.pm, ""))

    def shutdown(self):
        self._stop_worker()


# ============================================================
#  Text editor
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
        self.status.showMessage("Ready")
        self._setup_menu()
        QShortcut(QKeySequence("Ctrl+S"), self).activated.connect(self._save)
        QShortcut(QKeySequence("Ctrl+Shift+S"), self).activated.connect(self._save_as)
        QShortcut(QKeySequence("Ctrl+F"), self).activated.connect(self._find)
        QShortcut(QKeySequence("Ctrl+O"), self).activated.connect(self._open_file)
        self.editor.document().modificationChanged.connect(self._on_modified)
        if file_path and os.path.isfile(file_path):
            self._load(file_path)

    def _title(self):
        name = os.path.basename(self.file_path) if self.file_path else "Untitled"
        return f"{name}{'*' if self.editor.document().isModified() else ''} - Text Editor"

    def _setup_menu(self):
        mb = self.menuBar()
        fm = mb.addMenu("&File")
        for label, sc, slot in [
            ("&Open...", "Ctrl+O", self._open_file),
            ("&Save", "Ctrl+S", self._save),
            ("Save &As...", "Ctrl+Shift+S", self._save_as)
        ]:
            a = QAction(label, self)
            a.setShortcut(sc)
            a.triggered.connect(slot)
            fm.addAction(a)
        fm.addSeparator()
        a = QAction("&Close", self)
        a.setShortcut("Ctrl+W")
        a.triggered.connect(self.close)
        fm.addAction(a)

        em = mb.addMenu("&Edit")
        for label, sc, slot in [
            ("&Undo", "Ctrl+Z", self.editor.undo),
            ("&Redo", "Ctrl+Y", self.editor.redo),
            ("Cu&t", "Ctrl+X", self.editor.cut),
            ("&Copy", "Ctrl+C", self.editor.copy),
            ("&Paste", "Ctrl+V", self.editor.paste)
        ]:
            a = QAction(label, self)
            a.setShortcut(sc)
            a.triggered.connect(slot)
            em.addAction(a)
        em.addSeparator()
        a = QAction("&Find...", self)
        a.setShortcut("Ctrl+F")
        a.triggered.connect(self._find)
        em.addAction(a)
        a = QAction("Go to &Line...", self)
        a.setShortcut("Ctrl+G")
        a.triggered.connect(self._goto_line)
        em.addAction(a)

    def _load(self, path):
        try:
            with open(path, 'r', encoding='utf-8', errors='replace') as f:
                self.editor.setPlainText(f.read())
            self.editor.document().setModified(False)
            self.status.showMessage(f"Loaded: {path}")
        except Exception as e:
            self.status.showMessage(f"Load failed: {e}")

    def _open_file(self):
        p, _ = QFileDialog.getOpenFileName(self, "Open File", os.path.expanduser("~"), "All Files (*)")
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
            self.status.showMessage(f"Saved: {self.file_path}")
        except Exception as e:
            QMessageBox.warning(self, "Error", f"Save failed:\n{e}")

    def _save_as(self):
        p, _ = QFileDialog.getSaveFileName(self, "Save As", os.path.expanduser("~"), "All Files (*)")
        if p:
            self.file_path = p
            self._save()
            self.setWindowTitle(self._title())

    def _find(self):
        text, ok = QInputDialog.getText(self, "Find", "Enter text to find:")
        if ok and text:
            cur = self.editor.document().find(text, self.editor.textCursor())
            if not cur.isNull():
                self.editor.setTextCursor(cur)
                self.status.showMessage(f"Found: {text}")
            else:
                self.status.showMessage(f"Not found: {text}")

    def _goto_line(self):
        line, ok = QInputDialog.getInt(self, "Go to Line", "Line number:", 1, 1, 999999)
        if ok:
            lines = self.editor.toPlainText().split('\n')
            target = min(line, len(lines))
            cur = self.editor.textCursor()
            cur.movePosition(cur.Start)
            for _ in range(target - 1):
                cur.movePosition(cur.Down)
            self.editor.setTextCursor(cur)
            self.status.showMessage(f"Jumped to line {target}")

    def _on_modified(self, m):
        self.setWindowTitle(self._title())

    def closeEvent(self, e):
        if self.editor.document().isModified():
            if QMessageBox.question(
                self, "Unsaved Changes", "File has unsaved changes. Close anyway?",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No
            ) == QMessageBox.No:
                e.ignore()
                return
        e.accept()


# ============================================================
#  Main window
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

        # Log panel first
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

        # Set pkg manager log callback last
        self.pkg_panel.set_log_callback(self._log_from_pkg)

        self.log_panel.log("INFO", f"{APP_NAME} v{APP_VERSION} started")
        self.log_panel.log("INFO", f"System: {platform.system()} {platform.release()}")
        if html2text_core is not None:
            self.log_panel.log("INFO", "HTML parser: html2text_core")
        else:
            self.log_panel.log("WARN", "HTML parser: embedded fallback mode")

    def closeEvent(self, e):
        for w in self._workers:
            if w.isRunning():
                w.cancel()
                w.wait(2000)
        self._workers.clear()
        self.search_panel.shutdown()
        self.text_browser.shutdown()
        self.pkg_panel.shutdown()
        self.log_panel.log("INFO", "Application exiting")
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
        ctrl.addWidget(QLabel("Sort by:"))
        self.sort_combo = QComboBox()
        for label, mode in [("Name", 'name'), ("Size", 'size'), ("Time", 'time'), ("Type", 'type')]:
            self.sort_combo.addItem(label, mode)
        self.sort_combo.currentIndexChanged.connect(self._on_sort_changed)
        ctrl.addWidget(self.sort_combo)

        self.hidden_check = QCheckBox("Show hidden files")
        self.hidden_check.toggled.connect(self._on_hidden_toggled)
        ctrl.addWidget(self.hidden_check)
        ctrl.addStretch()

        self.toggle_search_btn = QPushButton("Search Panel")
        self.toggle_search_btn.setCheckable(True)
        self.toggle_search_btn.toggled.connect(self._toggle_search_panel)
        ctrl.addWidget(self.toggle_search_btn)

        self.toggle_pkg_btn = QPushButton("Package Manager")
        self.toggle_pkg_btn.setCheckable(True)
        self.toggle_pkg_btn.toggled.connect(self._toggle_pkg_panel)
        ctrl.addWidget(self.toggle_pkg_btn)

        self.toggle_log_btn = QPushButton("Log Panel")
        self.toggle_log_btn.setCheckable(True)
        self.toggle_log_btn.setChecked(True)
        self.toggle_log_btn.toggled.connect(self._toggle_log_panel)
        ctrl.addWidget(self.toggle_log_btn)

        # Vertical splitter
        self.splitter_v = QSplitter(Qt.Vertical)

        # Horizontal splitter
        self.splitter_h = QSplitter(Qt.Horizontal)
        self.left_panel = FilePanel('left')
        self.right_panel = FilePanel('right')
        self.splitter_h.addWidget(self.left_panel)
        self.splitter_h.addWidget(self.right_panel)
        self.splitter_h.setSizes([500, 500])

        # Bottom tabs
        self.bottom_tabs = QTabWidget()
        self.bottom_tabs.setTabPosition(QTabWidget.South)

        self.text_browser = TextBrowser()
        self.text_browser.log_signal.connect(self._on_browser_log)
        self.bottom_tabs.addTab(self.text_browser, "Web Browser")

        self.search_panel = SearchPanel()
        self.search_panel.set_log_callback(self._log_from_search)
        self.search_panel.item_activated.connect(self._on_search_result_activated)
        self.bottom_tabs.addTab(self.search_panel, "File Search")

        self.pkg_panel = PackageManagerPanel()
        self.bottom_tabs.addTab(self.pkg_panel, "Package Manager")
        self.bottom_tabs.addTab(self.log_panel, "Background Log")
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

        # Signal connections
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

        fm = mb.addMenu("&File")
        for label, sc, slot in [
            ("New &Folder...", "Ctrl+Shift+N", self._create_new_folder),
            ("New &File...", "Ctrl+N", self._create_new_file)
        ]:
            a = QAction(label, self)
            a.setShortcut(sc)
            a.triggered.connect(slot)
            fm.addAction(a)
        fm.addSeparator()
        a = QAction("Open &Editor", self)
        a.setShortcut("Ctrl+E")
        a.triggered.connect(self._open_editor_new)
        fm.addAction(a)
        fm.addSeparator()
        a = QAction("&Refresh", self)
        a.setShortcut("F5")
        a.triggered.connect(self._refresh_all)
        fm.addAction(a)
        fm.addSeparator()
        a = QAction("E&xit", self)
        a.setShortcut("Ctrl+Q")
        a.triggered.connect(self.close)
        fm.addAction(a)

        em = mb.addMenu("&Edit")
        for label, sc, slot in [
            ("&Copy", "Ctrl+C", self._copy_selection),
            ("Cu&t", "Ctrl+X", self._cut_selection),
            ("&Paste", "Ctrl+V", self._paste_here)
        ]:
            a = QAction(label, self)
            a.setShortcut(sc)
            a.triggered.connect(slot)
            em.addAction(a)
        em.addSeparator()
        a = QAction("&Rename", self)
        a.setShortcut("F2")
        a.triggered.connect(self._rename_current)
        em.addAction(a)
        em.addSeparator()
        a = QAction("&Delete", self)
        a.setShortcut("Delete")
        a.triggered.connect(self._delete_selected)
        em.addAction(a)

        vm = mb.addMenu("&View")
        a = QAction("Show &Hidden Files", self)
        a.setShortcut("Ctrl+H")
        a.setCheckable(True)
        a.toggled.connect(self._on_hidden_toggled)
        vm.addAction(a)
        self.act_hidden = a
        vm.addSeparator()
        for label, sc, slot in [
            ("&Sync Other Panel", "Ctrl+B", self._sync_panels),
            ("S&wap Panels", "Ctrl+Tab", self._swap_panels)
        ]:
            a = QAction(label, self)
            a.setShortcut(sc)
            a.triggered.connect(slot)
            vm.addAction(a)
        vm.addSeparator()
        for label, slot in [
            ("Show/Hide Log Panel", self._toggle_log_btn_action),
            ("Show/Hide Search Panel", self._toggle_search_btn_action),
            ("Show/Hide Package Manager", self._toggle_pkg_btn_action)
        ]:
            a = QAction(label, self)
            a.triggered.connect(slot)
            vm.addAction(a)

        sm = mb.addMenu("&Sort")
        for label, mode in [("By Name", 'name'), ("By Size", 'size'), ("By Time", 'time'), ("By Type", 'type')]:
            a = QAction(label, self)
            a.triggered.connect(lambda c, m=mode: self._set_sort(m))
            sm.addAction(a)

        bm = mb.addMenu("&Browser")
        a = QAction("Open Browser Panel", self)
        a.triggered.connect(self._focus_browser)
        bm.addAction(a)
        a = QAction("Enter URL...", self)
        a.setShortcut("Ctrl+Shift+U")
        a.triggered.connect(self._prompt_url)
        bm.addAction(a)
        a = QAction("Clear Content", self)
        a.triggered.connect(self.text_browser.clear)
        bm.addAction(a)

        pm = mb.addMenu("&Packages")
        a = QAction("Open Package Manager Panel", self)
        a.triggered.connect(self._focus_pkg)
        pm.addAction(a)
        a = QAction("Search Packages...", self)
        a.triggered.connect(self._prompt_pkg_search)
        pm.addAction(a)
        a = QAction("Refresh Installed List", self)
        a.triggered.connect(self.pkg_panel._load_installed)
        pm.addAction(a)
        a = QAction("Update All Packages", self)
        a.triggered.connect(self.pkg_panel._update_all)
        pm.addAction(a)

        srm = mb.addMenu("&Search")
        for label, sc, slot in [
            ("Global File Search...", "Ctrl+Shift+F", self._open_search_panel),
            ("Find in Panel...", "Ctrl+F", self._focus_search)
        ]:
            a = QAction(label, self)
            a.setShortcut(sc)
            a.triggered.connect(slot)
            srm.addAction(a)
        a = QAction("Clear Search", self)
        a.triggered.connect(self._clear_search)
        srm.addAction(a)

        hm = mb.addMenu("&Help")
        a = QAction("&About", self)
        a.triggered.connect(self._show_about)
        hm.addAction(a)

    def _setup_toolbar(self):
        tb = QToolBar("Main Toolbar")
        tb.setMovable(False)
        self.addToolBar(tb)
        for label, sc, slot in [
            ("Go Up", "Backspace", self._go_up),
            ("Refresh", None, self._refresh_all),
            ("New Folder", None, self._create_new_folder),
            ("Editor", None, self._open_editor_new),
            ("Copy", None, self._copy_selection),
            ("Cut", None, self._cut_selection),
            ("Paste", None, self._paste_here),
            ("Delete", "Delete", self._delete_selected),
            ("Search", None, self._open_search_panel),
            ("Web", None, self._prompt_url),
            ("Packages", None, self._focus_pkg)
        ]:
            a = QAction(label, self)
            if sc:
                a.setShortcut(sc)
            a.triggered.connect(slot)
            tb.addAction(a)
            if label in ("Paste", "Delete", "Packages"):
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

    # ---- Panel control ----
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
        url, ok = QInputDialog.getText(self, "Browse Web", "Enter URL (http/https optional):", text="https://")
        if ok and url.strip():
            self.bottom_tabs.setCurrentWidget(self.text_browser)
            self.text_browser.load_url(url.strip())

    def _prompt_pkg_search(self):
        q, ok = QInputDialog.getText(self, "Search Packages", "Enter package name:")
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

    # ---- Events ----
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
            self.log_panel.log("INFO", f"Open editor: {os.path.basename(path)}")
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
        self.status_left.setText(f"Path: {path}  |  Dirs: {dirs}  Files: {files}  Total: {format_size(total)}")
        sel = p.get_selected_paths()
        if len(sel) == 1:
            info = QFileInfo(sel[0])
            self.status_right.setText(f"Selected: {info.fileName()}{'/' if info.isDir() else f' ({format_size(info.size())})'}")
        elif len(sel) > 1:
            self.status_right.setText(f"{len(sel)} items selected")
        else:
            self.status_right.setText("")

    def _on_search_active(self, text):
        p = self.sender()
        if p:
            self.status_left.setText(f"Search: '{text}'  (press Esc to clear)")

    def _on_clipboard_changed(self, src_id):
        self.left_panel.update_clipboard_hint()
        self.right_panel.update_clipboard_hint()
        if clipboard.has_data():
            op = "Copy" if clipboard.operation == 'copy' else "Cut"
            self.log_panel.log("INFO", f"Clipboard: {op} {len(clipboard.items)} items, source: {src_id} panel")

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

    # ---- File operations (background) ----
    def _paste_with_thread(self, items, operation, dest, src_id):
        is_cross = clipboard.is_cross_panel(src_id)
        op = "Copy" if operation == 'copy' else "Move"
        self.log_panel.log("INFO", f"Start {op}: {len(items)} items -> {dest}{' [cross-panel]' if is_cross else ''}")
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
        self.log_panel.log("INFO", f"Start delete: {len(paths)} items")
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

    # ---- File operations (simple) ----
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
        name, ok = QInputDialog.getText(self, "New Folder", "Enter folder name:")
        if ok and name.strip():
            path = os.path.join(p.get_current_path(), name.strip())
            try:
                os.makedirs(path, exist_ok=False)
                p.refresh()
                self.log_panel.log("INFO", f"Created folder: {path}")
            except OSError as e:
                QMessageBox.warning(self, "Error", f"Create folder failed:\n{e}")

    def _create_new_file(self):
        p = self.active_panel()
        name, ok = QInputDialog.getText(self, "New File", "Enter file name:")
        if ok and name.strip():
            path = os.path.join(p.get_current_path(), name.strip())
            try:
                open(path, 'w').close()
                p.refresh()
                self.log_panel.log("INFO", f"Created file: {path}")
            except OSError as e:
                QMessageBox.warning(self, "Error", f"Create file failed:\n{e}")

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
            self, "Confirm Delete",
            f"Delete the following {len(paths)} item(s)?\n\n" + "\n".join(os.path.basename(x) for x in paths[:10]) + ("\n..." if len(paths) > 10 else ""),
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No
        ) == QMessageBox.Yes:
            self._delete_with_thread(paths)

    def _show_about(self):
        QMessageBox.about(
            self, "About",
            f"<b>{APP_NAME}</b><br>Version: v{APP_VERSION}<br>"
            "Cross-platform file manager based on PySide6<br>"
            "Graphical package manager + drive selector + text browser<br>"
            "Debounced scroll + package manager ID fix"
        )

    def _update_status(self):
        self._on_selection_changed(None)


# ============================================================
#  Entry point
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
