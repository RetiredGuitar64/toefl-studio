import {el} from "../api.js";

// Keep an empty cell at its original position even after a reload.
export function renderFillBlanks(ctx) {
  const item = ctx.items[0];
  const stored = ctx.answers[item.qid]?.payload?.blanks || [];
  const cells = [], words = [];
  const passage = el("div", {class:"fill-passage", lang:"en"});
  const progress = el("span", {class:"badge", id:"fill-progress"});
  const wrap = el("article", {class:"card fill-sheet"},
    el("h2",{}, "Complete the Words"),
    el("p",{class:"fill-instructions"}, "Fill in the missing letters in the paragraph."),
    passage,
    el("div",{class:"fill-footer"},progress,el("span",{}, "Tab 切换空位 · 方向键移动 · 退格删除")));
  let lastInserted = -1, afterLast = false, composition = null, completedComposition = null;
  const letters = text => String(text || "").normalize("NFKC").replace(/[^a-z]/gi,"");
  function move(index, end=false) {
    const cell = cells[Math.min(cells.length-1, Math.max(0, index))];
    if (!cell) return;
    cell.input.focus();
    cell.input.select();
    afterLast = end;
    lastInserted = -1;
  }
  function redraw() {
    let filled = 0;
    for (const word of words) {
      word.complete = word.cells.every(c => Boolean(c.value));
      word.holder.classList.toggle("done", word.complete);
      if (word.complete) filled++;
    }
    progress.textContent = "已填 "+filled+" / "+words.length+" 空";
  }
  function write(cell, value) {
    cell.value = value;
    cell.input.value = value;
    for(const c of cell.word.cells)c.input.classList.remove("correct","wrong");
  }
  function save() {
    redraw();
    ctx.save(item.qid, {blanks: words.map(w=>w.cells.map(c=>c.value || " ").join("").trimEnd())}, {debounce:200});
  }
  function insert(cell, text) {
    const input = letters(text);
    cell.input.value = cell.value;
    if (!input || afterLast) return;
    let index = cell.index;
    for (const ch of input) {
      if (index === cells.length) break;
      write(cells[index++], ch);
    }
    move(index, index===cells.length);
    lastInserted = index-1;
    save();
  }
  function erase(cell, backward) {
    let index = cell.index;
    if(backward && lastInserted >= 0) index = lastInserted;
    else if(backward && !afterLast && !cell.value && index>0) index--;
    write(cells[index], "");
    move(index);save();
  }
  function keydown(event, cell) {
    if(event.ctrlKey || event.metaKey || event.altKey || event.isComposing || composition) return;
    const index = cell.index, word = cell.word;
    switch(event.key) {
      case "Backspace": erase(cell,true);break;
      case "Delete": erase(cell,false);break;
      case "ArrowLeft": move(afterLast?index:index-1);break;
      case "ArrowRight": move(index+1);break;
      case "Home": move(word.first);break;
      case "End": move(word.first+word.cells.length-1);break;
      case "ArrowUp": case "ArrowDown": case "Tab": case "Enter": {
        const prev = event.key==="ArrowUp" || (event.key==="Tab" && event.shiftKey);
        const next = words[word.index+(prev?-1:1)];
        if(next) move(next.first);
        else if(event.key==="Tab")return;
        break;
      }
      default:
        if(/^[A-Za-z]$/.test(event.key))insert(cell,event.key);
        else if(event.key.length!==1)return;
    }
    event.preventDefault();
  }
  function wire(cell) {
    const input = cell.input;
    input.onfocus = () => {lastInserted=-1;afterLast=false;input.select();ctx.savePointer(ctx.step.group_id, cell.index+1);};
    input.onclick = () => {lastInserted=-1;afterLast=false;input.select();};
    input.onkeydown = event => keydown(event,cell);
    input.onpaste = event => {event.preventDefault();insert(cell,event.clipboardData?.getData("text"));};
    input.addEventListener("compositionstart", () => {composition=cell;});
    input.addEventListener("compositionend", event => {
      composition=null;completedComposition=cell;
      insert(cell,event.data);
      setTimeout(()=>{if(completedComposition===cell)completedComposition=null;},0);
    });
    input.onbeforeinput = event => {
      if(event.isComposing || composition || !event.cancelable)return;
      if(completedComposition===cell){event.preventDefault();return;}
      if(event.inputType.startsWith("delete")) {
        event.preventDefault();erase(cell,event.inputType.endsWith("Backward"));
      } else if(event.inputType.startsWith("insert") && event.data!=null) {
        event.preventDefault();insert(cell,event.data);
      }
    };
    input.oninput = event => {
      if(event.isComposing || composition)return;
      if(completedComposition===cell){input.value=cell.value;return;}
      if(event.inputType?.startsWith("delete"))erase(cell,event.inputType.endsWith("Backward"));
      else insert(cell,event.data ?? input.value);
    };
  }
  let prefix = "";
  const segments = item.render.segments;
  segments.forEach((seg, i)=>{
    if(seg.t==="text") {
      prefix=segments[i+1]?.t==="blank" ? seg.v.match(/[a-z]+$/i)?.[0] || "" : "";
      passage.append(document.createTextNode(seg.v.slice(0,seg.v.length-prefix.length)));return;
    }
    const holder = el("span",{class:"blank-letters",dataset:{blank:seg.i}});
    const word = {index:seg.i, first:cells.length, cells:[], holder};
    words.push(word);
    passage.append(el("span",{class:"fill-word"},prefix,holder));
    prefix="";
    for(let k=0;k<seg.len;k++) {
      const value=letters((stored[seg.i] || "")[k]);
      const input=el("input",{type:"text",class:"blank-cell",value,tabindex:k===0?"0":"-1",
        inputmode:"text",lang:"en",autocomplete:"off",autocapitalize:"off",spellcheck:"false",
        "aria-label":`第 ${seg.i+1} 空的第 ${k+1} 个字母，共 ${seg.len} 个字母`});
      const cell = {index:cells.length,word,value,input};
      cells.push(cell);word.cells.push(cell);holder.append(input);wire(cell);
    }
  });
  redraw();
  function feedback(detail) {
    if(!Array.isArray(detail))return;
    for(const d of detail) {
      const word=words[d.i];
      for(const cell of word?.cells || []) {
        cell.input.classList.toggle("correct", word.complete && d.ok);
        cell.input.classList.toggle("wrong", word.complete && !d.ok);
      }
    }
  }
  feedback(ctx.answers[item.qid]?.detail);
  return {layout:"center",left:wrap,keymap:{},
    responseComplete:()=>words.every(w=>w.complete),
    onInstantFeedback:result=>feedback(result.detail),
    focus:()=>{
      const previous=ctx.getPointer(ctx.step.group_id).index;
      move(previous ? previous-1 : Math.max(0,cells.findIndex(c=>!c.value)));
    }};
}
