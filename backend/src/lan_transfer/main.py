"""桌面入口：uv run main.py / 双击 exe 启动

- 桌面模式（默认）：pywebview 原生窗口加载网页，下载时弹原生"另存为"对话框选路径
- 服务模式：uv run main.py --server-only，纯后台服务器（手机扫码用），不弹窗口

线程/进程模型（onefile 单文件兼容）：
  pywebview 强制要求主线程，而 onefile 下 uvicorn 放后台线程会被 GUI 消息循环饿死。
  因此采用进程分离：主进程跑 GUI，HTTP 服务放独立子进程（Windows spawn 模式）。
"""
import io
import json
import multiprocessing
import os
import psutil
import socket
import sqlite3
import sys
import threading
import time
import urllib.parse
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import uvicorn

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))  # backend/src

# ---------------------------------------------------------------------------
# --windowed 打包（无 cmd 黑窗）下 sys.stdout/stderr 为 None，
# 任何 print / logging 都会立即崩溃。这里最先重定向到数据目录的 app.log
# （尚未确定数据目录时先落在 exe/脚本旁兜底），兼顾安全与可排查性。
# 放在 import lan_transfer.app 之前：multiprocessing spawn 的服务子进程同样执行本段，
# 且其环境里 LFT_DATA_DIR 已由 GUI 进程注入，日志直接随数据目录走。
# ---------------------------------------------------------------------------
def _ensure_stdio(preferred_dir: str | None = None) -> None:
    try:
        if preferred_dir:
            base = preferred_dir
        else:
            env = os.environ.get("LFT_DATA_DIR")
            base = (env if env and os.path.isdir(env) else None) or (
                os.path.dirname(sys.executable)
                if getattr(sys, "frozen", False)
                else os.path.dirname(os.path.abspath(__file__))
            )
        log_path = os.path.join(base, "app.log")
        # 日志轮转：超过 2MB 时改名 .old 重新开始，防止无限膨胀
        try:
            if os.path.exists(log_path) and os.path.getsize(log_path) > 2 * 1024 * 1024:
                old = log_path + ".old"
                if os.path.exists(old):
                    os.remove(old)
                os.replace(log_path, old)
        except OSError:
            pass
        log = lambda: open(log_path, "a", encoding="utf-8", buffering=1)
        if sys.stdout is None or preferred_dir:
            sys.stdout = log()
        if sys.stderr is None or preferred_dir:
            sys.stderr = log()
    except OSError:
        if sys.stdout is None:
            sys.stdout = open(os.devnull, "w")
        if sys.stderr is None:
            sys.stderr = open(os.devnull, "w")


_ensure_stdio()

# 未捕获异常（含 GUI 子线程）落盘 app.log，任何崩溃都有迹可循
def _uncaught_hook(exc_type, exc_value, exc_tb) -> None:
    import traceback
    try:
        traceback.print_exception(exc_type, exc_value, exc_tb, file=sys.stderr)
    except Exception:
        pass

def _thread_hook(args) -> None:
    import traceback
    try:
        sys.stderr.write(
            f"[未捕获线程异常] {args.thread.name}: {args.exc_type.__name__}: {args.exc_value}\n"
        )
        traceback.print_exception(args.exc_type, args.exc_value, args.exc_tb, file=sys.stderr)
    except Exception:
        pass

sys.excepthook = _uncaught_hook
if hasattr(sys, "threading_excepthook"):
    sys.threading_excepthook = _thread_hook

SERVER_ONLY = "--server-only" in sys.argv

# ---------------------------------------------------------------------------
# 轻量路径/端口工具（GUI/监督进程使用）：
# FastAPI 全家桶只允许在服务子进程内加载（server_process_entry 里延迟 import），
# GUI 进程解压后立刻 import pywebview 弹窗口，感知启动速度大幅提升。
# ---------------------------------------------------------------------------
PORT_CANDIDATES = [7391, 7392, 7393, 7394, 7395]


def pick_free_port() -> int:
    for port in PORT_CANDIDATES:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                s.bind(("0.0.0.0", port))
                return port
            except OSError:
                continue
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("0.0.0.0", 0))
        return s.getsockname()[1]


def get_local_ip() -> str:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"


def get_local_ips() -> list[str]:
    """轻量枚举本机 IPv4 候选地址（GUI/监督进程使用，不加载 FastAPI）"""
    ips: set[str] = set()
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ips.add(info[4][0])
    except OSError:
        pass
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            ips.add(s.getsockname()[0])
    except OSError:
        pass
    return sorted(ips)


