"use strict";
const $=id=>document.getElementById(id);
let data=null, busy=false;
const tz="UTC", days=["Monday","Tuesday","Wednesday","Thursday","Friday","Saturday","Sunday"];
const fmt=(v,options={})=>v?new Intl.DateTimeFormat("en-CA",{timeZone:tz,...options}).format(new Date(v)):"—";
const full=v=>fmt(v,{weekday:"short",month:"short",day:"numeric",hour:"numeric",minute:"2-digit"});
const datebox=v=>[fmt(v,{month:"short"}).toUpperCase().replace(".",""),fmt(v,{day:"numeric"})];
const make=(tag,cls,content)=>{const e=document.createElement(tag);if(cls)e.className=cls;if(content!==undefined)e.textContent=content;return e;};
const empty=(node,text)=>{node.replaceChildren(make("div","empty",text));};
const pill=(text,cls="")=>make("span","pill "+cls,text);
const button=(text,fn,cls="secondary")=>{const b=make("button",cls,text);b.type="button";b.addEventListener("click",fn);return b;};
const show=(msg,error=false)=>{$("notice").hidden=false;$("notice").className=error?"error":"";$("notice").textContent=msg;};
const labels={overview:"Your fitness, organized.",calendar:"Find your classes.",rules:"Make it a routine.",history:"Activity & history",settings:"Your preferences"};
function goto(tab){document.querySelectorAll(".view").forEach(s=>s.hidden=s.id!==tab);document.querySelectorAll(".nav").forEach(b=>b.classList.toggle("active",b.dataset.tab===tab));$("page-title").textContent=labels[tab];}
document.querySelectorAll("[data-tab]").forEach(b=>b.onclick=()=>goto(b.dataset.tab));
document.querySelectorAll("[data-goto]").forEach(b=>b.onclick=()=>goto(b.dataset.goto));
async function api(url,method="GET",payload){const opts={method,headers:{"X-NextFit-Request":"dashboard"}};if(payload!==undefined){opts.headers["Content-Type"]="application/json";opts.body=JSON.stringify(payload);}const r=await fetch(url,opts);if(!r.ok){let j;try{j=await r.json()}catch{}throw Error(typeof j?.detail==="string"?j.detail:"Request failed ("+r.status+")");}return r.json();}
async function refresh(){data=await api("/api/dashboard");render();}
async function act(fn,success){if(busy)return;busy=true;try{await fn();await refresh();if(success)show(success);}catch(e){show(e.message,true);}finally{busy=false;}}
function status(c){
 const booking = {
  preparing:["Checking checkout","blue"], review:["Review ready","blue"], submitting:["Verifying submission","blue"],
  confirmed:["Confirmed","good"], duplicate:["Already registered","good"], unknown:["Needs history check","warn"],
  dry_run:["Dry run complete","blue"], blocked:["Blocked","warn"], declined:["Declined",""], interrupted:["Interrupted","warn"]
 };
 if(booking[c.status])return pill(...booking[c.status]);
 if(c.status==="demo_success")return pill("Simulated success","good");
 if(c.status==="demo_blocked")return pill("Simulation blocked","warn");
 if(c.status==="demo_full")return pill("Demo full","warn");
 if(c.stale)return pill("Stale calendar","warn");
 if(c.holiday)return pill("Holiday skip","warn");
 if(c.source==="perfectmind"&&c.action==="Closed")return pill("Closed","warn");
 if(c.status==="manual_ready")return pill("Ready to register","good");
 if(Date.parse(c.opens)<=Date.parse(data.now))return pill("Window open","blue");
 return pill("Opens "+full(c.opens_local));
}
function classRow(c,calendar){
 const row=make("div","row"),db=make("div","daybox"),[month,day]=datebox(c.start_local);
 db.append(make("small","",month),make("b","",day));row.append(db);
 const content=make("div","grow");content.append(make("strong","",c.name+(c.source==="demo"?" · Demo":"")),make("p","",full(c.start_local)+" – "+fmt(c.end_local,{hour:"numeric",minute:"2-digit"})),make("p","",c.location));
 if(calendar)content.append(make("p","",c.availability+" · "+c.public_fee+(c.course?" · "+c.course:"")));
 else if(c.detail)content.append(make("p","",c.detail));
 row.append(content);
 const actions=make("div","row-actions");actions.append(status(c));
 if(calendar){
   if(c.following)actions.append(pill("Following","good"));
   if(!c.stale){
     const follow=(scope)=>act(()=>api("/api/follow/"+encodeURIComponent(c.id),"POST",{location_scope:scope}),"Added recurring class.");
     if(!c.following_scopes.includes("room") && (!c.facility || c.location!==c.facility))
       actions.append(button(c.facility?"Follow this room weekly":"Follow weekly",()=>follow("room")));
     if(c.facility && !c.following_scopes.includes("facility"))
       actions.append(button("Follow any room at this facility",()=>follow("facility")));
   }
 }
 if(c.source==="perfectmind"&&!c.stale&&c.url){const a=make("a","secondary","View in portal ↗");a.href=c.url;a.target="_blank";a.rel="noopener";actions.append(a);}
 row.append(actions);return row;
}
// Rebuild options only when the available locations change. Retain a valid
// selection through the dashboard's automatic refreshes.
function updateLocations(select, classes) {
 const options=locationOptions(classes);
 const selected=select.value;
 const next=[{value:"",label:"All locations"},...options];
 const existing=Array.from(select.options,o=>({value:o.value,label:o.textContent}));
 if(JSON.stringify(existing)!==JSON.stringify(next)){
   select.replaceChildren(...next.map(o=>{const el=make("option","",o.label);el.value=o.value;return el;}));
   select.value=options.some(o=>o.value===selected)?selected:"";
 }
}
function renderCalendar(){
 if(!data)return;
 const source=$("source").value;
 updateLocations($("location"),data.classes.filter(c=>!source||c.source===source));
 const results=filterCalendarClasses(data.classes,{
   query:$("search").value,source,day:$("day").value,location:$("location").value
 },v=>fmt(v,{weekday:"long"}));
 const target=$("calendar-list");target.replaceChildren();
 if(!results.length)empty(target,data.classes.some(c=>!source||c.source===source)?"No matches. Try another location, day or search.":source==="demo"?"Load demo classes in Settings first.":"No classes available. Refresh the public calendar.");
 else results.forEach(c=>target.append(classRow(c,true)));
}
function renderUpcoming(){
 if(!data)return;
 const matching=data.classes.filter(c=>c.following&&!c.stale);
 const select=$("upcoming-location");
 updateLocations(select,matching);
 const visible=matching.filter(c=>matchesLocation(c,select.value));
 const upcoming=$("upcoming");upcoming.replaceChildren();
 if(!matching.length)empty(upcoming,"No upcoming classes selected. Find a class and choose Follow weekly.");
 else if(!visible.length)empty(upcoming,"No upcoming classes at this location.");
 else visible.slice(0,20).forEach(c=>upcoming.append(classRow(c,false)));
}
function renderTrial(trial){
 const select=$("trial-rule"), ruleForm=$("trial-rule-form"), notificationForm=$("trial-notifications");
 const options=[{value:"",label:"Choose one real recurring rule"},...data.rules.filter(r=>r.source==="perfectmind").map(r=>({
   value:String(r.id),label:`${r.name} · ${days[r.weekday]} ${r.local_time} · ${r.location} · rule ${r.id}${r.enabled?"":" (paused)"}`
 }))];
 const existing=Array.from(select.options,o=>({value:o.value,label:o.textContent}));
 const selected=ruleForm.dataset.dirty ? select.value : String(trial.rule_id??"");
 if(JSON.stringify(existing)!==JSON.stringify(options)){
   select.replaceChildren(...options.map(o=>{const el=make("option","",o.label);el.value=o.value;return el;}));
 }
 select.value=selected;
 select.disabled=$("trial-save-rule").disabled=trial.phase!=="draft"||trial.mode!=="disabled";
 const states={confirmed:"Confirmed",duplicate:"Already registered",unknown:"Needs reconciliation",session:"Sign-in required",blocked:"Blocked",missed:"Opening missed",interrupted:"Interrupted",failure:"Failed"};
 $("trial-status").textContent=trial.manual_verification?"Verification required":trial.phase==="finished"?(states[trial.outcome]||"Finished"):trial.phase==="running"?"Checking booking":{disabled:"Disabled",enabled:"Scheduled",paused:"Paused"}[trial.mode];
 $("trial-status").className="pill "+(trial.outcome==="confirmed"?"good":trial.mode==="enabled"?"blue":"warn");
 $("trial-banner").textContent=trial.mode==="enabled"?"One approved occurrence is scheduled for the controlled trial.":"Live trial booking is disabled or paused.";
 $("trial-message").textContent=trial.detail||(trial.phase==="draft"&&!trial.approval_ready?"Select a draft rule. Enable requires separate local approval.":trial.phase==="draft"&&!trial.can_enable?"The selected rule and main scheduler must be active, with a fresh future opening.":"");
 $("trial-opening-label").textContent=trial.phase==="finished"?"Trial opening":"Next booking opening";
 $("trial-opening").textContent=full(trial.opening_local);
 $("trial-start").textContent=full(trial.class_start_local);
 $("trial-health").textContent=trial.healthy?"Checking on schedule":"No recent check";
 $("trial-check").textContent=full(trial.last_check_local);
 $("trial-enable").disabled=!trial.can_enable;
 $("trial-pause").disabled=trial.mode!=="enabled";
 $("trial-disable").disabled=trial.mode==="disabled";
 $("trial-continue").hidden=!trial.manual_verification||trial.mode!=="enabled";
 if(!notificationForm.dataset.dirty){
   for(const input of notificationForm.querySelectorAll("input[name=event]"))input.checked=trial.desktop_events.includes(input.value);
 }
}
function render(){
 const bookingByClass=new Map();
 data.booking_history.forEach(c=>{
   if(["confirmed","duplicate","unknown","submitting"].includes(c.status)&&!bookingByClass.has(c.class_id))bookingByClass.set(c.class_id,c);
 });
 data.classes.forEach(c=>{
   const booking=bookingByClass.get(c.id);
   if(booking)Object.assign(c,{status:booking.status,detail:booking.detail});
 });
 const s=data.settings,matching=data.classes.filter(c=>c.following&&!c.stale);
 $("portal-link").href=data.calendar_url;
 $("stat-rules").textContent=data.rules.filter(r=>r.enabled).length;
 $("stat-upcoming").textContent=matching.length;
 $("stat-ready").textContent=matching.filter(c=>c.status==="manual_ready"&&!c.holiday&&c.action!=="Closed").length;
 $("scheduler-pill").textContent=s.paused?"Scheduler paused":"Scheduler running";
 $("scheduler-pill").className="pill "+(s.paused?"warn":"good");
 $("pause-btn").textContent=s.paused?"Resume scheduler":"Pause scheduler";
 $("last-sync").textContent=full(s.last_sync_local);$("last-tick").textContent=full(s.last_tick_local);
 $("sync-status").textContent=s.sync_status+(data.syncing?" · Refreshing…":"");
 $("refresh-btn").disabled=data.syncing;
 // Avoid overwriting a holiday form while the user edits it.
 if(!$("holiday-form").contains(document.activeElement)&&!$("holiday-form").dataset.dirty){$("holiday-from").value=s.holiday_from||"";$("holiday-to").value=s.holiday_to||"";}
 renderUpcoming();
 const rules=$("rules-list");rules.replaceChildren();
 if(!data.rules.length)empty(rules,"No recurring rules yet.");
 data.rules.forEach(r=>{
   const row=make("div","row"),content=make("div","grow");
   content.append(make("strong","",r.name+(r.source==="demo"?" · Demo":"")),make("p","",days[r.weekday]+" · "+r.local_time+" · "+r.location));
   if(r.location_scope==="facility")content.append(make("p","","Any room at this facility"));
   row.append(content,pill(r.enabled?"Enabled":"Paused",r.enabled?"good":""),
     button(r.enabled?"Disable":"Enable",()=>act(()=>api("/api/rules/"+r.id,"PATCH",{enabled:!r.enabled}),"Rule updated.")));
   rules.append(row);
 });
 const history=$("history-list");history.replaceChildren();
 const entries=[...data.booking_history,...data.history].sort((a,b)=>Date.parse(b.at)-Date.parse(a.at));
 if(!entries.length)empty(history,"No registration activity yet.");
 entries.forEach(c=>{
   const row=make("div","row"),content=make("div","grow");
   content.append(make("strong","",c.name+(c.source==="demo"?" · Demo":"")),make("p","",full(c.start_local)+" · "+c.location),make("p","",c.detail),make("p","",full(c.at_local)+(c.reference?" · "+c.reference:"")));
   if(c.checkout_amount){
     const label=c.checkout_amount_stage==="final"?"Final checkout total ":"Initial checkout total ";
     content.append(make("p","",label+c.checkout_amount+(c.currency_code_displayed?" · Currency code displayed":" · Currency code not displayed")));
   }
   if(c.membership_type){
     const label=c.membership_check_stage==="final"?"Final membership check ":"Initial membership check ";
     content.append(make("p","",label+c.membership_type+" · Participant, date, activity and facility verified"));
   }
   if(c.attempt_id)content.append(make("p","",({dry_run:"Dry run",trial:"Controlled trial",supervised:"Supervised"}[c.mode]||"Booking")+" · "+c.attempt_id));
   row.append(content,status(c));history.append(row);
 });
 const events=$("event-list");events.replaceChildren();
 if(!data.events.length)empty(events,"No system activity yet.");
 data.events.forEach(e=>{const el=make("div","event",e.detail);el.append(make("small","",full(e.at_local)+" · "+e.kind));events.append(el);});
 renderTrial(data.booking_trial);
 renderCalendar();
}
for(const id of ["search","source","day","location"]){$(id).addEventListener("input",renderCalendar);}
$("upcoming-location").addEventListener("change",renderUpcoming);
$("pause-btn").onclick=()=>act(()=>api("/api/settings","PUT",{paused:!data.settings.paused,holiday_from:data.settings.holiday_from,holiday_to:data.settings.holiday_to}),"Scheduler setting saved.");
$("tick-btn").onclick=()=>act(async()=>{const r=await api("/api/tick","POST");show("Processed "+r.processed+" due classes. No live bookings submitted.");});
$("refresh-btn").onclick=()=>act(async()=>{$("refresh-btn").disabled=true;show("Reading public calendar. This may take a minute.");try{const r=await api("/api/discover","POST");show(r.settings.sync_status,r.settings.sync_status.includes("failed"));}finally{$("refresh-btn").disabled=false;}});
$("demo-btn").onclick=()=>act(async()=>{const r=await api("/api/demo","POST");$("source").value="demo";goto("calendar");show("Loaded "+r.count+" demo occurrences. Choose Follow weekly to test.");});
$("holiday-form").addEventListener("input",()=>$("holiday-form").dataset.dirty="yes");
function saveHoliday(from,to){act(async()=>{await api("/api/settings","PUT",{paused:!!data.settings.paused,holiday_from:from||null,holiday_to:to||null});delete $("holiday-form").dataset.dirty;$("holiday-from").value=from||"";$("holiday-to").value=to||"";},"Holiday dates saved.");}
$("holiday-form").onsubmit=e=>{e.preventDefault();saveHoliday($("holiday-from").value,$("holiday-to").value);};
$("clear-holiday").onclick=()=>saveHoliday(null,null);
$("trial-rule").onchange=()=>{$("trial-rule-form").dataset.dirty="yes";};
$("trial-rule-form").onsubmit=e=>{e.preventDefault();act(async()=>{
 await api("/api/trial/rule","PUT",{rule_id:$("trial-rule").value?Number($("trial-rule").value):null});
 delete $("trial-rule-form").dataset.dirty;
},"Trial selection saved.");};
for(const [control,mode] of [["trial-enable","enabled"],["trial-pause","paused"],["trial-disable","disabled"]]){
 $(control).onclick=()=>act(()=>api("/api/trial/mode","PUT",{mode}));
}
$("trial-continue").onclick=()=>act(()=>api("/api/trial/continue","POST"),"Continuing verification.");
$("trial-notifications").onchange=()=>{$("trial-notifications").dataset.dirty="yes";};
$("trial-notifications").onsubmit=e=>{e.preventDefault();act(async()=>{
 const form=$("trial-notifications");
 await api("/api/trial/notifications","PUT",{desktop_events:new FormData(form).getAll("event")});
 delete form.dataset.dirty;
},"Notification settings saved.");};
refresh().catch(e=>show(e.message,true));
setInterval(()=>{if(!busy)refresh().catch(e=>show(e.message,true));},15000);
