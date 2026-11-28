import io
import os
import re
import socket
import sqlite3
import threading
import time
import urllib.parse
import zipfile
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path

from fastapi import FastAPI, File, Form, UploadFile, Request, HTTPException
from fastapi.responses import HTMLResponse, FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.middleware.cors import CORSMiddleware

# ---------------------------------------------------------------------------
# 常量与路径
# ---------------------------------------------------------------------------
import sys

def _resolve_index_html() -> Path:
    """前端页面位置：打包后在 sys._MEIPASS 临时解包目录；
    开发模式在仓库 frontend/ 目录（兼容旧版平铺位置）"""
    if getattr(sys, "frozen", False):
        return Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent)) / "index.html"
    here = Path(__file__).resolve().parent
    for base in [here.parent, here.parent.parent, here.parent.parent.parent,
                 here.parent.parent.parent.parent]:
        for cand in (base / "frontend" / "index.html", base / "index.html"):
            if cand.exists():
                return cand
    return here / "frontend" / "index.html"

def _resolve_data_dir() -> Path:
    """数据目录（transfers.db / uploads / 日志）：
    - 环境变量 LFT_DATA_DIR 优先（GUI 首次运行让用户选择后，注入整条进程链）
    - exe 模式：exe 所在目录（兼容旧版/指针缺省）
    - 开发模式：项目根（backend/src/lan_transfer 向上四级），与旧版行为一致
    """
    env = os.environ.get("LFT_DATA_DIR")
    if env:
        return Path(env)
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent.parent.parent

INDEX_HTML = _resolve_index_html()
DATA_DIR = _resolve_data_dir()
UPLOAD_DIR = DATA_DIR / "uploads"
DB_PATH = DATA_DIR / "transfers.db"
CHUNK_SIZE = 1024 * 1024  # 1MB 分块，避免大文件占满内存

PORT_CANDIDATES = [7391, 7392, 7393, 7394, 7395]  # 尽量少见的高端口，自动回退

# ---------------------------------------------------------------------------
# 端口选择：尽量少见，避免与别的项目冲突
# ---------------------------------------------------------------------------
def pick_free_port() -> int:
    for port in PORT_CANDIDATES:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                s.bind(("0.0.0.0", port))
                return port
            except OSError:
                continue
    # 兜底：让系统分配一个随机可用端口
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("0.0.0.0", 0))
        return s.getsockname()[1]

# 端口来源：优先环境变量 LFT_PORT（main.py 选定端口后注入，保证与 uvicorn 实际监听端口
# 一致，二维码/地址/日志不再可能各说各话）；未设置时（直接 python app.py）自行探测。
_env_port = os.environ.get("LFT_PORT")
try:
    SELECTED_PORT = int(_env_port) if _env_port else pick_free_port()
except ValueError:
    SELECTED_PORT = pick_free_port()

# ---------------------------------------------------------------------------
# 局域网 IP 探测：枚举所有候选地址，智能选择手机最可能直连的那个
# ---------------------------------------------------------------------------
def _ip_score(ip: str) -> int:
    """按网段打分：Windows ICS 热点(192.168.137.x)最高，CGNAT/回环最低"""
    if ip.startswith("192.168.137."):
        return 100  # Windows 移动热点默认网段——手机直连电脑时最优先
    if ip.startswith("192.168."):
        return 80
    if ip.startswith("10."):
        return 60
    if ip.startswith("172."):
        return 50
    if ip.startswith("100."):  # CGNAT（运营商/校园网出口）
        return 30
    if ip.startswith("127."):
        return 0
    return 10


def get_local_ips() -> list[str]:
    """枚举本机所有 IPv4 候选地址 + 默认路由出口地址"""
    candidates: set[str] = set()
    try:
        hostname = socket.gethostname()
        for info in socket.getaddrinfo(hostname, None, socket.AF_INET):
            candidates.add(info[4][0])
    except OSError:
        pass
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            candidates.add(s.getsockname()[0])
    except OSError:
        pass
    return sorted(candidates, key=_ip_score, reverse=True)