SELECTED_PORT = pick_free_port()
BASE_URL = f"http://{get_local_ip()}:{SELECTED_PORT}"


def _exe_dir() -> str:
    """exe/脚本旁的默认位置：exe 模式为 exe 目录；开发模式为项目根（含 pyproject.toml）"""
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    d = os.path.dirname(os.path.abspath(__file__))
    for _ in range(4):
        if os.path.exists(os.path.join(d, "pyproject.toml")):
            return d
        parent = os.path.dirname(d)
        if parent == d:
            break
        d = parent
    return os.path.dirname(os.path.abspath(__file__))


def _data_dir() -> str:
    """数据目录（transfers.db / uploads / app.log）。
    GUI 进程首次选择后通过 LFT_DATA_DIR 环境变量注入整条进程链"""
    env = os.environ.get("LFT_DATA_DIR")
    if env and os.path.isdir(env):
        return env
    return _exe_dir()


def _pick_data_dir_dialog() -> str | None:
    """首次使用的原生对话框：先说明用途，再选文件夹。取消返回 None"""
    try:
        import tkinter as tk
        from tkinter import filedialog, messagebox

        root = tk.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        messagebox.showinfo(
            "局域网文件互传 · 首次使用",
            "请选择一个文件夹，用于保存：\n\n"
            "  · 传输记录数据库（transfers.db）\n"
            "  · 接收到的上传文件（uploads）\n"
            "  · 运行日志\n\n"
            "建议放在文档、D 盘或移动硬盘，勿选系统盘根目录。",
            parent=root,
        )
        path = filedialog.askdirectory(
            title="选择数据保存文件夹", parent=root, initialdir=os.path.expanduser("~")
        )
        root.destroy()
        return path or None
    except Exception as e:
        print(f"数据目录对话框异常: {e}", flush=True)
        return None


DATA_POINTER = "data-dir.txt"  # exe 旁唯一生成的文件：记录用户选择的数据目录


def resolve_data_dir(base_dir: str | None = None, ask=None, persist: bool | None = None) -> str:
    """确定数据目录（仅 exe 用户可见交互，开发模式默认沿用脚本目录）：
    1. exe 旁已有 data-dir.txt 指针 → 直接沿用（指针指向的目录消失则重新选择）
    2. exe 旁已有 transfers.db → 老用户静默沿用，绝不弹框、绝不移动已有数据
    3. 真正首次使用 → 弹原生对话框选择；取消则回退 exe 目录
    结果写回指针文件。ask 参数供测试注入目录选择函数。"""
    base = base_dir or _exe_dir()
    if persist is None:
        persist = getattr(sys, "frozen", False)
    pointer = os.path.join(base, DATA_POINTER)
    if os.path.exists(pointer):
        try:
            saved = open(pointer, encoding="utf-8", errors="ignore").read().strip()
            if saved and os.path.isdir(saved):
                return saved
        except OSError:
            pass
    if os.path.exists(os.path.join(base, "transfers.db")):
        return base
    chosen = ask() if ask else None
    if not chosen:
        chosen = base
    try:
        os.makedirs(chosen, exist_ok=True)
    except OSError:
        chosen = base
    if persist:
        try:
            with open(pointer, "w", encoding="utf-8") as f:
                f.write(chosen)
        except OSError:
            pass
    return chosen


def _db_get_transfer(transfer_id: int):
    """轻量 SQLite 查询（监督进程控制端点使用，不加载 FastAPI）"""
    db_path = os.path.join(_data_dir(), "transfers.db")
    try:
        conn = sqlite3.connect(db_path, timeout=15)
        conn.row_factory = sqlite3.Row
        try:
            row = conn.execute(
                "SELECT * FROM transfers WHERE id = ?", (transfer_id,)
            ).fetchone()
            return dict(row) if row else None
        finally:
            conn.close()
    except sqlite3.Error:
        return None


