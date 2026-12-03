"""python -m omni_markitdown で動かす（omni-markitdown.exe がアプリ制御で止められる環境向け）"""

from omni_markitdown.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