def get_local_ip() -> str:
    ips = get_local_ips()
    return ips[0] if ips else "127.0.0.1"


LOCAL_IP = get_local_ip()
BASE_URL = f"http://{LOCAL_IP}:{SELECTED_PORT}"

# ---------------------------------------------------------------------------
# SQLite 数据层（单文件启动即自动建表）
# ---------------------------------------------------------------------------
db_lock = threading.Lock()


def init_db() -> None:
    """建表；数据库文件损坏时自动备份并重建（自愈）；启用 WAL 提升抗损与并发"""
    with db_lock:
        try:
            conn = sqlite3.connect(DB_PATH, timeout=15)
            try:
                conn.execute("PRAGMA journal_mode=WAL")
                conn.execute("PRAGMA synchronous=NORMAL")
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS transfers (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        type TEXT NOT NULL,
                        filename TEXT NOT NULL,
                        filepath TEXT NOT NULL,
                        filesize INTEGER NOT NULL DEFAULT 0,
                        mimetype TEXT,
                        sender_ip TEXT,
                        created_at TEXT NOT NULL,
                        batch_id TEXT
                    )
                    """
                )
                conn.commit()
                # v1.3.0 起支持按上传批次折叠：旧库自动补列（新库建表已含该列）
                try:
                    conn.execute("ALTER TABLE transfers ADD COLUMN batch_id TEXT")
                    conn.commit()
                except sqlite3.OperationalError:
                    pass  # 列已存在
            finally:
                conn.close()
        except sqlite3.DatabaseError as e:
            # 数据库损坏（如强杀进程留下的坏页）：备份原文件后重建
            print(f"[自愈] 数据库损坏（{e}），备份并重建 transfers.db", flush=True)
            try:
                if DB_PATH.exists():
                    backup = DB_PATH.with_suffix(".db.corrupt")
                    if backup.exists():
                        backup.unlink()
                    os.replace(DB_PATH, backup)
            except OSError:
                try:
                    DB_PATH.unlink()
                except OSError:
                    pass
            conn = sqlite3.connect(DB_PATH, timeout=15)
            try:
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS transfers (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        type TEXT NOT NULL,
                        filename TEXT NOT NULL,
                        filepath TEXT NOT NULL,
                        filesize INTEGER NOT NULL DEFAULT 0,
                        mimetype TEXT,
                        sender_ip TEXT,
                        created_at TEXT NOT NULL,
                        batch_id TEXT
                    )
                    """
                )
                conn.commit()
            finally:
                conn.close()