# ---------------------------------------------------------------------------
# stderr 噪音过滤器：pywebview 6.x 在 Windows 通过 pythonnet 反射访问
# WinForms/WebView2 属性时会产生大量已知告警（COM 跨线程 / 递归探测），
# 均为内部捕获、不影响功能，但会刷屏。这里按行精准过滤这些噪音，
# 保留其余所有真实错误输出。
# ---------------------------------------------------------------------------
class PywebviewNoiseFilter(io.TextIOBase):
    NOISE_MARKERS = (
        "[pywebview] Error",
        "Microsoft.Web.WebView2",
        "System.StubHelpers",
        "System.RuntimeMethodHandle",
        "--- 内部异常堆栈跟踪的结尾 ---",
        "CoreWebView2Controller",
        "ICoreWebView2",
        "   在 Microsoft.Web",
        "   在 System.",
    )

    def __init__(self, raw):
        self._raw = raw
        self._buf = ""

    def write(self, s):
        self._buf += s
        while "\n" in self._buf:
            line, self._buf = self._buf.split("\n", 1)
            if any(m in line for m in self.NOISE_MARKERS):
                # 关键：噪音行直接丢弃、绝不写盘。
                # GUI 主线程里每秒数十次同步磁盘写会拖死消息循环（窗口"未响应"）
                continue
            try:
                self._raw.write(line + "\n")
                self._raw.flush()
            except (OSError, ValueError):
                pass
        return len(s)

    def flush(self):
        try:
            self._raw.flush()
        except (OSError, ValueError):
            pass

    def isatty(self):
        return False


def install_stderr_filter() -> None:
    """桌面模式下安装 stderr 过滤器（stderr 不可用时跳过）"""
    try:
        if sys.stderr is not None:
            sys.stderr = PywebviewNoiseFilter(sys.stderr)
    except (OSError, ValueError):
        pass


# ---------------------------------------------------------------------------
# 桌面能力函数（由监督进程的控制 HTTP 端点调用）
# 注意：pywebview 6.x 的 js_api 在 windowed+onefile 环境会引发 COM 死锁
# （窗口"未响应"），因此桌面能力全部改走"前端 fetch → 监督进程控制端点"，
# GUI 进程零 Python 交互，从架构上移除卡死路径。
# ---------------------------------------------------------------------------
def select_save_path(filename: str):
    """tkinter 原生"另存为"对话框（纯 Tcl/Tk，稳定可靠），取消返回 None"""
    try:
        import tkinter as tk
        from tkinter import filedialog

        root = tk.Tk()
        root.withdraw()                      # 隐藏主窗口
        root.attributes("-topmost", True)    # 对话框置顶
        root.update()
        path = filedialog.asksaveasfilename(
            title="选择保存位置",
            initialfile=filename or "download",
            parent=root,
        )
        root.destroy()
        return path or None
    except Exception as e:
        print(f"保存对话框异常: {e}", flush=True)
        return None


def select_folder_path(title: str = "选择保存位置"):
    """tkinter 原生"选择文件夹"对话框，取消返回 None"""
    try:
        import tkinter as tk
        from tkinter import filedialog

        root = tk.Tk()
        root.withdraw()                      # 隐藏主窗口
        root.attributes("-topmost", True)    # 对话框置顶
        root.update()
        path = filedialog.askdirectory(title=title, parent=root)
        root.destroy()
        return path or None
    except Exception as e:
        print(f"文件夹对话框异常: {e}", flush=True)
        return None


def save_transfer(transfer_id: int, dest_path: str):
    """把传输记录保存到用户选择的路径（分块复制，支持大文件）"""
    try:
        record = _db_get_transfer(int(transfer_id))
        if record is None:
            return {"ok": False, "error": "记录不存在"}
        if record["type"] == "text":
            with open(dest_path, "w", encoding="utf-8") as f:
                f.write(record["filepath"])
            return {"ok": True, "path": dest_path}
        src = record["filepath"]
        if not os.path.exists(src):
            return {"ok": False, "error": "本地文件不存在"}
        with open(src, "rb") as fin, open(dest_path, "wb") as fout:
            while True:
                chunk = fin.read(1024 * 1024)
                if not chunk:
                    break
                fout.write(chunk)
        return {"ok": True, "path": dest_path}
    except PermissionError:
        return {"ok": False, "error": "没有写入权限，请换一个保存位置"}
    except OSError as e:
        return {"ok": False, "error": f"保存失败：{e}"}


def _db_list_file_transfers(ids: list[int] | None = None) -> list[dict]:
    """读取文件类传输记录（监督进程只读 SQLite，WAL 模式下与服务进程并发安全）；
    ids 不为空时仅返回所选记录"""
    db_path = os.path.join(_data_dir(), "transfers.db")
    try:
        conn = sqlite3.connect(db_path, timeout=15)
        try:
            if ids:
                marks = ",".join("?" for _ in ids)
                cur = conn.execute(
                    f"SELECT id, filename, filepath FROM transfers WHERE type = 'file' AND id IN ({marks}) ORDER BY id ASC",
                    [int(i) for i in ids],
                )
            else:
                cur = conn.execute(
                    "SELECT id, filename, filepath FROM transfers WHERE type = 'file' ORDER BY id ASC"
                )
            return [{"id": r[0], "filename": r[1], "filepath": r[2]} for r in cur.fetchall()]
        finally:
            conn.close()
    except (sqlite3.Error, ValueError) as e:
        print(f"[监督] 读取传输记录失败: {e}", flush=True)
        return []


