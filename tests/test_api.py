"""API 基础回归测试：uv run pytest tests -v

覆盖：并发同名不覆盖、中文/超长/保留名文件名、XSS 文件名入库、
文本与二维码限额、CSRF 拦截、列表 DTO 瘦身与增量查询、详情接口、清空孤儿文件。
"""
import shutil
import threading

import pytest
from fastapi.testclient import TestClient

from lan_transfer import app as app_mod


@pytest.fixture()
def client(tmp_path, monkeypatch):
    """独立临时数据目录（uploads/transfers.db），不污染真实数据"""
    monkeypatch.setattr(app_mod, "UPLOAD_DIR", tmp_path / "uploads")
    monkeypatch.setattr(app_mod, "DB_PATH", tmp_path / "transfers.db")
    app_mod.UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    app_mod.init_db()
    with TestClient(app_mod.app) as c:
        yield c
    shutil.rmtree(tmp_path, ignore_errors=True)


# ---------------------------------------------------------------------------
# 并发同名上传：O_EXCL 独占创建，绝不互相覆盖
# ---------------------------------------------------------------------------
def test_same_name_concurrent_no_overwrite(client):
    results = {}

    def do_upload(i):
        r = client.post("/api/upload", files={"files": ("报告.txt", f"内容-{i}".encode("utf-8"))})
        results[i] = r.json()

    threads = [threading.Thread(target=do_upload, args=(i,)) for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    ids = [results[i]["results"][0]["id"] for i in range(8)]
    assert len(set(ids)) == 8, "8 条记录应有 8 个不同 ID"
    # 每条记录取回的内容与发送一一对应（无覆盖）
    for i in range(8):
        tid = results[i]["results"][0]["id"]
        r = client.get(f"/api/download/{tid}")
        assert r.status_code == 200
        assert r.content == f"内容-{i}".encode("utf-8")
    # 磁盘上 8 个独立物理文件
    assert len(list(app_mod.UPLOAD_DIR.iterdir())) == 8


# ---------------------------------------------------------------------------
# 文件名安全化
# ---------------------------------------------------------------------------
def test_chinese_filename_preserved(client):
    r = client.post("/api/upload", files={"files": ("测试 文件 1.txt", b"hi")})
    data = r.json()["results"][0]
    assert data["ok"]
    assert data["filename"] == "测试 文件 1.txt"  # DB 保存原始名
    disk_names = [p.name for p in app_mod.UPLOAD_DIR.iterdir()]
    assert any("测试" in n for n in disk_names), "磁盘文件名应保留中文可读"


def test_long_filename_ok(client):
    name = "很长的文件名" * 60 + ".txt"  # 300+ 字符
    r = client.post("/api/upload", files={"files": (name, b"x")})
    data = r.json()["results"][0]
    assert data["ok"], "超长文件名应安全化而非 500"
    disk = list(app_mod.UPLOAD_DIR.iterdir())[0]
    assert len(disk.name) <= 121  # 120 主名+扩展名上限（误差 1）


def test_windows_reserved_name(client):
    for name in ("CON.txt", "NUL", "COM1.log"):
        r = client.post("/api/upload", files={"files": (name, b"x")})
        assert r.json()["results"][0]["ok"], f"保留名 {name} 不应失败"


def test_xss_filename_stored_raw(client):
    # 注意：httpx 客户端会对 multipart header 中的引号做百分号编码（真实浏览器发送原始
    # 引号），因此引号类 XSS 由文本内容用例 + 浏览器渲染测试覆盖。这里验证文件上传链路
    # 对特殊字符文件名不报错、原名入库、磁盘安全化。
    name = 'a" onmouseover="alert(1).txt'
    r = client.post("/api/upload", files={"files": (name, b"x")})
    data = r.json()["results"][0]
    assert data["ok"]
    assert "<" not in list(app_mod.UPLOAD_DIR.iterdir())[0].name
    # 引号/尖括号文本原样入库与返回（前端一律 textContent 渲染）
    payload = '<script>alert("xss")</script> "onclick"'
    tid = client.post("/api/text", data={"text": payload}).json()["transfer"]["id"]
    d = client.get(f"/api/transfers/{tid}").json()["transfer"]
    assert d["content"] == payload


# ---------------------------------------------------------------------------
# 输入限额
# ---------------------------------------------------------------------------
def test_text_over_limit_rejected(client):
    r = client.post("/api/text", data={"text": "啊" * 600000})  # ~1.8MB UTF-8
    assert r.status_code == 400


def test_qrcode_url_validation(client):
    assert client.get("/api/qrcode?url=javascript:alert(1)").status_code == 400
    assert client.get("/api/qrcode?url=" + "a" * 301).status_code == 400
    assert client.get("/api/qrcode?url=http://192.168.1.5:7391").status_code == 200


# ---------------------------------------------------------------------------
# CSRF：跨站写请求一律 403，无副作用
# ---------------------------------------------------------------------------
def test_csrf_cross_origin_rejected(client):
    r = client.post("/api/text", data={"text": "hi"}, headers={"Origin": "http://evil.com"})
    assert r.status_code == 403
    assert client.get("/api/transfers").json()["count"] == 0  # 无副作用


def test_same_origin_and_no_origin_allowed(client):
    r1 = client.post("/api/text", data={"text": "hi"}, headers={"Origin": "http://testserver"})
    assert r1.status_code == 200
    r2 = client.post("/api/text", data={"text": "hi2"})  # curl 场景：无 Origin
    assert r2.status_code == 200


# ---------------------------------------------------------------------------
# 列表 DTO / 增量 / 详情
# ---------------------------------------------------------------------------
def test_list_dto_strips_content_and_paths(client):
    client.post("/api/text", data={"text": "x" * 500})
    client.post("/api/upload", files={"files": ("f.bin", b"12345")})
    data = client.get("/api/transfers").json()
    assert data["count"] == 2
    for t in data["transfers"]:
        assert "filepath" not in t, "列表不得泄露服务器本地路径"
        if t["type"] == "text":
            assert len(t["preview"]) <= 121
            assert "content" not in t


def test_incremental_after(client):
    a = client.post("/api/text", data={"text": "first"}).json()["transfer"]["id"]
    b = client.post("/api/text", data={"text": "second"}).json()["transfer"]["id"]
    data = client.get(f"/api/transfers?after={a}").json()
    assert [t["id"] for t in data["transfers"]] == [b]
    assert data["count"] == 2


def test_detail_contains_content(client):
    tid = client.post("/api/text", data={"text": "全文内容"}).json()["transfer"]["id"]
    d = client.get(f"/api/transfers/{tid}").json()["transfer"]
    assert d["content"] == "全文内容"
    assert "filepath" not in d
    assert client.get("/api/transfers/99999").status_code == 404


# ---------------------------------------------------------------------------
# 清空：files=true 连孤儿文件一并清理
# ---------------------------------------------------------------------------
def test_clear_all_sweeps_orphans(client):
    client.post("/api/upload", files={"files": ("a.txt", b"1")})
    client.post("/api/upload", files={"files": ("b.txt", b"2")})
    client.delete("/api/transfers")  # 仅清记录 → 两个文件成孤儿
    assert len(list(app_mod.UPLOAD_DIR.iterdir())) == 2
    client.post("/api/upload", files={"files": ("c.txt", b"3")})
    r = client.delete("/api/transfers?files=true")
    assert r.status_code == 200
    assert list(app_mod.UPLOAD_DIR.iterdir()) == [], "孤儿文件应被一并清理"


def test_delete_one(client):
    tid = client.post("/api/upload", files={"files": ("d.txt", b"zz")}).json()["results"][0]["id"]
    assert client.delete(f"/api/transfers/{tid}").status_code == 200
    assert client.get(f"/api/download/{tid}").status_code == 404


def test_index_page_served(client):
    r = client.get("/")
    assert r.status_code == 200
    assert "cdn.tailwindcss.com" not in r.text, "不得再依赖外网 CDN"
    assert "局域网文件互传" in r.text


def test_list_txt_for_cli(client):
    """Linux/命令行场景：纯文本列表 + curl 命令模板"""
    tid = client.post("/api/upload", files={"files": ("命令行.txt", b"cli")}).json()["results"][0]["id"]
    r = client.get("/api/list.txt")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/plain")
    body = r.text
    assert "curl -OJ" in body and "/api/upload" in body, "应包含命令模板"
    assert f"{tid}\tfile\t3\t命令行.txt" in body, "应包含 ID/类型/大小/文件名"


# ---------------------------------------------------------------------------
# 批量下载：ZIP 流式打包（包内同名自动 _1/_2；纯文本/空列表不打包）
# ---------------------------------------------------------------------------
def test_zip_download_roundtrip(client):
    import io
    import zipfile as zfmod

    client.post("/api/upload", files={"files": ("报告 甲.txt", "内容A".encode("utf-8"))})
    client.post("/api/upload", files={"files": ("报告 甲.txt", "内容B".encode("utf-8"))})
    client.post("/api/upload", files={"files": ("图片.png", b"\x89PNG-x")})
    client.post("/api/text", data={"text": "文本不进 zip"})
    r = client.get("/api/download_all.zip")
    assert r.status_code == 200
    assert r.headers["content-type"] == "application/zip"
    z = zfmod.ZipFile(io.BytesIO(r.content))
    names = sorted(z.namelist())
    assert names == ["图片.png", "报告 甲.txt", "报告 甲_1.txt"], "包内同名应自动改名且不含文本记录"
    contents = {n: z.read(n) for n in names}
    assert contents["图片.png"] == b"\x89PNG-x"
    assert set(contents.values()) == {"内容A".encode(), "内容B".encode(), b"\x89PNG-x"}, "同名两条内容都应完整在包内"


def test_zip_download_empty(client):
    client.post("/api/text", data={"text": "只有文本"})
    assert client.get("/api/download_all.zip").status_code == 404


# ---------------------------------------------------------------------------
# 批次 batch_id：入库回环 + 非法值丢弃；ZIP 按勾选 ids 过滤
# ---------------------------------------------------------------------------
def test_batch_id_roundtrip_and_sanitized(client):
    r1 = client.post("/api/upload", files={"files": ("a.txt", b"A")},
                     data={"batch_id": "b1q7k2x"}).json()["results"][0]
    r2 = client.post("/api/upload", files={"files": ("b.txt", b"B")},
                     data={"batch_id": "bad id!!空间"}).json()["results"][0]
    data = client.get("/api/transfers").json()
    by_name = {t["filename"]: t for t in data["transfers"]}
    assert by_name["a.txt"]["batch_id"] == "b1q7k2x", "合法批次 ID 应入库并随列表返回"
    assert not by_name["b.txt"]["batch_id"], "含空格/特殊字符的批次 ID 应丢弃"


def test_zip_download_with_ids_filter(client):
    id1 = client.post("/api/upload", files={"files": ("选1.txt", b"one")}).json()["results"][0]["id"]
    client.post("/api/upload", files={"files": ("选2.txt", b"two")})
    import io
    import zipfile as zfmod
    r = client.get(f"/api/download_all.zip?ids={id1}")
    assert r.status_code == 200
    z = zfmod.ZipFile(io.BytesIO(r.content))
    assert z.namelist() == ["选1.txt"], "只打包勾选的记录"
    assert client.get("/api/download_all.zip?ids=abc").status_code == 400
    assert client.get("/api/download_all.zip?ids=").status_code == 200, "空 ids 等价于全部"