def insert_transfer(
    ttype: str,
    filename: str,
    filepath: str,
    filesize: int,
    mimetype: str | None,
    sender_ip: str | None,
    batch_id: str | None = None,
) -> int:
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with db_lock:
        conn = sqlite3.connect(DB_PATH, timeout=15)
        try:
            cur = conn.execute(
                """
                INSERT INTO transfers (type, filename, filepath, filesize, mimetype, sender_ip, created_at, batch_id)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (ttype, filename, filepath, filesize, mimetype, sender_ip, now, batch_id),
            )
            conn.commit()
            return cur.lastrowid
        finally:
            conn.close()


def list_transfers(after: int | None = None) -> list[dict]:
    """查询记录（倒序）。after 不为 None 时仅返回 id > after 的新记录（增量轮询）"""
    query = "SELECT * FROM transfers"
    params: tuple = ()
    if after is not None and after >= 0:
        query += " WHERE id > ?"
        params = (after,)
    query += " ORDER BY id DESC"
    with db_lock:
        conn = sqlite3.connect(DB_PATH, timeout=15)
        conn.row_factory = sqlite3.Row
        try:
            rows = conn.execute(query, params).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()


def count_transfers() -> int:
    with db_lock:
        conn = sqlite3.connect(DB_PATH, timeout=15)
        try:
            return int(conn.execute("SELECT COUNT(*) FROM transfers").fetchone()[0])
        finally:
            conn.close()


def get_transfer(transfer_id: int) -> dict | None:
    with db_lock:
        conn = sqlite3.connect(DB_PATH, timeout=15)
        conn.row_factory = sqlite3.Row
        try:
            row = conn.execute(
                "SELECT * FROM transfers WHERE id = ?", (transfer_id,)
            ).fetchone()
            return dict(row) if row else None
        finally:
            conn.close()


def delete_transfer(transfer_id: int) -> bool:
    record = get_transfer(transfer_id)
    if record is None:
        return False
    # 同步删除本地物理文件（仅文件类型，text 记录的 filepath 即内容本身）
    if record["type"] == "file":
        file_path = Path(record["filepath"])
        if file_path.exists():
            # Windows 上杀毒软件常短暂锁住刚上传的文件，重试 3 次（约 0.5s）
            deleted = False
            for attempt in range(3):
                try:
                    file_path.unlink()
                    deleted = True
                    break
                except PermissionError:
                    time.sleep(0.25)
                except OSError:
                    break
            if not deleted:
                # 文件仍被占用：只删记录保留文件，绝不让删除请求卡住服务
                print(f"[删除] 文件被占用，仅删除记录、保留文件：{file_path}", flush=True)
    with db_lock:
        conn = sqlite3.connect(DB_PATH, timeout=15)
        try:
            conn.execute("DELETE FROM transfers WHERE id = ?", (transfer_id,))
            conn.commit()
            return True
        finally:
            conn.close()


def clear_transfers(remove_files: bool = False) -> int:
    """清空所有传输记录。
    - remove_files=False：仅删除数据库记录，uploads/ 中的物理文件保留
    - remove_files=True：删除记录并永久删除 uploads/ 中全部文件
      （含无记录引用的历史遗留/孤儿文件，避免"仅清记录"留下的文件永久无法清理）
    """
    rows = list_transfers()
    if remove_files:
        for r in rows:
            if r["type"] == "file":
                p = Path(r["filepath"])
                if p.exists():
                    try:
                        p.unlink()
                    except OSError:
                        pass
        # 清扫孤儿文件：uploads/ 由应用独占管理，未引用文件一并删除
        if UPLOAD_DIR.exists():
            for p in UPLOAD_DIR.iterdir():
                if p.is_file():
                    try:
                        p.unlink()
                    except OSError:
                        pass
    with db_lock:
        conn = sqlite3.connect(DB_PATH, timeout=15)
        try:
            conn.execute("DELETE FROM transfers")
            conn.commit()
            return len(rows)
        finally:
            conn.close()


# ---------------------------------------------------------------------------
# 文件名安全化 + 磁盘独占创建（并发同名绝不互相覆盖）
# ---------------------------------------------------------------------------
_FILENAME_MAX_LEN = 120  # 磁盘文件名上限（含扩展名），规避 Windows 路径长度限制
_WINDOWS_RESERVED = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}
_ILLEGAL_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')  # Windows 非法字符 + 控制字符


def sanitize_filename(original: str) -> str:
    """磁盘用安全文件名：保留 Unicode 字母/数字/中文（用户在 uploads 里能认出文件），
    仅剔除路径分隔符、控制字符、Windows 非法字符与结尾的点/空格；处理保留名与超长名。"""
    name = (original or "").replace("\\", "/").split("/")[-1].strip()
    name = _ILLEGAL_CHARS.sub("_", name).strip(" .")
    if not name:
        name = "file"
    stem, ext = os.path.splitext(name)
    if stem.upper() in _WINDOWS_RESERVED:
        stem = "_" + stem
    if len(name) > _FILENAME_MAX_LEN:
        ext = ext[:16]
        name = stem[: max(1, _FILENAME_MAX_LEN - len(ext))] + ext
    return name


def create_exclusive_file(target: Path) -> tuple[int, Path]:
    """以 O_CREAT|O_EXCL 独占创建新文件；重名时追加 _1/_2… 重试。
    保证并发上传同名文件时，每个请求写入独立的物理文件，绝不互相覆盖。"""
    stem, ext = os.path.splitext(target.name)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    for i in range(1000):
        candidate = target if i == 0 else target.with_name(f"{stem}_{i}{ext}")
        try:
            return os.open(candidate, flags, 0o644), candidate
        except FileExistsError:
            continue
    # 兜底：极小概率重试耗尽，用 uuid 后缀
    import uuid
    candidate = target.with_name(f"{stem}_{uuid.uuid4().hex[:8]}{ext}")
    return os.open(candidate, flags, 0o644), candidate


# ---------------------------------------------------------------------------
# FastAPI 应用
# ---------------------------------------------------------------------------
@asynccontextmanager
async def lifespan(_app: FastAPI):
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    init_db()
    all_ips = get_local_ips()
    print("\n" + "=" * 50)
    print("  局域网文件互传服务已启动")
    print(f"  本地访问：http://127.0.0.1:{SELECTED_PORT}")
    print(f"  推荐访问：{BASE_URL}（手机与电脑同网段时）")
    for ip in all_ips[1:5]:
        print(f"  备用访问：http://{ip}:{SELECTED_PORT}")
    print("  手机连电脑热点时，请用 192.168.137.x 地址")
    print("  页面二维码/地址可在前端一键切换复制")
    print("=" * 50 + "\n", flush=True)
    yield


app = FastAPI(title="局域网文件互传", version="1.5.0", lifespan=lifespan)

# ---------------------------------------------------------------------------
# CSRF 防护：同源策略并不阻止"发送"跨站请求，恶意网页可对局域网 IP 触发
# 上传/删除/清空（CORS 只拦响应读取，不拦请求本身）。
# 对带 Origin 头的写请求校验 Origin 与 Host 是否同源，不同源直接 403；
# 无 Origin 的请求来自 curl/服务间调用，放行。
# ---------------------------------------------------------------------------
_UNSAFE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}


def _host_port(netloc: str, scheme: str) -> tuple[str, int]:
    parts = urllib.parse.urlsplit(f"//{netloc}")
    host = (parts.hostname or "").lower()
    port = parts.port or (443 if scheme == "https" else 80)
    return host, port


@app.middleware("http")
async def csrf_origin_guard(request: Request, call_next):
    if request.method in _UNSAFE_METHODS:
        origin = request.headers.get("origin")
        if origin:
            try:
                o_host, o_port = _host_port(urllib.parse.urlsplit(origin).netloc, urllib.parse.urlsplit(origin).scheme)
            except ValueError:
                return JSONResponse({"ok": False, "detail": "Origin 非法"}, status_code=403)
            try:
                r_host, r_port = _host_port(request.headers.get("host", ""), request.url.scheme)
            except ValueError:
                r_host, r_port = "", 0
            if o_host != r_host or o_port != r_port:
                print(f"[CSRF] 拒绝跨站写请求：Origin={origin} Host={request.headers.get('host')}", flush=True)
                return JSONResponse({"ok": False, "detail": "跨站请求被拒绝"}, status_code=403)
    return await call_next(request)


app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],      # 局域网多地址（IP/热点网段）访问需要通配；配合上方 CSRF 校验兜底
    allow_credentials=False,  # 通配 + credentials 组合无效，显式关闭
    allow_methods=["GET", "POST", "DELETE", "OPTIONS"],
    allow_headers=["*"],
)


# 全局异常兜底：任何未捕获异常统一返回 JSON（前端可解析），不裸 500
@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    print(f"[接口异常] {request.method} {request.url.path}: {exc}", flush=True)
    return JSONResponse(
        status_code=500,
        content={"ok": False, "detail": f"服务器内部错误：{exc}"},
    )


@app.get("/", response_class=HTMLResponse)
def index() -> HTMLResponse:
    html_path = INDEX_HTML
    return HTMLResponse(content=html_path.read_text(encoding="utf-8"))


# ---------------------------------------------------------------------------
# 二维码端点：GET /api/qrcode -> PNG 图片
# ---------------------------------------------------------------------------
@app.get("/api/qrcode")
def qrcode_endpoint(url: str | None = None) -> Response:
    # 可选参数 url：允许前端按当前访问地址生成对应二维码（防代理/网段差异）
    import qrcode  # 懒加载：缩短服务子进程启动时间
    target = BASE_URL
    if url:
        if not re.match(r"^https?://", url) or len(url) > 300:
            raise HTTPException(status_code=400, detail="url 仅支持 http(s) 且长度不超过 300 字符")
        target = url
    img = qrcode.make(target)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return Response(content=buf.getvalue(), media_type="image/png")


# ---------------------------------------------------------------------------
# 候选地址端点：GET /api/addresses -> 本机全部候选访问地址
# ---------------------------------------------------------------------------
@app.get("/api/addresses")
def addresses_endpoint(request: Request) -> JSONResponse:
    client_ip = request.client.host if request.client else None
    # 候选地址：排除回环/链路本地（169.254.*）；谁在访问就把谁的网段排最前——
    # 手机从哪个地址进来，就优先推荐同网段的本机地址，二维码/推荐地址随之准确
    ips = [ip for ip in get_local_ips()
           if not ip.startswith("127.") and not ip.startswith("169.254.")]
    if client_ip and client_ip not in ("127.0.0.1", "::1"):
        prefix = ".".join(client_ip.split(".")[:3])
        if prefix:
            ips.sort(key=lambda ip: (ip.startswith(prefix + "."), _ip_score(ip)), reverse=True)
    items = [f"http://{ip}:{SELECTED_PORT}" for ip in ips]
    return JSONResponse({
        "ok": True,
        "primary": items[0] if items else BASE_URL,
        "addresses": items,
        "client_ip": client_ip,
    })


# ---------------------------------------------------------------------------
# 文件上传：POST /api/upload（多文件，分块流式写入，XHR 进度条）
# 逐文件独立容错：单个文件失败不影响其余文件，返回逐文件结果
# ---------------------------------------------------------------------------
MAX_FILE_SIZE = 2 * 1024 * 1024 * 1024    # 单文件上限 2GB，防塞满磁盘
MAX_TOTAL_BODY = 4 * 1024 * 1024 * 1024   # 单次请求总上限 4GB


@app.post("/api/upload")
def upload_files(
    request: Request,
    files: list[UploadFile] = File(...),
    batch_id: str | None = Form(default=None),
) -> JSONResponse:
    sender_ip = request.client.host if request.client else None
    results = []

    # 批次 ID：前端每次点"上传"生成一个，用于列表按批次折叠；非法字符直接丢弃
    if batch_id:
        batch_id = batch_id.strip()[:64]
        if not re.fullmatch(r"[0-9A-Za-z_-]{1,64}", batch_id):
            batch_id = None

    # 请求体总大小粗检（Content-Length 可信时提前拒绝，避免无谓解包大请求）
    cl = request.headers.get("content-length", "")
    if cl.isdigit() and int(cl) > MAX_TOTAL_BODY:
        raise HTTPException(status_code=413, detail="上传总量超过 4GB 限制")

    for upload in files:
        original_name = upload.filename or "unknown"
        tid = None
        file_path: Path | None = None
        fd: int | None = None
        try:
            safe_name = sanitize_filename(original_name)
            fd, file_path = create_exclusive_file(UPLOAD_DIR / safe_name)
            size = 0
            with os.fdopen(fd, "wb") as out:
                fd = None  # 已交给 fdopen 管理，避免 finally 重复 close
                while True:
                    chunk = upload.file.read(CHUNK_SIZE)
                    if not chunk:
                        break
                    size += len(chunk)
                    if size > MAX_FILE_SIZE:
                        raise HTTPException(status_code=413, detail=f"「{original_name}」超过单文件 2GB 限制")
                    out.write(chunk)
            mimetype = upload.content_type or "application/octet-stream"
            tid = insert_transfer("file", original_name, str(file_path), size, mimetype, sender_ip, batch_id)
            results.append({
                "ok": True, "id": tid, "type": "file", "filename": original_name,
                "filesize": size, "mimetype": mimetype, "sender_ip": sender_ip,
            })
        except HTTPException as e:
            results.append({"ok": False, "filename": original_name, "error": e.detail})
        except Exception as e:
            results.append({"ok": False, "filename": original_name, "error": f"写入失败：{e}"})
        finally:
            if fd is not None:
                try:
                    os.close(fd)
                except OSError:
                    pass
            if file_path is not None and tid is None:
                # 失败的半截文件不留垃圾
                try:
                    file_path.unlink()
                except OSError:
                    pass
            try:
                upload.file.close()
            except Exception:
                pass

    ok_results = [r for r in results if r["ok"]]
    return JSONResponse({
        "ok": ok_results and len(ok_results) == len(results),
        "results": results,
        "transfers": ok_results,  # 兼容旧字段：仅成功的记录
    })


# ---------------------------------------------------------------------------
# 文本快传：POST /api/text（上限 1MB，防塞库塞内存）
# ---------------------------------------------------------------------------
MAX_TEXT_BYTES = 1024 * 1024


@app.post("/api/text")
def send_text(request: Request, text: str = Form(...)) -> JSONResponse:
    sender_ip = request.client.host if request.client else None
    content = text.strip()
    if not content:
        raise HTTPException(status_code=400, detail="文本不能为空")
    encoded = content.encode("utf-8")
    if len(encoded) > MAX_TEXT_BYTES:
        raise HTTPException(status_code=400, detail="文本过长（上限 1MB）")
    # 文本直接存在 filepath 字段，filesize 为编码后字节数
    tid = insert_transfer("text", content[:50] + ("..." if len(content) > 50 else ""), content, len(encoded), "text/plain", sender_ip)
    return JSONResponse(
        {
            "ok": True,
            "transfer": {
                "id": tid,
                "type": "text",
                "filename": content[:50] + ("..." if len(content) > 50 else ""),
                "filepath": content,
                "filesize": len(encoded),
                "mimetype": "text/plain",
                "sender_ip": sender_ip,
            },
        }
    )


# ---------------------------------------------------------------------------
# 列表：GET /api/transfers（按时间倒序；?after=<id> 增量返回新记录）
# DTO 不含文本全文与本机路径：防泄露 + 避免轮询负载随记录膨胀
# ---------------------------------------------------------------------------
def _dto(row: dict) -> dict:
    out = {
        "id": row["id"],
        "type": row["type"],
        "filename": row["filename"],
        "filesize": row["filesize"],
        "mimetype": row["mimetype"],
        "sender_ip": row["sender_ip"],
        "created_at": row["created_at"],
        "batch_id": row.get("batch_id"),
    }
    if row["type"] == "text":
        content = row["filepath"] or ""
        out["preview"] = content[:120] + ("…" if len(content) > 120 else "")
    return out


@app.get("/api/transfers")
def transfers_list(after: int | None = None) -> JSONResponse:
    rows = list_transfers(after)
    return JSONResponse({
        "ok": True,
        "transfers": [_dto(r) for r in rows],
        "count": count_transfers(),
    })


# ---------------------------------------------------------------------------
# 纯文本列表：GET /api/list.txt（Linux/SSH/命令行场景，curl/wget 直接可用）
# 地址回显用请求的 Host：从哪个地址访问，示例命令就是哪个地址
# ---------------------------------------------------------------------------
@app.get("/api/list.txt")
def list_txt(request: Request) -> Response:
    host = request.headers.get("host") or f"{LOCAL_IP}:{SELECTED_PORT}"
    base = f"http://{host}"
    lines = [
        "# 局域网文件互传 · 传输列表（新→旧）",
        f"# 服务地址: {base}",
        f"# 下载单个: curl -OJ {base}/api/download/<ID>",
        f"# 上传文件: curl -F files=@<本地文件> {base}/api/upload",
        f"# 发送文本: curl -F text=<内容> {base}/api/text",
        "# 字段: ID<TAB>类型<TAB>字节数<TAB>文件名",
        "",
    ]
    rows = list_transfers()
    for r in rows:
        lines.append(f"{r['id']}\t{r['type']}\t{r['filesize'] or 0}\t{r['filename']}")
    return Response(content="\n".join(lines) + "\n", media_type="text/plain; charset=utf-8")


# ---------------------------------------------------------------------------
# 单条详情：GET /api/transfers/{id}（复制/下载文本用，返回完整内容）
# ---------------------------------------------------------------------------
@app.get("/api/transfers/{transfer_id}")
def transfer_detail(transfer_id: int) -> JSONResponse:
    record = get_transfer(transfer_id)
    if record is None:
        raise HTTPException(status_code=404, detail="记录不存在")
    out = dict(record)
    if record["type"] == "text":
        out["content"] = out.pop("filepath")   # 文本内容
    else:
        out.pop("filepath", None)              # 不向局域网泄露服务器本地路径
    return JSONResponse({"ok": True, "transfer": out})


# ---------------------------------------------------------------------------
# 下载：GET /api/download/{transfer_id}（流式，文本直接返回内容）
# ---------------------------------------------------------------------------
@app.get("/api/download/{transfer_id}")
def download_file(transfer_id: int) -> Response:
    record = get_transfer(transfer_id)
    if record is None:
        raise HTTPException(status_code=404, detail="记录不存在")

    if record["type"] == "text":
        # header 中只用 ASCII 文件名，避免 Starlette 对 header 值强制 latin-1 编码报错
        # 中文显示名由前端 <a download> 属性处理
        return Response(
            content=record["filepath"],
            media_type=record["mimetype"] or "text/plain",
            headers={"Content-Disposition": f'attachment; filename="text_{record["id"]}.txt"'},
        )

    file_path = Path(record["filepath"])
    if not file_path.exists():
        raise HTTPException(status_code=404, detail="文件不存在")
    return FileResponse(
        path=str(file_path),
        filename=record["filename"],
        media_type=record["mimetype"] or "application/octet-stream",
    )


# ---------------------------------------------------------------------------
# 批量下载：GET /api/download_all.zip
# 全部文件记录流式打包成单个 ZIP（ZIP_STORED 不二次压缩，视频等已压缩内容更快），
# 边打包边输出、不落临时盘，支持 4GB+ 的 Zip64。
# ---------------------------------------------------------------------------
def _zip_stream(pairs: list[tuple[str, str]]):
    """把 (磁盘路径, 包内文件名) 序列流式打包为 ZIP 字节流"""
    written = 0
    buf = bytearray()

    class _Sink:
        """zipfile 的写入口：把字节攒进缓冲，由生成器按块向外 yield"""

        def write(self, data):
            nonlocal written
            buf.extend(data)
            written += len(data)
            return len(data)

        def tell(self):
            return written

        def flush(self):
            pass

        def close(self):
            pass

    zf = zipfile.ZipFile(_Sink(), "w", compression=zipfile.ZIP_STORED, allowZip64=True)
    try:
        for path, arcname in pairs:
            with open(path, "rb") as fin, zf.open(zipfile.ZipInfo(arcname), "w", force_zip64=True) as target:
                while True:
                    chunk = fin.read(CHUNK_SIZE)
                    if not chunk:
                        break
                    target.write(chunk)
                    if len(buf) >= 256 * 1024:
                        out = bytes(buf)
                        buf.clear()
                        yield out
            if buf:
                out = bytes(buf)
                buf.clear()
                yield out
        zf.close()
        if buf:
            yield bytes(buf)
    finally:
        try:
            zf.close()
        except Exception:
            pass


@app.get("/api/download_all.zip")
def download_all_zip(ids: str | None = None) -> Response:
    # ids 可选（逗号分隔）：勾选下载时只打包所选记录；缺省打包全部文件记录
    id_set: set[int] | None = None
    if ids:
        try:
            id_set = {int(x) for x in ids.split(",") if x.strip()}
        except ValueError:
            raise HTTPException(status_code=400, detail="ids 参数无效")
        if not id_set:
            id_set = None
    rows = [
        r for r in list_transfers()
        if r["type"] == "file" and (id_set is None or r["id"] in id_set)
    ]
    pairs: list[tuple[str, str]] = []
    used: set[str] = set()
    for r in rows:
        p = Path(r["filepath"])
        if not p.exists():
            continue
        name = _ILLEGAL_CHARS.sub("_", r["filename"] or "").strip() or f"file_{r['id']}"
        stem, ext = os.path.splitext(name)
        candidate, n = name, 1
        while candidate.lower() in used:  # 包内同名自动 _1/_2
            candidate = f"{stem}_{n}{ext}"
            n += 1
        used.add(candidate.lower())
        pairs.append((str(p), candidate))
    if not pairs:
        raise HTTPException(status_code=404, detail="没有可下载的文件")
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    return StreamingResponse(
        _zip_stream(pairs),
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="transfers_{stamp}.zip"'},
    )


# ---------------------------------------------------------------------------
# 删除单条：DELETE /api/transfers/{transfer_id}
# ---------------------------------------------------------------------------
@app.delete("/api/transfers/{transfer_id}")
def delete_one(transfer_id: int) -> JSONResponse:
    ok = delete_transfer(transfer_id)
    if not ok:
        raise HTTPException(status_code=404, detail="记录不存在")
    return JSONResponse({"ok": True})


# ---------------------------------------------------------------------------
# 清空：DELETE /api/transfers
#   ?files=true  -> 删除记录并永久删除 uploads/ 中的物理文件（危险操作）
#   默认          -> 仅删除数据库记录，物理文件保留
# ---------------------------------------------------------------------------
@app.delete("/api/transfers")
def clear_all(files: bool = False) -> JSONResponse:
    removed = clear_transfers(remove_files=files)
    return JSONResponse({"ok": True, "removed": removed, "files_deleted": files})


# ---------------------------------------------------------------------------
# 站点图标：GET /favicon.ico 与 /api/favicon.svg（双向传输图标）
# ---------------------------------------------------------------------------
FAVICON_SVG = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">
<defs><linearGradient id="g" x1="0" y1="0" x2="1" y2="1">
<stop offset="0" stop-color="#2563eb"/><stop offset="1" stop-color="#06b6d4"/>
</linearGradient></defs>
<rect width="64" height="64" rx="14" fill="url(#g)"/>
<path d="M11 24h25v-9l17 13-17 13v-9H11z" fill="#ffffff" opacity="0.96"/>
<path d="M53 41H28v-9L11 45l17 13v-9h25z" fill="#ffffff" opacity="0.72"/>
</svg>"""


@app.get("/api/favicon.svg")
def favicon_svg() -> Response:
    return Response(content=FAVICON_SVG, media_type="image/svg+xml")


@app.get("/favicon.ico")
def favicon_ico() -> Response:
    # /favicon.ico 兜底路由，避免 404；浏览器优先使用页面内 <link> 指向的 SVG
    return Response(content=FAVICON_SVG, media_type="image/svg+xml")


# ---------------------------------------------------------------------------
# 主入口
# ---------------------------------------------------------------------------
if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=SELECTED_PORT, log_level="info")
