"use strict";
const $ = id => document.getElementById(id);
const desktop = location.protocol === "file:" && location.search === "?desktop=1";
const project = "/.trieste/project/logs/runtime/";
const names = {
  "Dialogues-Quetes": ["Dialogues", 161, 67, "M2 3h20v14H11l-6 5v-5H2Z M6 8h12M6 12h8"],
  Joueur: ["Joueur", 460, 67, "M7 7a5 5 0 1 1 10 0 5 5 0 1 1-10 0 M3 22v-3q9-9 18 0v3Z"],
  Sondeur: ["Sondeur", 759, 67, "M2 12a10 10 0 1 1 20 0 10 10 0 1 1-20 0M12 12 19 5M7 12a5 5 0 0 0 10 0"],
  Equipement: ["Équipement", 161, 221, "M4 5l8-3 8 3v8q0 5-8 9-8-4-8-9ZM12 3v18"],
  Resolveur: ["Résolveur", 460, 221, "M9 3h6v6H9ZM2 16h6v6H2ZM16 16h6v6h-6ZM12 9v4M5 16v-3h14v3"],
  Navigation: ["Navigation", 759, 221, "M3 11 21 3l-8 18-2-8Z"],
  "Regles-Jeu": ["Règles du jeu", 275, 373, "M12 5Q8 2 2 4v15q5-2 10 1 5-3 10-1V4q-6-2-10 1V20"],
  Enigmes: ["Énigmes", 645, 373, "M3 5h6a3 3 0 1 1 6 0h6v6a3 3 0 1 0 0 6v5H3v-6a3 3 0 1 0 0-6Z"]
};
const label = key => names[key]?.[0] || key || "—";
const clock = value => new Date(value).toLocaleTimeString("fr-FR");
const text = (tag, content) => {
  const el = document.createElement(tag);
  el.textContent = content;
  return el;
};
function svg(parent, name, attrs) {
  const el = document.createElementNS("http://www.w3.org/2000/svg", name);
  for (const [k,v] of Object.entries(attrs)) el.setAttribute(k,v);
  parent.append(el);
  return el;
}
function path(a,b) {
  const [,x,y] = names[a], [,u,v] = names[b];
  return "M" + x + " " + y + "L" + u + " " + v;
}
const nodes = {};
for (const [key,[name,x,y,icon]] of Object.entries(names)) {
  if (key !== "Resolveur") svg($("wires"),"path",{d:path(key,"Resolveur"),stroke:"#315473","stroke-width":2});
  const group = svg($("nodes"),"g",{class:"node",transform:"translate("+x+" "+y+")"});
  svg(group,"rect",{class:"aura",x:-118,y:-40,width:236,height:80,rx:19});
  svg(group,"rect",{x:-111,y:-33,width:222,height:66,rx:13});
  svg(group,"path",{d:icon,transform:"translate(-91 -12)"});
  svg(group,"text",{x:-52,y:7}).textContent = name;
  nodes[key] = group;
}
let route = "", current = null, lastUpdate = Date.now(), lastShot = "", lastRun = "";
function network(agent,event) {
  const from = event?.from_nest, to = event?.to_nest;
  for (const [key,node] of Object.entries(nodes))
    node.setAttribute("class","node" + (key===agent ? " on" : key===from ? " from" : ""));
  if (route === from+"-"+to) return;
  route = from+"-"+to;
  $("stream").replaceChildren();
  if (!names[from] || !names[to] || from===to) return;
  const d = path(from,to);
  svg($("stream"),"path",{d,stroke:"#4999f5","stroke-width":3});
  for (let i=0;i<3;i++) {
    const dot = svg($("stream"),"circle",{r:5,fill:"#bce9ff"});
    svg(dot,"animateMotion",{path:d,dur:"2.4s",begin:-i*.8+"s",repeatCount:"indefinite"});
  }
}
function meter(id, memory) {
  const el = $(id);
  const used = memory[id+"_used_mib"], max = memory[id+"_total_mib"];
  const gib = m => (m/1024).toFixed(1).replace(".",",");
  el.replaceChildren(text("b",id.toUpperCase()+"  "));
  if (!max) { el.append("—"); return }
  el.append(gib(used)+" / "+gib(max)+" Go");
  const bar = document.createElement("progress");
  bar.value = used / max;
  bar.classList.toggle("high",bar.value>=.9);
  el.append(bar);
  el.title = "Dernière mesure à " + clock(memory.timestamp);
}
const alerts = {
  error:["SYSTÈME ARRÊTÉ","!"], stopped:["SYSTÈME ARRÊTÉ","■"], stopping:["ARRÊT DEMANDÉ","Ⅱ"],
  done:["CAMPAGNE TERMINÉE","✓"], signal:["SUIVI INTERROMPU","?"]
};
function alarm(state,reason,foot) {
  $("alert").hidden = false;
  $("alert").className = state;
  [$("headline").textContent,$("symbol").textContent] = alerts[state];
  $("reason").textContent = reason;
  $("foot").textContent = foot;
}
function tick() {
  const now = Date.now();
  $("clock").textContent = clock(now);
  if (!["error","stopped","done"].includes(current?.state) && now-lastUpdate > 8000) {
    alarm("signal","Aucun signal du moniteur depuis plus de 8 secondes","État de la campagne inconnu");
    return;
  }
  if (!current) return;
  const s = Math.max(0,Math.floor(now/1000-current.since));
  const parts = [Math.floor(s/60)%60,s%60];
  if (s >= 3600) parts.unshift(Math.floor(s/3600));
  $("timer").textContent = parts.map(n=>String(n).padStart(2,"0")).join(":");
}
window.shot = src => {
  $("image").hidden = !src;
  if (src) $("image").src = src;
  else $("image").removeAttribute("src");
};
window.render = data => {
  current = data;
  lastUpdate = data.at*1000;
  if (lastRun !== data.run) {
    window.shot("");
    lastRun = data.run;
  }
  const evt = data.events.at(-1);
  if (alerts[data.state]) {
    const last = evt ? "   ·   Dernier relais  " + label(evt.from_nest)+" → "+label(evt.to_nest) : "";
    alarm(data.state,data.reason,clock(lastUpdate)+last);
    tick();
    return;
  }
  $("alert").hidden = true;
  $("session").textContent = data.session ? "SESSION   "+data.session.slice(0,15) : "";
  $("mode").textContent = data.thinking ? "Mistral en réflexion" :
    data.state==="starting" ? "Démarrage" : data.agent ? "Nid actif" : "Campagne en cours";
  $("active").textContent = data.agent ? label(data.agent) :
    data.phase==="begin" ? "Préparation" : data.phase==="handover" ? "Personnage créé" :
    data.session ? "Passage de relais" : "Lancement du jeu";
  $("phase").textContent = data.phase==="new-game" ? "Création" : data.phase==="run" ? "Campagne" : "Initialisation";
  $("timerLabel").textContent = data.thinking ? "Requête" : data.agent ? "Nid actif depuis" : "Durée";
  network(data.agent,evt);
  $("mission").textContent = data.reason || data.mission ||
    (data.phase==="new-game" ? "Création du personnage" : "En attente du premier objectif");
  $("module").textContent = data.goals[0]?.module || "";
  $("goals").replaceChildren(...data.goals.map((goal,i)=>{
    const row = document.createElement("li"), group = document.createElement("div");
    group.append(text("b",goal.kind),text("p",goal.success || goal.target));
    row.append(text("i",i+1),group);
    return row;
  }));
  const question = data.agent!=="Joueur" && data.question;
  $("taskTitle").textContent = question ? "Demande du relais" : "Dernière intention du joueur";
  $("question").textContent = question || data.intent || "Aucune décision enregistrée";
  $("hop").textContent = evt ? "Nº "+evt.seq : "";
  $("events").replaceChildren(...data.events.slice(-3).reverse().map(e=>{
    const row = document.createElement("div");
    row.className="event";
    row.append(text("time",clock(e.created_at)),text("b",label(e.from_nest)),
               text("strong","→"),text("b",label(e.to_nest)),text("em",e.status));
    return row;
  }));
  if (!evt) $("events").textContent = "En attente du premier relais";
  meter("ram",data.memory);
  meter("vram",data.memory);
  tick();
};
async function poll() {
  try {
    const response = await fetch(project+"monitor.json",{cache:"no-store"});
    if (response.status===403) {
      alarm("signal","Autorise la lecture du projet dans Trieste","Accès au suivi des nids");
      lastUpdate = Date.now();
    }
    if (!response.ok) return;
    const data = await response.json();
    window.render(data);
    if (data.session && data.state==="active" && Date.now()-lastUpdate<8000 && data.at-lastShot>6) {
      lastShot = data.at;
      window.shot(project+"latest_shot.png?t="+lastShot);
    }
  } catch { /* The independent watchdog handles stale or unreadable data. */ }
  finally { setTimeout(poll,1500) }
}
$("details").hidden = $("more").hidden = desktop;
setInterval(tick,500);
if (!desktop) poll();