def _unique_dest(directory: str, filename: str) -> str:
    """目标目录内唯一化文件名：同名或批内重名自动 _1/_2，绝不覆盖已有文件"""
    safe = os.path.basename(filename.replace("\\", "/")) or "file"
    stem, ext = os.path.splitext(safe)
    if not stem:
        stem, ext = "file", ext
    candidate = os.path.join(directory, safe)
    n = 1
    while os.path.exists(candidate):
        candidate = os.path.join(directory, f"{stem}_{n}{ext}")
        n += 1
    return candidate


def save_all_files(dest_dir: str, ids: list[int] | None = None):
    """把文件类传输记录批量复制到指定目录（分块复制，支持大文件）；
    ids 不为空时仅复制所选记录"""
    try:
        dest_dir = os.path.abspath(os.path.expanduser(dest_dir))
        if not os.path.isdir(dest_dir):
            return {"ok": False, "error": "目标目录不存在或不可用"}
        rows = _db_list_file_transfers(ids)
        copied = missing = 0
        errors: list[str] = []
        total_bytes = 0
        for row in rows:
            src = row["filepath"] or ""
            if not src or not os.path.exists(src):
                missing += 1
                errors.append(f"{row['filename']}: 本地文件不存在")
                continue
            try:
                dest = _unique_dest(dest_dir, row["filename"] or f"transfer_{row['id']}")
                with open(src, "rb") as fin, open(dest, "wb") as fout:
                    while True:
                        chunk = fin.read(1024 * 1024)
                        if not chunk:
                            break
                        fout.write(chunk)
                copied += 1
                try:
                    total_bytes += os.path.getsize(dest)
                except OSError:
                    pass
            except PermissionError:
                errors.append(f"{row['filename']}: 没有写入权限")
            except OSError as e:
                errors.append(f"{row['filename']}: {e}")
        return {
            "ok": copied > 0 or len(rows) == 0,
            "path": dest_dir,
            "total": len(rows),
            "copied": copied,
            "missing": missing,
            "bytes": total_bytes,
            "error_count": len(errors),
            "errors": errors[:5],
        }
    except Exception as e:
        return {"ok": False, "error": f"保存失败：{e}"}


# ---------------------------------------------------------------------------
# 服务子进程入口（Windows spawn 模式：子进程重新 import 本模块）
# FastAPI 全家桶只在这里加载——GUI/监督进程保持轻量，启动秒开
# ---------------------------------------------------------------------------
def server_process_entry(port: int) -> None:
    """独立子进程跑 HTTP 服务：自己的主线程跑事件循环，与 GUI 进程零干扰"""
    os.environ["LFT_PORT"] = str(port)  # import app 前注入，保证 BASE_URL/二维码端口一致
    from lan_transfer.app import app  # 延迟 import：重依赖只进服务子进程

    # 自监控：监督进程被硬杀时（如关窗流程里 GUI 直接 terminate 监督进程，
    # 它来不及带走本进程），本进程自动退出，不留孤儿占用端口/app.log
    def _parent_watchdog() -> None:
        parent = multiprocessing.parent_process()
        while True:
            time.sleep(2)
            try:
                if parent is None or not parent.is_alive():
                    print("[服务] 监督进程已退出，服务进程自动退出", flush=True)
                    os._exit(0)
            except Exception:
                os._exit(0)

    threading.Thread(target=_parent_watchdog, daemon=True).start()
    uvicorn.run(app, host="0.0.0.0", port=port, log_level="warning")


def wait_port_ready(port: int, timeout_s: float = 8.0) -> bool:
    """轮询等待服务端口就绪"""
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.3):
                return True
        except OSError:
            time.sleep(0.1)
    return False


# ---------------------------------------------------------------------------
# 监督子进程入口：无 GUI 环境，Python 线程调度正常，看门狗可靠
# （GUI 主进程的 WinForms 消息循环会饿死其内的 Python 后台线程，
#   因此存活监督必须放在独立进程里做）
# ---------------------------------------------------------------------------
CONTROL_DIALOG_LOCK = threading.Lock()  # 全局同一时刻只允许一个 Tk 保存对话框


