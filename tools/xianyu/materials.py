"""Index all original source materials, including whole-test recordings."""
import json
import sys
from pathlib import Path
from tools.xianyu.common import DATA, SOURCE, date_dirs, media_file


def build(root):
    if not root.is_dir():
        raise FileNotFoundError(root)
    collections = {}
    for key, folder in [*sorted(date_dirs(root).items()), ("writing", root / "Writing")]:
        if not folder.is_dir():
            continue
        files = []
        for path in sorted(folder.rglob("*")):
            if path.is_file() and path.suffix.lower() in (".mp3", ".m4a", ".mp4", ".pdf", ".docx"):
                files.append({"name": path.relative_to(folder).as_posix(), "asset": media_file(path),
                              "type": path.suffix.lower()[1:]})
        if files:
            collections[key] = {"title": folder.name, "files": files}
    DATA.mkdir(parents=True, exist_ok=True)
    (DATA / "materials.json").write_text(json.dumps(collections, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    build(Path(sys.argv[1]) if len(sys.argv) > 1 else SOURCE)
