from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "memory_mcp"


def test_all_package_sources_compile() -> None:
    for path in ROOT.rglob("*.py"):
        compile(path.read_text(encoding="utf-8"), str(path), "exec")