def _validate_dest_path(dest: str) -> str | None:
    """保存目标路径基本校验：必须是绝对路径、不是目录、父目录存在"""
    if not dest:
        return None
    dest = os.path.abspath(os.path.expanduser(dest))
    if not os.path.splitdrive(dest)[0]:  # 无盘符（Windows 要求绝对路径）
        return None
    if os.path.isdir(dest):
        return None
    if not os.path.isdir(os.path.dirname(dest)):
        return None
    return dest


class ControlServer(ThreadingHTTPServer):
    """控制端点服务器：记录主服务端口与可信来源（本机地址白名单）"""
    daemon_threads = True

    def __init__(self, address, handler, main_port: int):
        super().__init__(address, handler)
        self.main_port = main_port
        # 仅信任"本机地址 + 主服务端口"的页面（127.0.0.1 / localhost / 本机各网卡 IP）
        self.allowed_hosts = {"127.0.0.1", "localhost"} | set(get_local_ips())


def _origin_allowed(handler: "DesktopControlHandler", origin: str) -> bool:
    """校验 Origin：host 必须是本机地址，port 必须等于主服务端口。
    防止用户浏览任意恶意网页时，该网页调用本端点覆盖本机文件。"""
    try:
        parts = urllib.parse.urlsplit(origin)
    except ValueError:
        return False
    host = (parts.hostname or "").lower()
    if not host:
        return False
    port = parts.port or (443 if parts.scheme == "https" else 80)
    allowed = {h.lower() for h in handler.server.allowed_hosts}
    return host in allowed and port == handler.server.main_port


class DesktopControlHandler(BaseHTTPRequestHandler):
    """桌面控制端点（仅绑定 127.0.0.1，局域网设备无法访问）：
    POST /desktop/select-save     -> 弹 tkinter 另存为对话框，返回 {path}
    POST /desktop/save-transfer   -> 把传输记录复制到指定路径，返回 {ok, path/error}
    POST /desktop/select-folder   -> 弹 tkinter 选择文件夹对话框，返回 {path}
    POST /desktop/save-all        -> 把全部文件记录批量复制到指定目录，返回 {ok, copied,...}
    GET  /desktop/ping            -> 健康检查

    安全：POST 强制校验 Origin（本机地址+主端口）与 Content-Type: application/json，
    恶意网页的跨站请求一律 403，无法覆盖本机文件。
    """
    def log_message(self, *args):  # 静默访问日志
        pass

    def _cors(self):
        origin = self.headers.get("Origin")
        if origin and _origin_allowed(self, origin):
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")

    def _json(self, obj, code=200):
        body = json.dumps(obj).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self._cors()
        self.end_headers()
        self.wfile.write(body)

    def do_OPTIONS(self):
        origin = self.headers.get("Origin")
        if origin and _origin_allowed(self, origin):
            self.send_response(204)
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type")
            self.send_header("Content-Length", "0")
            self.end_headers()
        else:
            self.send_response(403)
            self.end_headers()

    def do_GET(self):
        if self.path == "/desktop/ping":
            self._json({"ok": True})
        else:
            self._json({"ok": False}, 404)

    def _check_post(self) -> bool:
        origin = self.headers.get("Origin")
        if not origin or not _origin_allowed(self, origin):
            print(f"[控制端点] 拒绝请求（Origin 不受信任）：{self.path} Origin={origin}", flush=True)
            self._json({"ok": False, "error": "Origin 不受信任"}, 403)
            return False
        ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if ctype != "application/json":
            self._json({"ok": False, "error": "Content-Type 必须为 application/json"}, 415)
            return False
        return True

    def do_POST(self):
        try:
            self._do_post_inner()
        except Exception as e:
            # 兜底：任何未预期异常都以 JSON 返回 500，绝不断连（保证前端有明确提示）
            print(f"[控制端点] 处理异常: {e}", flush=True)
            try:
                self._json({"ok": False, "error": f"内部错误：{e}"}, 500)
            except OSError:
                pass

    def _do_post_inner(self):
        if not self._check_post():
            return
        length = int(self.headers.get("Content-Length", 0) or 0)
        if length > 64 * 1024:  # 正常载荷极小，超大请求直接拒绝
            self._json({"ok": False, "error": "请求体过大"}, 413)
            return
        try:
            payload = json.loads(self.rfile.read(length) or b"{}")
        except Exception:
            self._json({"ok": False, "error": "bad json"}, 400)
            return
        if self.path == "/desktop/select-save":
            # 非阻塞抢锁：并发点下载立即返回 429，而不是排队叠出多个 Tk 对话框
            if not CONTROL_DIALOG_LOCK.acquire(blocking=False):
                self._json({"ok": False, "error": "已有保存对话框打开，请先处理"}, 429)
                return
            try:
                path = select_save_path(str(payload.get("filename") or "download"))
            finally:
                CONTROL_DIALOG_LOCK.release()
            self._json({"path": path})
        elif self.path == "/desktop/save-transfer":
            dest = _validate_dest_path(str(payload.get("path") or ""))
            if not dest:
                self._json({"ok": False, "error": "目标路径无效"}, 400)
                return
            try:
                tid = int(payload.get("id") or 0)
            except (TypeError, ValueError):
                self._json({"ok": False, "error": "记录 ID 无效"}, 400)
                return
            self._json(save_transfer(tid, dest))
        elif self.path == "/desktop/select-folder":
            # 非阻塞抢锁：与另存为对话框共用互斥，避免叠出多个 Tk 对话框
            if not CONTROL_DIALOG_LOCK.acquire(blocking=False):
                self._json({"ok": False, "error": "已有对话框打开，请先处理"}, 429)
                return
            try:
                path = select_folder_path("选择保存全部文件的位置")
            finally:
                CONTROL_DIALOG_LOCK.release()
            self._json({"path": path})
        elif self.path == "/desktop/save-all":
            dest = os.path.abspath(os.path.expanduser(str(payload.get("path") or "")))
            if not dest or not os.path.isdir(dest):
                self._json({"ok": False, "error": "目标目录无效"}, 400)
                return
            raw_ids = payload.get("ids")
            sel_ids: list[int] | None = None
            if isinstance(raw_ids, list):
                try:
                    sel_ids = [int(x) for x in raw_ids if isinstance(x, (int, str)) and str(x).strip()]
                except (TypeError, ValueError):
                    self._json({"ok": False, "error": "ids 参数无效"}, 400)
                    return
            self._json(save_all_files(dest, sel_ids))
        else:
            self._json({"ok": False}, 404)


