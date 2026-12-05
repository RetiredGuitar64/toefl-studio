"""Read photographed question sheets without treating the speaker photo as answer text."""
import hashlib
import json
import os
import re
import subprocess
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from xml.etree import ElementTree

from .common import document_text


def command(*args, data=None):
    env = {**os.environ, 'OMP_THREAD_LIMIT': '1', 'MAGICK_THREAD_LIMIT': '1'}
    return subprocess.run(args, input=data, capture_output=True, check=True, env=env).stdout


def scan_images(document, cache):
    """Preserve picture placement order in DOCX, and stream order in image-only PDFs."""
    cache = cache / hashlib.sha256(document.read_bytes()).hexdigest()[:24]
    cache.mkdir(parents=True, exist_ok=True)
    if document.suffix == '.pdf':
        command('pdfimages', '-j', document, cache / 'im')
    else:
        with zipfile.ZipFile(document) as archive:
            relationships = {
                r.get('Id'): r.get('Target') for r in
                ElementTree.fromstring(archive.read('word/_rels/document.xml.rels'))
            }
            index = 0
            for node in ElementTree.fromstring(archive.read('word/document.xml')).iter():
                if node.tag.rsplit('}', 1)[-1] not in {'blip', 'imagedata'}:
                    continue
                ref = next((v for k, v in node.attrib.items() if k.rsplit('}', 1)[-1] in {'embed', 'id'}), '')
                if ref in relationships:
                    name = relationships[ref]
                    (cache / f'im-{index:03}{Path(name).suffix}').write_bytes(archive.read('word/' + name))
                    index += 1
    return sorted(f for f in cache.glob('im-*') if f.suffix.lower() in {'.jpg', '.jpeg', '.png', '.ppm'})


def ocr_page(image):
    output = image.with_suffix('.txt')
    if not output.is_file():
        output.write_text(command('tesseract', image, 'stdout', '-l', 'eng', '--psm', '6').decode())
    return output.read_text()


def pages(document, cache):
    digital = document_text(document)
    if len(digital.strip()) > 40:
        return [digital]
    images = scan_images(document, cache)
    with ThreadPoolExecutor(6) as pool:
        return list(pool.map(ocr_page, images))


def cropped_text(image, x, y, width, height):
    cropped = command('magick', image, '-alpha', 'off', '-crop', f'{width}x{height}+{x}+{y}',
                      '+repage', '-bordercolor', 'white', '-border', '12', 'png:-')
    return ' '.join(command('tesseract', 'stdin', 'stdout', '-l', 'eng', '--psm', '6', data=cropped).decode().split())


def screen_question(image):
    cache = image.with_suffix('.json')
    if cache.is_file():
        return json.loads(cache.read_text())
    text = ocr_page(image).lower()
    if ('clock will' in text or
            (re.search(r'listen to (?:a|an) (?:talk|conversation|announcement)', text[:100])
             and 'question' not in text[:60])):
        return None
    width, height = map(int, command('identify', '-format', '%w %h', image).split())
    # The four hollow option buttons have equal dimensions and align in one column.
    # Use their centers to cut out each option without cropping its wrapped lines.
    for threshold in (70, 85, 58):
        components = command('magick', image, '-alpha', 'off', '-colorspace', 'gray', '-threshold',
                             f'{threshold}%', '-define', 'connected-components:verbose=true',
                             '-connected-components', '8', 'null:').decode()
        boxes = [tuple(map(int, m.groups())) for m in re.finditer(
            r'\d+: (\d+)x(\d+)\+(\d+)\+(\d+) [\d.,]+ [\d.e+]+ gray\(255\)', components)]
        boxes = [(x, y, w, h) for w, h, x, y in boxes if .35*width < x < .77*width
                 and .008*width < w < .037*width and .006*width < h < .05*width
                 and .45 < w/h < 1.9 and y > .05*height]
        columns = []
        for x, _, w, h in boxes:
            aligned = sorted([b for b in boxes if abs(b[0]-x) < 3 and abs(b[2]-w) < 4 and abs(b[3]-h) < 4],
                             key=lambda b: b[1])
            if len(aligned) == 4 and all(a[1]-b[1] > h for a, b in zip(aligned[1:], aligned)):
                columns.append(aligned)
        if columns:
            break
    if not columns:
        return None
    circles = max(columns, key=lambda c: sum(b[2]*b[3] for b in c))
    x, y, _, _ = circles[0]
    top = round(height*.07)
    question = ('Choose the best response.' if 'choose the best response' in text else
                cropped_text(image, x-6, top, width-x+6, y-top-4))
    values = [question]
    for i, (x, y, w, h) in enumerate(circles):
        top = max(0, y-h//2)
        bottom = circles[i+1][1]-h//2 if i < 3 else min(height, y+h*5)
        values.append(cropped_text(image, x+w+3, top, width-x-w-3, bottom-top))
    cache.write_text(json.dumps(values, ensure_ascii=False))
    return values


def screen_questions(document, cache):
    images = scan_images(document, cache)
    with ThreadPoolExecutor(6) as pool:
        questions = [q for q in pool.map(screen_question, images) if q]
    if len(questions) != 47:
        raise ValueError(f'{document}: expected 32 + 15 questions, found {len(questions)}')
    return questions
