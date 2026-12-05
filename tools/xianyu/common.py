"""Read source documents and keep a portable, deduplicated local asset store."""
import hashlib
import os
import re
import subprocess
import tempfile
import zipfile
from functools import lru_cache
from pathlib import Path
from xml.etree import ElementTree as ET

DATA = Path(__file__).resolve().parents[2] / "data" / "xianyu"
SOURCE = Path(os.environ.get("TOEFL_MATERIALS_ROOT") or Path.home() / "studying" / "TOEFL")
WORD = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def date_dirs(root=SOURCE):
    result = {}
    for path in sorted(Path(root).glob("*/*/*")):
        match = re.match(r"^(\d{1,2})\.(\d{1,2})(?!\d)", path.name)
        if match and path.is_dir():
            month, day = map(int, match.groups())
            result[f"{month:02}-{day:02}"] = path
    return result


@lru_cache(maxsize=256)
def document_text(path):
    path = Path(path)
    if path.suffix.lower() == ".pdf":
        return subprocess.check_output(["pdftotext", "-layout", "-enc", "UTF-8", str(path), "-"]).decode()
    with zipfile.ZipFile(path) as archive:
        doc = ET.fromstring(archive.read("word/document.xml"))
    lines = []
    for para in doc.iter(WORD + "p"):
        lines.append("".join((node.text or "") if node.tag == WORD+"t" else
                             "\t" if node.tag == WORD+"tab" else "\n"
                             for node in para.iter() if node.tag in {WORD+"t", WORD+"tab", WORD+"br"}))
    return "\n".join(lines)


@lru_cache(maxsize=4096)
def media_file(path):
    path = Path(path)
    content = path.read_bytes()
    name = hashlib.sha256(content).hexdigest() + path.suffix.lower()
    folder = DATA / "media"
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / name
    if not target.is_file():
        with tempfile.NamedTemporaryFile(dir=folder, delete=False) as tmp:
            tmp.write(content)
        os.replace(tmp.name, target)
    return "xianyu/" + name