def supervisor_process_entry(port: int) -> None:
    # 桌面控制端点：前端"另存为"通过它调用 tkinter 对话框与文件复制
    os.environ["LFT_PORT"] = str(port)  # 服务孙进程 import app 时读取，保证端口一致
    control_port = port + 100
    try:
        control_server = ControlServer(("127.0.0.1", control_port), DesktopControlHandler, port)
        threading.Thread(target=control_server.serve_forever, daemon=True).start()
        print(f"[监督] 桌面控制端点已启动：127.0.0.1:{control_port}", flush=True)
    except OSError as e:
        print(f"[监督] 控制端点启动失败（{e}），下载将退回浏览器模式", flush=True)

    restarts = 0
    proc = multiprocessing.Process(target=server_process_entry, args=(port,), daemon=True)
    proc.start()
    if not wait_port_ready(port, timeout_s=15):
        print("[监督] 服务孙进程启动失败", flush=True)
        proc.terminate()
        return
    print("[监督] 服务进程已启动", flush=True)
    parent = multiprocessing.parent_process()
    while True:
        time.sleep(3)
        # 父进程心跳：GUI 被强杀时，监督进程自动带走服务退出，不留残留占用端口
        if parent is not None and not parent.is_alive():
            print("[监督] 父进程已退出，关闭服务", flush=True)
            proc.terminate()
            os._exit(0)
        if proc.is_alive():
            continue
        if restarts >= 5:
            print("[监督] 服务进程多次崩溃，停止自动重启", flush=True)
            return
        restarts += 1
        print(f"[看门狗] 服务进程意外退出，自动重启（第 {restarts} 次）", flush=True)
        proc = multiprocessing.Process(target=server_process_entry, args=(port,), daemon=True)
        proc.start()
        if not wait_port_ready(port, timeout_s=15):
            print("[监督] 重启后服务仍不可用", flush=True)
            return
        print("[监督] 服务已恢复", flush=True)


def try_focus_existing_window() -> bool:
    """按标题查找已有应用窗口并置于前台（成功返回 True）"""
    try:
        import ctypes
        user32 = ctypes.windll.user32
        hwnd = user32.FindWindowW(None, "局域网文件互传")
        if not hwnd:
            return False
        user32.ShowWindow(hwnd, 9)  # SW_RESTORE（从最小化恢复）
        user32.SetForegroundWindow(hwnd)
        return True
    except Exception:
        return False


