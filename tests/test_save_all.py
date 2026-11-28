"""桌面端 save_all_files（批量复制到指定目录）单元测试：uv run pytest tests -v

覆盖：批量复制内容一致、目标目录已有同名自动 _1 不覆盖、源文件缺失计数、
纯文本记录不参与、目标目录无效报错。
"""
import sqlite3

import pytest

from lan_transfer import main as main_mod


@pytest.fixture()
def prepared_db(tmp_path, monkeypatch):
    """临时 transfers.db + 源文件，并让 main._base_dir 指向该目录"""
    src1 = tmp_path / "a.bin"
    src1.write_bytes(b"AAAA")
    src2 = tmp_path / "b.bin"
    src2.write_bytes(b"BB")
    gone = tmp_path / "gone.bin"  # 只入库不落盘 → 模拟源文件丢失

    conn = sqlite3.connect(tmp_path / "transfers.db")
    conn.execute(
        """
        CREATE TABLE transfers (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            type TEXT NOT NULL,
            filename TEXT NOT NULL,
            filepath TEXT NOT NULL,
            filesize INTEGER NOT NULL DEFAULT 0,
            mimetype TEXT,
            sender_ip TEXT,
            created_at TEXT NOT NULL
        )
        """
    )
    conn.execute("INSERT INTO transfers (type, filename, filepath, created_at) VALUES ('file','a.bin',?, 'x')", (str(src1),))
    conn.execute("INSERT INTO transfers (type, filename, filepath, created_at) VALUES ('file','b.bin',?, 'x')", (str(src2),))
    conn.execute("INSERT INTO transfers (type, filename, filepath, created_at) VALUES ('file','gone.bin',?, 'x')", (str(gone),))
    conn.execute("INSERT INTO transfers (type, filename, filepath, created_at) VALUES ('text','hello','hello', 'x')")
    conn.commit()
    conn.close()

    monkeypatch.setattr(main_mod, "_data_dir", lambda: str(tmp_path))
    return tmp_path


def test_save_all_copies_and_dedupes(prepared_db):
    dest = prepared_db / "out"
    dest.mkdir()
    (dest / "b.bin").write_bytes(b"existing")  # 预置同名文件 → 必须改名 _1，不得覆盖

    res = main_mod.save_all_files(str(dest))
    assert res["ok"] and res["copied"] == 2 and res["total"] == 3 and res["missing"] == 1
    assert res["bytes"] == len(b"AAAA") + len(b"BB")
    assert (dest / "a.bin").read_bytes() == b"AAAA"
    assert (dest / "b_1.bin").read_bytes() == b"BB", "同名应自动 _1 且不覆盖已有文件"
    assert (dest / "b.bin").read_bytes() == b"existing"
    assert not list(dest.glob("gone*")) and not list(dest.glob("hello*"))


def test_save_all_invalid_dest(prepared_db):
    res = main_mod.save_all_files(str(prepared_db / "no_such_dir"))
    assert not res["ok"] and "目标目录" in res["error"]


def test_save_all_into_new_subdir_creates_nothing_weird(prepared_db):
    dest = prepared_db / "out2"
    dest.mkdir()
    res = main_mod.save_all_files(str(dest))
    assert sorted(p.name for p in dest.iterdir()) == ["a.bin", "b.bin"]
    assert res["missing"] == 1 and res["error_count"] == 1


def test_save_all_with_ids_filter(prepared_db):
    """勾选下载：只复制所选记录"""
    dest = prepared_db / "out3"
    dest.mkdir()
    conn = sqlite3.connect(prepared_db / "transfers.db")
    row_ids = [r[0] for r in conn.execute("SELECT id FROM transfers WHERE type='file' ORDER BY id").fetchall()]
    conn.close()
    res = main_mod.save_all_files(str(dest), [row_ids[0]])  # 只选第一条（a.bin）
    assert res["ok"] and res["copied"] == 1 and res["total"] == 1 and res["missing"] == 0
    assert sorted(p.name for p in dest.iterdir()) == ["a.bin"]
    res_all_invalid = main_mod.save_all_files(str(dest), [99999])
    assert res_all_invalid["copied"] == 0 and res_all_invalid["total"] == 0
