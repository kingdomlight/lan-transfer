"""首次运行数据目录解析单元测试：uv run pytest tests -v

覆盖：指针优先、旧用户（exe 旁已有数据库）静默沿用不弹框、
首次使用弹框选择并写入指针、取消回退 exe 目录、指针指向目录消失后重新选择。
"""
from pathlib import Path

from lan_transfer import main as main_mod


def _mkbase(tmp_path: Path) -> str:
    base = tmp_path / "exe"
    base.mkdir()
    return str(base)


def test_pointer_takes_precedence(tmp_path):
    base = _mkbase(tmp_path)
    data = tmp_path / "data"
    data.mkdir()
    (Path(base) / "data-dir.txt").write_text(str(data), encoding="utf-8")

    called = []

    def fake_ask():
        called.append(1)
        return None

    r = main_mod.resolve_data_dir(base_dir=base, ask=fake_ask)
    assert r == str(data), "有指针时直接沿用，不再弹框"
    assert not called


def test_pointer_to_missing_dir_reasks(tmp_path):
    base = _mkbase(tmp_path)
    (Path(base) / "data-dir.txt").write_text(str(tmp_path / "gone"), encoding="utf-8")
    fallback = tmp_path / "new"
    r = main_mod.resolve_data_dir(base_dir=base, ask=lambda: str(fallback), persist=True)
    assert r == str(fallback), "指针指向的目录不存在时应重新选择"


def test_legacy_db_silent(tmp_path):
    """exe 旁已有 transfers.db 的老用户：静默沿用，绝不弹框、绝不移动数据"""
    base = _mkbase(tmp_path)
    (Path(base) / "transfers.db").write_bytes(b"legacy")

    def boom():
        raise AssertionError("老用户不应弹框")

    r = main_mod.resolve_data_dir(base_dir=base, ask=boom)
    assert r == base


def test_first_run_ask_and_persist(tmp_path):
    base = _mkbase(tmp_path)
    data = tmp_path / "数据目录"
    r = main_mod.resolve_data_dir(base_dir=base, ask=lambda: str(data), persist=True)
    assert r == str(data)
    assert data.is_dir(), "所选目录应自动创建"
    assert (Path(base) / "data-dir.txt").read_text(encoding="utf-8") == str(data), "指针应记录用户选择"


def test_first_run_cancel_falls_back_to_exe_dir(tmp_path):
    base = _mkbase(tmp_path)
    r = main_mod.resolve_data_dir(base_dir=base, ask=lambda: None, persist=True)
    assert r == base, "取消选择应回退 exe 目录"
    assert (Path(base) / "data-dir.txt").exists(), "回退结果也应记录，避免每次重复询问"
