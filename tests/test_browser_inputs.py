"""Exercise the actual ES module renderers in Chromium without browser driver dependencies."""
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest


def test_letter_cells_and_reverse_drop(tmp_path):
    browser = (os.environ.get("CHROME_BIN") or shutil.which("chromium") or shutil.which("google-chrome")
               or "/opt/google/chrome/chrome")
    if not Path(browser).is_file():
        pytest.skip("Set CHROME_BIN to run browser interaction regressions")
    renderers = Path(__file__).resolve().parents[1] / "app/static/js/renderers"
    fixture = tmp_path / "controls.html"
    fixture.write_text("""<!doctype html><meta charset="utf-8"><output>pending</output><main></main>
<script type="module">
import {renderFillBlanks} from FILL_MODULE;
import {renderWriting} from WRITING_MODULE;
const host = document.querySelector("main");
const check = (ok, msg) => { if (!ok) throw Error(msg); };
let saved, pointer=0;
const ctx = {answers:{}, step:{group_id:"group"}, getPointer:()=>({index:pointer}),
  savePointer:(_,index)=>{pointer=index;}, save:(_,payload)=>{saved=payload;}};
const press = key => document.activeElement.dispatchEvent(new KeyboardEvent("keydown",{key,bubbles:true,cancelable:true}));
try {
  const segments=[{t:"text",v:"The sch"},{t:"blank",i:0,len:3},{t:"text",v:" opens ag"},{t:"blank",i:1,len:3}];
  ctx.items=[{qid:"fill",render:{segments}}];
  let view=renderFillBlanks(ctx);host.append(view.left);view.focus();
  for(const letter of "oolain")press(letter);
  check(saved.blanks.join(",")==="ool,ain","continuous typing");
  const cells=[...host.querySelectorAll(".blank-cell")];
  cells[1].focus();press("Delete");
  check(saved.blanks[0]==="o l","middle gap was compacted");
  ctx.answers.fill={payload:saved};
  view=renderFillBlanks(ctx);host.replaceChildren(view.left);view.focus();
  check(document.activeElement.value==="" && host.querySelectorAll(".blank-cell")[2].value==="l","resume position");
  press("o");press("Backspace");
  check(saved.blanks[0]==="o l","backspace shifted neighboring letters");
  const tiles=["will","begin","the","court","dried","spare"].map((t,i)=>({i,t}));
  ctx.step.task_type="build_sentence";
  ctx.items=[{qid:"sentence",render:{tiles,slot_count:5,sentence_template:["The match",null,null,"once",null,null,"has",null,"."]}}];
  view=renderWriting(ctx);host.replaceChildren(view.left,view.right);
  for(let i=4;i>=0;i--){
    const dataTransfer=new DataTransfer();
    const source=host.querySelector('.tile-pool [data-tile="'+i+'"]');
    const target=host.querySelector('[data-slot="'+i+'"]');
    source.dispatchEvent(new DragEvent("dragstart",{bubbles:true,dataTransfer}));
    target.dispatchEvent(new DragEvent("drop",{bubbles:true,cancelable:true,dataTransfer}));
    check(saved.order.every((id,pos)=>pos<i?id===null:id===pos),"reverse drop into slot "+i);
    if(i===4){
      ctx.answers.sentence={payload:saved};
      view=renderWriting(ctx);host.replaceChildren(view.left,view.right);
    }
  }
  check(host.querySelector('.tile-pool [data-tile="5"]'),"distractor disappeared");
  document.querySelector("output").textContent="passed";
} catch(error) { document.querySelector("output").textContent=error.message; }
</script>""".replace("FILL_MODULE", json.dumps((renderers / "fill_words.js").as_uri()))
       .replace("WRITING_MODULE", json.dumps((renderers / "writing.js").as_uri())), encoding="utf-8")
    result = subprocess.run([browser, "--headless", "--disable-gpu", "--no-sandbox",
                             "--disable-background-networking", "--allow-file-access-from-files",
                             f"--user-data-dir={tmp_path / 'profile'}", "--dump-dom", fixture.as_uri()],
                            capture_output=True, text=True, timeout=30, check=True)
    assert "<output>passed</output>" in result.stdout, result.stdout[:450]
