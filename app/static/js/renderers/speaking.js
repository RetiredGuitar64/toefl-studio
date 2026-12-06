import {el, clear} from "../api.js";
import {Media} from "../media.js";
import {addVolumeControl} from "../listening-volume.js";

// Reuse the test-taker's choice through this speaking section in the current tab.
const deviceChoices = new Map();

export function renderSpeaking(ctx) {
  const {step, group, items, state} = ctx;
  const item = items[0], intro = group?.intro || {};
  const endpoint = "/api/attempts/"+state.attempt.id+"/recordings/"+item.qid;
  const wrap = el("div",{class:"center-card"});
  const repeat = step.task_type === "listen_repeat";
  const title = repeat ? "Listen and Repeat" : "Take an Interview";
  const scene = el("div",{class:"scene-card"},el("h2",{},title));
  if(item.render.prompt && !item.media.audio && !item.media.video) {
    scene.append(el("p",{class:"q-text"},item.render.prompt),el("p",{class:"small muted"},"原题为文字材料，请按题面回答。"));
  }
  if(intro.title)scene.append(el("p",{},intro.title));
  const preview = item.media.image || intro.image;
  if(preview && !/\.(mp4|webm|mov)$/i.test(preview)) scene.append(el("img",{src:"/media/"+encodeURIComponent(preview),alt:"Speaking task setting"}));
  const player = el("div",{class:"media-stage"});scene.append(player);
  const status = el("p",{role:"status"});
  const controls = el("div",{class:"row"});
  const review = el("div");
  wrap.append(scene,el("section",{class:"card recording-panel"},el("h3",{},"Your response"),status,controls,review));
  let stream, recorder, pending, stopped, blob, started, duration, disposed=false;
  let answering=!!state.current.clock?.started;
  const sources = [...new Set([...(step.question_index ? [] : [intro.audio,intro.narration]),item.media.audio,item.media.video].filter(Boolean))];
  const media = new Media({strict:ctx.strict,allowRate:ctx.practice});
  if(sources.length) media.mount(player,sources,{
    control:false,
    // One track with two seconds of silence and a 200 ms tone. Its ended event
    // opens the response window for both microphone and oral-only practice.
    endCue: repeat && !item.media.embedded_response_cue ? new URL("../../audio/repeat-cue.wav", import.meta.url).href : null
  });
  if (sources.length) addVolumeControl(scene);
  const addButton = (label, handler, primary=false) => controls.append(el("button",{class:"btn "+(primary?"btn-primary":""),onclick:handler},label));
  function releaseMic() {stream?.getTracks().forEach(t=>t.stop());stream=null;}
  function showSaved() {
    clear(controls);clear(review);
    status.textContent="本题录音已保存，可以复听。";
    review.append(el("audio",{controls:true,src:endpoint,preload:"metadata","aria-label":"我的录音"}));
    if(ctx.practice)addButton("重新录音",()=>prepare(false));
  }
  async function persist() {
    if(pending)return pending;
    if(!recorder&&!blob)return;
    pending=(async()=>{
      if(recorder?.state==="recording"){
        duration=Math.max(1,Math.round(performance.now()-started));
        recorder.stop();
      }
      if(stopped)await stopped;
      if(!blob?.size)throw Error("录音为空，请重新录制。");
      const res=await fetch(endpoint+"?duration_ms="+duration,{method:"POST",headers:{"Content-Type":blob.type},body:blob});
      const data=await res.json();
      if(!res.ok)throw Error(data.error||"录音保存失败");
      ctx.state.answers[item.qid]={payload:data.payload,status:"subjective"};
      blob=null;recorder=null;stopped=null;
      if(!disposed)showSaved();
    })().catch(err=>{
      status.textContent=err.message;
      clear(controls);
      if(blob?.size)addButton("重试保存",()=>persist().catch(()=>{}),true);
      else {recorder=null;stopped=null;addButton("重新录音",()=>prepare(false),true);}
      throw err;
    }).finally(()=>{pending=null;});
    return pending;
  }
  async function respond() {
    if(disposed)return;
    if(!answering){
      const result=await ctx.mediaEnded(step.sid);
      if(disposed || !result){releaseMic();if(!disposed)showStart();return;}
      answering=true;
    }
    clear(controls);
    if(!stream){
      const began = performance.now();
      status.textContent="口头练习中。完成后可进入下一题，或启用麦克风保存回答。";
      addButton("完成口头作答",async()=>{
        const saved=await ctx.save(item.qid,{answered:true,method:"oral",duration_ms:Math.max(1,Math.round(performance.now()-began))},{debounce:0});
        if(saved) {clear(controls);status.textContent="已记录口头练习，可进入下一题。";}
      },true);
      addButton("启用麦克风",()=>prepare(false));return;
    }
    try{
      const type=["audio/webm;codecs=opus","audio/ogg;codecs=opus","audio/mp4"].find(t=>MediaRecorder.isTypeSupported(t));
      recorder=new MediaRecorder(stream,type?{mimeType:type,audioBitsPerSecond:32000}:undefined);
      const chunks=[];
      recorder.ondataavailable=e=>{if(e.data.size)chunks.push(e.data);};
      stopped=new Promise(resolve=>{recorder.onstop=()=>{blob=new Blob(chunks,{type:recorder.mimeType});releaseMic();resolve();};});
      recorder.start(1000);started=performance.now();
      status.textContent="正在录音。结束或进入下一题时会保存到本机。";
      addButton("结束并保存",()=>persist().catch(()=>{}),true);
    }catch(err){releaseMic();recorder=null;status.textContent="无法启动录音："+err.message;showStart();}
  }
  async function prepare(oralOnly) {
    clear(controls); clear(review);
    if(!oralOnly) {
      try {
        if(!navigator.mediaDevices?.getUserMedia || !window.MediaRecorder)throw Error("请在 localhost 或 HTTPS 下打开支持录音的浏览器。");
        status.textContent="请允许浏览器使用麦克风。";
        stream=await navigator.mediaDevices.getUserMedia({audio:true});
        if(disposed){releaseMic();return;}
      }catch(err){status.textContent="麦克风暂不可用。"+err.message;showStart();return;}
    }
    deviceChoices.set(state.attempt.id, oralOnly ? "oral" : "mic");
    if(sources.length && !answering) {
      status.textContent=repeat ? "请听原句，听到提示音后开始复述。" : "请听题。播放结束后开始作答。";
      await media.play();
    }else {
      try {await respond();}
      catch(error){releaseMic();status.textContent="未能开始作答："+error.message;showStart();}
    }
  }
  function showStart(){
    clear(controls);
    addButton(answering || !sources.length ? "开始录音" : "启用麦克风并听题",()=>prepare(false),true);
    addButton("仅口头练习",()=>prepare(true));
  }
  media.onEnded=()=>respond().catch(error=>{
    releaseMic();status.textContent="未能开始作答："+error.message;showStart();
  });
  media.onError=()=>{status.textContent="请点击播放器下方的按钮重新播放题目。";};
  status.textContent="建议作答 "+step.record_seconds+" 秒。录音只保存在本机。";
  if(ctx.answers[item.qid]?.payload?.recording_id)showSaved();
  else if(!ctx.practice && deviceChoices.has(state.attempt.id)){
    queueMicrotask(()=>{if(!disposed)prepare(deviceChoices.get(state.attempt.id)==="oral");});
  }else showStart();
  const unload=e=>{if(recorder?.state==="recording" || blob || pending){e.preventDefault();e.returnValue="";}};
  window.addEventListener("beforeunload",unload);
  return {layout:"center",left:wrap,media,beforeLeave:persist,keymap:{},
    cleanup:()=>{disposed=true;window.removeEventListener("beforeunload",unload);media.destroy();releaseMic();},
    focus:()=>controls.querySelector("button")?.focus()};
}