def single_instance_check() -> bool:
    """单实例锁（psutil 实现，跨编码可靠）。
    - 已有实例且窗口存在：窗口置前 + 提示，退出本实例
    - 孤儿服务残留（窗口不存在但服务进程还活着）：自动清理后正常启动
    - 端口被其他程序占用：提示后退出
    """
    for port in range(7391, 7396):
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.3):
                pass
        except OSError:
            continue  # 端口空闲

        # 1) 已有窗口：置前 + 提示
        if try_focus_existing_window():
            try:
                import ctypes
                ctypes.windll.user32.MessageBoxW(
                    0,
                    "局域网文件互传已在运行，已将窗口置于前台。",
                    "提示", 0x40,
                )
            except Exception:
                print(f"检测到已有实例（端口 {port}），已将其窗口置于前台", flush=True)
            return True

        # 2) 无窗口：查监听进程名
        listener_pid, listener_name = None, None
        if psutil:
            try:
                for c in psutil.net_connections(kind="tcp"):
                    if c.status == psutil.CONN_LISTEN and c.laddr and c.laddr.port == port:
                        listener_pid = c.pid
                        break
                if listener_pid:
                    listener_name = psutil.Process(listener_pid).name()
            except Exception:
                pass

        # 3) 本应用的孤儿服务：自动清理后继续启动
        # exe 打包后进程名是 lan-transfer.exe；开发模式还须校验命令行，
        # 避免误杀恰好监听该端口的其他 Python 程序
        if getattr(sys, "frozen", False):
            is_ours = listener_name and "lan-transfer" in listener_name.lower()
        else:
            cmdline = ""
            if listener_pid:
                try:
                    cmdline = " ".join(psutil.Process(listener_pid).cmdline()).lower()
                except Exception:
                    pass
            is_ours = bool(listener_name)
            is_ours = is_ours and listener_name.lower() in ("python.exe", "pythonw.exe")
            is_ours = is_ours and ("main.py" in cmdline or "app.py" in cmdline)
        if is_ours:
            print(f"[单实例] 清理孤儿服务进程（PID {listener_pid}）后重新启动", flush=True)
            try:
                psutil.Process(listener_pid).kill()
            except Exception:
                try:
                    os.kill(listener_pid, 9)
                except OSError:
                    pass
            time.sleep(0.5)
            continue

        # 4) 端口被其他程序占用：提示后退出
        try:
            import ctypes
            ctypes.windll.user32.MessageBoxW(
                0,
                f"端口 {port} 被其他程序占用（{listener_name or '未知进程'}），无法启动。请结束该程序后重试。",
                "提示", 0x30,
            )
        except Exception:
            print(f"端口 {port} 被占用（PID {listener_pid}），无法启动", flush=True)
        return True
    return False


def _loading_html() -> str:
    """启动加载页：窗口立即显示，页面内 JS 探测服务就绪后自动跳转主界面
    （跳转 URL 带 ?desktop=1，进入桌面下载模式）。

    关键：轮询与跳转一律用 127.0.0.1（回环地址永远绕过系统代理且本机必达）。
    若用局域网 IP（如校园网 100.92.x），WebView2 会把请求交给系统代理，
    代理无法连回本机端口，加载页会永久卡死（ProxyOverride 通常不含 CGNAT 网段）。
    """
    local_base = f"http://127.0.0.1:{SELECTED_PORT}"
    return """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>局域网文件互传</title><style>
body{margin:0;height:100vh;display:flex;align-items:center;justify-content:center;
background:#f8fafc;font-family:-apple-system,"Segoe UI","Microsoft YaHei",sans-serif;color:#334155}
.box{text-align:center}
.spinner{width:44px;height:44px;border:4px solid #e2e8f0;border-top-color:#2563eb;
border-radius:50%;animation:spin 1s linear infinite;margin:0 auto 18px}
@keyframes spin{to{transform:rotate(360deg)}}
h2{margin:0 0 8px;font-size:18px;color:#0f172a}
p{margin:0;color:#64748b;font-size:13px}
</style></head><body><div class="box">
<div class="spinner"></div><h2>服务启动中…</h2>
<p>首次启动需要初始化环境，请稍候</p></div>
<script>
const LOCAL = "__LOCAL_BASE__";
let tries = 0;
const timer = setInterval(async () => {
  tries++;
  try {
    const r = await fetch(LOCAL + "/api/transfers", { cache: "no-store" });
    if (r.ok) { clearInterval(timer); location.replace(LOCAL + "/?desktop=1"); return; }
  } catch (e) {}
  if (tries > 240) {
    document.querySelector("p").textContent = "启动超时，请关闭窗口后重试";
    clearInterval(timer);
  }
}, 500);
</script></body></html>""".replace("__LOCAL_BASE__", local_base)


