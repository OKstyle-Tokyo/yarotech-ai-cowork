# -*- coding: utf-8 -*-
"""exports/ と logs/ を NAS（または任意の退避先）へコピーするスクリプト（Step 4-6・手動実行）。

退避先: {NAS_EXPORT_PATH}\\{COMPUTERNAME}\\{exports|logs}

- NAS_EXPORT_PATH は backend/.env から読む。**環境依存のため既定値は持たない**
  （未設定なら何もせず終了し、設定方法を案内する）。
- UNCパス（\\\\host\\share\\...）でもローカル/外付けドライブのパスでも指定できる。
- 外部依存なし（標準ライブラリのみ）。python-dotenv が無い環境でも動くよう .env を簡易パースする。
- tokens/ や .env は**退避しない**（機密のため対象外）。
"""
import os
import platform
import shutil
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent


def read_nas_path() -> str:
    """backend/.env から NAS_EXPORT_PATH を読む（未設定なら空文字）。"""
    # 環境変数が既に設定されていれば優先
    env_val = os.environ.get("NAS_EXPORT_PATH", "").strip()
    if env_val:
        return env_val
    env_file = SCRIPT_DIR / ".env"
    if env_file.exists():
        try:
            for line in env_file.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if line.startswith("#") or "=" not in line:
                    continue
                key, _, value = line.partition("=")
                if key.strip() == "NAS_EXPORT_PATH":
                    v = value.strip().strip('"').strip("'")
                    if v:
                        return v
        except OSError:
            pass
    return ""


def copy_dir(src: Path, dst: Path) -> int:
    """src 配下の全ファイルを dst へコピーし、コピー件数を返す。"""
    if not src.exists():
        print(f"  スキップ（存在しません）: {src}")
        return 0
    count = 0
    for item in src.rglob("*"):
        if item.is_file():
            rel = item.relative_to(src)
            target = dst / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(item, target)
            count += 1
    return count


def main() -> int:
    nas_root = read_nas_path()
    if not nas_root:
        print("=" * 60)
        print("YaroTech AI Cowork - 退避先が未設定です")
        print("=" * 60)
        print("backend/.env に NAS_EXPORT_PATH を設定してください。")
        print(r"  例（NAS）        : NAS_EXPORT_PATH=\\your-nas\share\ai-cowork-archive")
        print(r"  例（ローカル）   : NAS_EXPORT_PATH=D:\backup\ai-cowork-archive")
        print("設定例は backend/.env.example を参照してください。")
        return 1

    computer = os.environ.get("COMPUTERNAME") or platform.node() or "unknown-pc"
    dest_root = Path(nas_root) / computer

    print("=" * 60)
    print("YaroTech AI Cowork - NAS退避")
    print(f"  退避元: {SCRIPT_DIR}")
    print(f"  退避先: {dest_root}")
    print("=" * 60)

    try:
        dest_root.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        print(f"退避先を作成できません: {e}")
        print("退避先にアクセスできるか（NASがマウント済みか）、")
        print("backend/.env の NAS_EXPORT_PATH の値を確認してください。")
        return 1

    total = 0
    for name in ("exports", "logs"):
        src = SCRIPT_DIR / name
        dst = dest_root / name
        n = copy_dir(src, dst)
        print(f"  {name}: {n} ファイルをコピー")
        total += n

    print(f"完了: 合計 {total} ファイルを退避しました。")
    print("※ tokens/ と .env は機密のため退避対象外です。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
