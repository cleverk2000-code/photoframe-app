"use strict";
const $=(id)=>document.getElementById(id);
const modeName={art:"명화 모드",info:"알림장 모드"};
const defaults={morning:"07:00",weekday_start:"09:00",weekday_end:"17:30",weekend_start:"09:00",weekend_end:"18:30",quiet:"22:00"};
let state=null, didFill=false, active="control", oldPreview=null;
function time(x){return x? new Intl.DateTimeFormat("ko-KR",{timeZone:"Asia/Seoul",hour:"2-digit",minute:"2-digit",hourCycle:"h23"}).format(new Date(x)):"—";}
function say(s,error=false){const target=(active==="schedule"&&$("scheduleMessage"))||$("message");target.textContent=s;target.classList.toggle("error",error);}
function nav(page){say("");active=page;document.querySelectorAll("main>section").forEach(x=>x.hidden=x.id!==page);document.querySelectorAll("nav button").forEach(x=>x.classList.toggle("active",x.dataset.page===page));$("pageTitle").textContent=({"control":"화면 제어","schedule":"표시 스케줄","art":"오늘의 명화","kids":"키즈노트","settings":"앱 설정"})[page];}
document.querySelectorAll("nav button").forEach(b=>b.onclick=()=>nav(b.dataset.page));
function fields(id,values){const f=$(id);for(const [key,value] of Object.entries(values)){const el=f.elements.namedItem(key);if(!el)continue;if(el.type==="checkbox")el.checked=Boolean(value);else if(value!==undefined&&value!==null)el.value=value;}}
function seeedOptions(list,selected){
 const s=$("seeedDevice");s.replaceChildren(new Option("기기를 선택하세요",""));
 for(const d of list)s.add(new Option(d.name+" · "+d.id,d.id));
 s.value=selected||"";
}
function init(c){
 const d=state.seeed;
 seeedOptions(d.device_id?[{id:d.device_id,name:d.device_name}]:[],d.device_id);
 fields("seeedForm",{enabled:d.enabled,consent:false,retry_create:false,key:""});
 fields("scheduleForm",c.schedule);fields("displayForm",c);fields("learnForm",c);fields("kidsForm",c);fields("digestForm",c);fields("dotArtForm",c);fields("cloudForm",c);
 const mapped=Object.entries(c.child_map||{}).slice(0,2);
 fields("kidsForm",{child1id:mapped[0]?.[0]||"",child1name:mapped[0]?.[1]||"",child2id:mapped[1]?.[0]||"",child2name:mapped[1]?.[1]||""});didFill=true;
}
function list(id,entries,empty){const el=$(id);el.replaceChildren();for(const s of (entries.length?entries:[empty])){let li=document.createElement("li");li.textContent=s;el.appendChild(li);}}
// Only canonical public images (or the official artwork detail fallback).
function artworkLink(item){
 const image=item.image_url;
 if(typeof image==="string"&&/^https:\/\/www\.artic\.edu\/iiif\/2\/[0-9a-f-]{32,36}\/full\/843,\/0\/default\.jpg$/.test(image))return image;
 if(typeof image==="string"&&/^https:\/\/upload\.wikimedia\.org\/wikipedia\/commons\/[a-f0-9]\/[a-f0-9]{2}\/[A-Za-z0-9_()%.,~!$&'+;=:@-]+\.jpe?g$/i.test(image)&&!/%(?:2f|5c|00|25)/i.test(image))return image;
 const source=item.source_url;
 if(typeof source==="string"&&/^https:\/\/www\.artic\.edu\/artworks\/[0-9]+$/.test(source))return source;
 return null;
}
function listArtworks(items,slots){
 const el=$("artworks");el.replaceChildren();
 if(!items.length){list("artworks",[],"아직 선정된 작품이 없습니다.");return;}
 for(const [i,item] of items.entries()){
  const li=document.createElement("li");
  const href=artworkLink(item);
  const title=document.createElement(href?"a":"strong");
  title.className="artwork-title";title.textContent=item.title||"제목 없음";
  if(href){title.href=href;title.target="_blank";title.rel="noopener noreferrer";title.referrerPolicy="no-referrer";title.title="시카고 미술관 원본 보기";}
  li.append(document.createTextNode(time(slots?.[i])+"　"),title,document.createTextNode(" · "+(item.artist||"")+(item.reason?" — "+item.reason:"")));
  el.appendChild(li);
 }
}
function renderTimeline(rows){
 const root=$("timelineRows");root.replaceChildren();
 for(const row of rows){
  const item=document.createElement("div");item.className="timeline-row"+(row.current?" current-day":"");
  const heading=document.createElement("strong");heading.textContent=row.label+(row.current?" · 오늘":"");
  const bar=document.createElement("div");bar.className="timeline";bar.setAttribute("role","img");
  const detail=document.createElement("p");detail.className="timeline-detail";
  const labels=[];
  for(const segment of row.segments){
   const name=segment.mode==="art"?"명화":"알림장";
   const label=segment.start+"–"+segment.end+" "+name+(segment.quiet?" 유지":"");
   labels.push(label);
   const block=document.createElement("span");block.className="timeline-segment "+segment.mode+(segment.quiet?" hold":"");
   block.style.flexGrow=String(segment.minutes);block.title=label;
   block.textContent=segment.minutes>=120?(segment.quiet?"유지":name):"";
   bar.appendChild(block);
  }
  bar.setAttribute("aria-label",labels.join(", "));
  detail.textContent=labels.join(" · ");
  item.append(heading,bar,detail);root.appendChild(item);
 }
}
function paint(){
 const c=state.settings;
 $("previewMode").textContent=modeName[state.published_mode]||"화면 준비 중";
 $("modeLabel").textContent=modeName[state.mode]||"—";
 $("overrideLabel").textContent=state.manual?"수동 전환":"스케줄";
 $("returnMode").textContent="지금 복귀하면 → "+modeName[state.scheduled_mode]+(state.quiet?" (야간 유지)":"");
 $("panelPublished").textContent=state.published_at?"마지막으로 준비한 화면 · "+time(state.published_at):"아직 준비한 화면이 없습니다.";
 document.querySelectorAll("[data-mode]").forEach(b=>{if(b.dataset.mode!=="auto")b.setAttribute("aria-pressed",String(state.mode===b.dataset.mode));});
 const nextDay=new Intl.DateTimeFormat("ko-KR",{weekday:"long",timeZone:"Asia/Seoul"}).format(new Date(state.next_transition));
 $("nextTime").textContent="다음 예약 전환  "+nextDay+" "+time(state.next_transition);
 $("dayLabel").textContent=new Intl.DateTimeFormat("ko-KR",{weekday:"long",timeZone:"Asia/Seoul"}).format(new Date(state.now))+" · 한국 시간";
 renderTimeline(state.schedule_rows||[]);
 if(state.published_at&&oldPreview!==state.published_at){oldPreview=state.published_at;$("preview").src="api/preview.png?t="+encodeURIComponent(oldPreview);}
 listArtworks(state.artwork,state.slot_times);
 const wordsMode=c.words_provider==="cloudflare"?"Cloudflare":"GPT";
 const artMode=c.art_provider==="cloudflare"?"Cloudflare":"GPT";
 const p=state.curation||{};
 const curateLabels={empty:"대기",queued:"반영 대기",waiting_sync:"준비됨 · 키즈노트 동기화 대기",sync_not_configured:"키즈노트 동기화 설정 필요",applied:"반영 완료",expired:"동기화 미확인 · 이전 추천 유지"};
 $("curationState").textContent="단어 "+wordsMode+" · 명화 "+artMode+" · 매일 추천 "+(curateLabels[p.status]||"대기")+
  (state.curated_once?.status==="applied"&&state.curated_once.date===String(state.now).slice(0,10)?" · 오늘 1회 GPT 추천 반영":"");
 const picked=new Set(state.artwork.map(x=>String(x.id)));
 list("candidates",state.candidates.map(x=>(picked.has(String(x.id))?"선정 · ":"")+x.title+(x.artist?" · "+x.artist:"")),"아직 수집한 후보가 없습니다.");
 list("wordsList",state.words.map(x=>x.word+" — "+x.definition),"아직 추천한 단어가 없습니다.");
 const labels={success:"성공",requested:"동기화 요청됨",running:"진행 중",retry_wait:"재시도 대기",waiting:"예약 대기",window_closed:"오늘 실행 창 종료",waiting_status:"백업 상태 확인 대기",cooldown:"키즈노트 서버 대기",exhausted:"시도 종료",disabled:"꺼짐"};
 $("syncStatus").textContent="마지막 성공: "+(state.sync.last_success_at?new Date(state.sync.last_success_at).toLocaleString("ko",{timeZone:"Asia/Seoul"}):"미확인")+" · "+(labels[state.sync.status]||"대기");
 const kr=state.kids_digest_status||{};
 const enabled=c.kids_summary_provider==="gpt";
 const shown=kr.approved_shown||0, device=kr.device_shown||0;
 $("kidsReviewStatus").textContent=!enabled?"로컬 분류만 사용 중":kr.status==="unavailable"?"보관함을 확인해 주세요":
  "표시 "+shown+"건 · 대기 "+(kr.pending_count||0)+"건"+(device?"  (이전 HA 요약 "+device+"건 포함)":"");
 const relay=state.dot_jobs||{};
 const labelsJob={queued:"요청 대기",signalled:"닷찡 응답 대기",running:"닷찡 처리 중",done:"준비 완료",no_updates:"새로 처리할 내용 없음",failed:"처리 확인 실패"};
 const artRelay=c.art_provider==="gpt";
 $("artLocal").hidden=artRelay;
 for(const [kind,enabled,buttonId,statusId] of [
  ["kids",c.kids_summary_provider==="gpt","digestNow","digestResult"],["art",artRelay,"dotArtNow","dotArtStatus"]]){
  const row=relay.jobs?.[kind];
  $(buttonId).disabled=!relay.linked||!enabled||submitting.has(kind)||["queued","signalled","running"].includes(row?.status);
  $(statusId).textContent=!enabled?"닷찡 모드를 선택해 저장해 주세요.":!relay.linked?"버튼 직접 연동 미완료 · 기존 닷찡 예약은 유지됩니다.":labelsJob[row?.status]||"요청 대기";
 }
 $("digestSchedule").textContent=enabled&&c.digest_enabled?"매일 "+c.digest_time+" 요청 · 동기화가 늦으면 완료 후 요청":"자동 요약 꺼짐";
 $("cloudState").textContent=(c.token_set?"토큰 저장됨":"토큰 미등록")+(state.cloud_test==="success"?" · 연결 테스트 성공":state.cloud_test==="failed"?" · 연결 테스트 실패":"");
 const d=state.seeed;
 const delivered=d.last_sent?new Date(d.last_sent).toLocaleString("ko-KR",{timeZone:"Asia/Seoul"}):"";
 const a=state.art_status||{};
 const n=state.artwork.length;
 const last=state.slot_times.length;
 const http=[a.batch,a.search].find(code=>Number.isInteger(code)&&code>=400);
 $("artWarning").textContent=state.art_busy&&active==="art"?"시카고 미술관 작품을 확인하고 있습니다.":state.status_errors.art_candidates?"미술관 작품 목록을 불러오지 못해 이전 작품 또는 내장 작품을 사용합니다.":state.status_errors.art_select?"선정할 수 없어 이전 목록을 유지합니다.":!n?"":(a.live?"시카고 미술관 · 온라인 후보 "+a.live+"점":"시카고 미술관 · 저장된 공개 작품"+(http?" (온라인 요청 HTTP "+http+")":""))+" · "+n+"/"+last+"시간대 선정";
 if(state.artwork.some(x=>x.reason?.startsWith("GPT 선정"))) $("artWarning").textContent+=" · GPT 선정";
 else if(!state.art_busy&&a.cloud_result==="ok")$("artWarning").textContent+=" · Cloudflare 선정 "+a.cloud_accepted+"점";
 else if(!state.art_busy&&a.cloud_requested)$("artWarning").textContent+=" · AI 선정 불가"+(Number.isInteger(a.cloud_result)?" (HTTP "+a.cloud_result+")":"");
 const status=d.enabled?(d.device_name+" · "+(d.busy?"전송 중":d.error|| (delivered?"서버 접수 "+delivered+" · "+(modeName[d.mode]||""):"전송 대기"))):"꺼짐";
 $("seeedStatus").textContent=status+" · "+(d.key_set?"키 저장됨":"키 미등록")+(d.enabled&&d.delivery_note?" · "+d.delivery_note:"");
 $("seeedSummary").textContent="SenseCraft 자동 전송 · "+status;
 $("seeedRetry").hidden=!d.uncertain;
 updatePanel();
}
function updatePanel(){
 if(!state)return;const raw=$("panelHost").value.trim()||location.hostname;
 const host=raw.replace(/^https?:\/\//,"").split("/")[0].replace(/:\d+$/,"");
 $("panelUrl").textContent=host?"http://"+host+":8100"+state.panel_path:"";
}
async function refresh(fill=false){const r=await fetch("api/state",{cache:"no-store"});if(!r.ok)throw Error("앱 상태를 읽지 못했습니다.");state=await r.json();if(fill||!didFill)init(state.settings);paint();}
async function post(action,data){if(!state)throw Error("앱 상태를 아직 받지 못했습니다.");const r=await fetch("api/"+action,{method:"POST",headers:{"Content-Type":"application/json","X-PhotoFrame-Request":state.session},body:JSON.stringify(data)});const o=await r.json();if(!r.ok)throw Error(o.error||"요청 실패");return o;}
const submitting=new Set();
async function sendDotJob(kind){
 if(submitting.has(kind))return;
 submitting.add(kind);paint();
 try{
  const r=await post("dot-jobs",{action:"enqueue",kind});
  if(r.status==="not_linked"||r.status==="disabled")throw Error("PhotoFrame의 닷찡 연결 상태를 확인해 주세요.");
  say("요청했습니다. 이 화면에서 처리 상태를 확인할 수 있습니다.");
 }catch(e){say(e.message,true);}
 finally{submitting.delete(kind);await refresh();}
}
$("digestNow").onclick=()=>sendDotJob("kids");
$("dotArtNow").onclick=()=>sendDotJob("art");
function act(button,fn){button.disabled=true;fn().catch(e=>say(e.message,true)).finally(()=>button.disabled=false);}
document.querySelectorAll("[data-mode]").forEach(b=>b.onclick=()=>act(b,async()=>{await post("mode",{mode:b.dataset.mode});await refresh();say("설정했습니다. 패널의 다음 갱신 때 반영됩니다.");}));
document.querySelectorAll("[data-action]").forEach(b=>b.onclick=()=>act(b,async()=>{await post(b.dataset.action,{});say("요청했습니다. 결과가 준비되면 표시됩니다.");await refresh();}));
$("scheduleDefaults").onclick=()=>{fields("scheduleForm",defaults);say("추천 시간을 채웠습니다. 저장하면 적용됩니다.");};
$("seeedDiagnose").onclick=()=>act($("seeedDiagnose"),async()=>{
 const d=await post("seeed-diagnose",{});
 const matched=d.playlist_matches||{};
 const s=Object.keys(matched).length?Object.values(matched)[0]?"전용 목록 일치":"다른 목록":"목록 정보 미제공";
 $("seeedDiagnostic").textContent=d.device_match?"등록 기기 일치 · "+s+" · 온라인 상태: "+(d.online_status??d.online??d.is_online??"미제공"):"등록한 기기가 일치하지 않습니다.";
});
$("seeedList").onclick=()=>act($("seeedList"),async()=>{
 const devices=(await post("seeed-devices",{key:$("seeedForm").elements.key.value.trim()})).devices;
 seeedOptions(devices,devices.length===1?devices[0].id:state.seeed.device_id);
 say("기기 "+devices.length+"대를 찾았습니다. 전송할 액자를 확인해 주세요.");
});
$("seeedForget").onclick=()=>act($("seeedForget"),async()=>{
 await post("seeed",{enabled:false,forget:true});await refresh(true);say("자동 전송을 중지하고 앱의 키를 삭제했습니다.");
});
$("panelHost").oninput=updatePanel;
$("copyUrl").onclick=()=>act($("copyUrl"),async()=>{await navigator.clipboard.writeText($("panelUrl").textContent);say("표시용 주소를 복사했습니다.");});
$("reload").onclick=async e=>{
 e.preventDefault();
 try{
  if(active==="art"){
   say("시카고 미술관 작품을 다시 불러옵니다.");
   await post("art",{});
  }
  await refresh();
  if(active==="art")say("");
 }catch(err){say(err.message,true);}
};
document.querySelectorAll("form").forEach(form=>form.onsubmit=(e)=>{e.preventDefault();const b=e.submitter;act(b,async()=>{
 const v=Object.fromEntries(new FormData(form));for(const k of form.querySelectorAll("input[type=checkbox]"))v[k.name]=k.checked;
 if(form.dataset.form==="dot-art"){await post("config",v);await refresh();fields("dotArtForm",state.settings);say("명화 요청 시간을 저장했습니다.");return;}
 if(form.dataset.form==="digest"){
  try{await post("config",v);await refresh();fields("digestForm",state.settings);
   $("digestSchedule").textContent="저장 완료 · "+$("digestSchedule").textContent;
  }catch(err){$("digestSchedule").textContent=err.message;throw err;}
  return;
 }
 if(form.dataset.form==="seeed"){
  if(v.enabled && (!v.consent||!v.device_id))throw Error("기기를 선택하고 전체 PNG 전송에 동의하세요.");
  await post("seeed",v);form.elements.key.value="";
 }
 else if(form.dataset.form==="schedule"){await post("config",{schedule:v});}
 else if(form.dataset.form==="kids"){const map={};for(const i of [1,2]){const id=v["child"+i+"id"]?.trim(), n=v["child"+i+"name"]?.trim();if(Boolean(id)!==Boolean(n))throw Error("아이 ID와 표시 이름을 함께 입력하세요.");if(id)map[id]=n;}v.child_map=map;await post("config",v);}
 else await post("config",v);
 await refresh(true);say("저장했습니다.");})});
refresh().catch(e=>say(e.message,true));setInterval(()=>refresh().catch(e=>say(e.message,true)),7000);