def run_desktop() -> None:
    global SELECTED_PORT, BASE_URL

    import webview

    if single_instance_check():
        os._exit(0)

    # 单实例检测可能清理了占着 7391 的孤儿服务；此时模块导入阶段选的端口已过期，
    # 这里重新探测，让本实例尽量回到首选端口，避免端口无谓漂移
    SELECTED_PORT = pick_free_port()
    BASE_URL = f"http://{get_local_ip()}:{SELECTED_PORT}"

    # 数据目录：首次使用（exe 旁无指针且无数据库）弹原生对话框让用户选择；
    # 老用户（exe 旁已有数据库）静默沿用，绝不移动已有数据。
    # 结果通过 LFT_DATA_DIR 注入监督/服务子进程，日志也随之重定向。
    data_dir = resolve_data_dir(ask=(_pick_data_dir_dialog if getattr(sys, "frozen", False) else None))
    os.environ["LFT_DATA_DIR"] = data_dir
    _ensure_stdio(data_dir)

    install_stderr_filter()  # 消除 pywebview 已知噪音刷屏（不影响真实错误输出）

    # 快速打开：GUI 进程已瘦身（不加载 FastAPI 全家桶），窗口先显示"启动中"
    # 加载页；加载页内 JS 每半秒探测服务，就绪后自动跳转主界面（带 ?desktop=1）。
    # pywebview 仅作纯展示窗口：不使用 js_api（其内部属性探测/COM 访问
    # 在 windowed+onefile 环境下会死锁消息循环），桌面能力走监督进程控制端点。
    window = webview.create_window(
        title="局域网文件互传",
        html=_loading_html(),
        width=1000,
        height=760,
        min_size=(420, 560),
    )

    # 服务进程读 app.py 时按 LFT_PORT 生成地址/二维码，保证与实际监听端口一致
    os.environ["LFT_PORT"] = str(SELECTED_PORT)

    # 监督进程：控制端点（桌面能力）+ 服务进程看门狗（服务崩溃自动重启）
    supervisor = multiprocessing.Process(
        target=supervisor_process_entry, args=(SELECTED_PORT,), daemon=False
    )
    supervisor.start()

    print("\n" + "=" * 50, flush=True)
    print("  局域网文件互传（桌面版）已启动", flush=True)
    print(f"  本地访问：http://127.0.0.1:{SELECTED_PORT}", flush=True)
    print(f"  手机扫码：{BASE_URL}", flush=True)
    print(f"  数据目录：{_data_dir()}", flush=True)
    print("  关闭窗口即退出服务", flush=True)
    print("=" * 50 + "\n", flush=True)

    # 主线程 GUI：webview.start() 阻塞直到窗口关闭
    # （无需等服务就绪——加载页 JS 会自动跳转；关窗即退出）
    try:
        webview.start(gui="edgechromium")
    finally:
        print("窗口已关闭，服务退出", flush=True)
        supervisor.terminate()
        os._exit(0)


def run_server() -> None:
    # 数据目录解析（exe 首次使用同样弹框选择），必须在 import app 之前注入
    data_dir = resolve_data_dir(ask=(_pick_data_dir_dialog if getattr(sys, "frozen", False) else None))
    os.environ["LFT_DATA_DIR"] = data_dir
    _ensure_stdio(data_dir)
    os.environ["LFT_PORT"] = str(SELECTED_PORT)  # 与 uvicorn 实际监听端口保持一致
    from lan_transfer.app import app  # 服务器模式：主线程加载 FastAPI
    print("\n" + "=" * 50)
    print("  局域网文件互传（服务器模式）已启动")
    print(f"  本地访问：http://127.0.0.1:{SELECTED_PORT}")
    print(f"  手机扫码：{BASE_URL}")
    print(f"  数据目录：{data_dir}")
    print("=" * 50 + "\n")
    # 服务器模式下可选自动打开系统浏览器
    if "--open-browser" in sys.argv:
        threading.Timer(1.5, lambda: webbrowser.open(BASE_URL)).start()
    uvicorn.run(app, host="0.0.0.0", port=SELECTED_PORT, log_level="info")


def main() -> None:
    """命令行入口（pyproject scripts / python main.py 通用）"""
    # PyInstaller onefile + multiprocessing spawn 的必需调用（防子进程递归启动）
    multiprocessing.freeze_support()
    if SERVER_ONLY:
        run_server()
    else:
        try:
            import webview  # noqa: F401
            run_desktop()
        except ImportError:
            # 未安装 pywebview：退化为纯服务器模式
            print("未安装 pywebview，进入服务器模式（uv pip install pywebview 可启用桌面窗口）")
            run_server()


if __name__ == "__main__":
    main()
