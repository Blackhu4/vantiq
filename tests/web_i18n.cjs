// No browser/package dependency: test the actual shipped scripts in isolated VMs.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const input = JSON.parse(fs.readFileSync(0, "utf8"));
const root = path.join(__dirname, "../bot/dashboard/static");
const scripts = file => [...fs.readFileSync(path.join(root, file), "utf8").matchAll(/<script>([\s\S]*?)<\/script>/g)].map(m => m[1]);
function browser({ saved, cookie = "", blocked = false, shared = [] } = {}) {
  const storage = new Map(saved ? [["vantiq_lang", saved]] : []), events = {}, nodes = new Map();
  const cookies = new Map(cookie ? [cookie.split("=")] : []);
  const node = () => ({ innerHTML: "", textContent: "", value: "", dataset: {}, style: {}, focus() {}, setSelectionRange() {}, setAttribute() {}, append() {}, addEventListener() {}, classList: { add() {}, remove() {}, toggle() {}, contains: () => false } });
  const document = {
    documentElement: {dataset: {}, classList: {toggle() {}, remove() {}}}, querySelector: key => { if (!nodes.has(key)) nodes.set(key, node()); return nodes.get(key); },
    querySelectorAll: () => [], addEventListener: (name, fn) => { (events[name] ||= []).push(fn); }
  };
  document.createElement = node; document.body = node();
  document.getElementById = id => document.querySelector("#" + id);
  Object.defineProperty(document, "cookie", { get: () => [...cookies].map(([k,v]) => k+"="+v).join("; "), set: value => {
    document.lastCookie = value; const [k,v] = value.split(";")[0].split("="); cookies.set(k,v);
  }});
  const context = vm.createContext({ document, console, location: {protocol:"https:"}, navigator: {language:"hu-HU"},
    localStorage: { getItem: k => { if (blocked) throw Error("blocked"); return storage.get(k) ?? null; },
      setItem: (k,v) => { if (blocked) throw Error("blocked"); storage.set(k,v); } },
    setTimeout: () => 1, clearTimeout() {}, fetch: () => Promise.reject(Error("offline"))
  });
  context.window = context;
  context.addEventListener = (name, fn) => { (events[name] ||= []).push(fn); };
  const run = code => vm.runInContext(code, context);
  run(fs.readFileSync(path.join(root, "translations.js"), "utf8"));
  for (const code of ["de", "ja", "es", "fr"]) run(fs.readFileSync(path.join(root, `translations.${code}.js`), "utf8"));
  run(fs.readFileSync(path.join(root, "i18n.js"), "utf8"));
  context.VQ = { off: [], docsOff: [], board: () => ({ draw() {} }), boardValue: () => "", boardLabel: {}, boardIcon: {}, header() {}, footer() {}, count() {}, rise() {}, setSignedIn() {}, languageMenu: () => "", appearanceMenu: () => "" };
  run(fs.readFileSync(path.join(root, "icons.js"), "utf8"));
  for (const file of shared) run(fs.readFileSync(path.join(root, file), "utf8"));
  return {context, run, nodes, document, storage, events};
}
const b = browser();
assert.equal(b.context.UI.language, "en", "browser locale must not override English default");
assert.equal(b.context.UI.text("Áttekintés"), "Overview");
assert.equal(b.run('UI.html`<button>Mentés</button><b>${"Mentés"}</b>`'), '<button>Save</button><b>Mentés</b>');
assert.equal(b.context.UI.message("15 jutalom rang"), "15 reward roles");
assert.equal(b.context.UI.message("1 és 5 között kell lennie"), "must be between 1 and 5");
assert.equal(b.context.UI.message("✅ Panel mentve.\nkötelező mező"), "✅ Panel saved.\nrequired field");
assert.equal(b.context.UI.text("{n}. gomb: válassz rangot.", {n:2}), "Button 2: choose a role.");
b.context.UI.setLanguage("hu");
assert.equal(b.document.documentElement.lang, "hu");
assert.equal(b.context.UI.text("Mentés"), "Mentés");
assert.equal(b.storage.get("vantiq_lang"), "hu");
assert.match(b.document.lastCookie, /Path=\/; Max-Age=31536000; SameSite=Lax; Secure/);
assert.equal(browser({saved:b.storage.get("vantiq_lang")}).context.UI.language,"hu");
assert.equal(browser({cookie:"vantiq_lang=hu",blocked:true}).context.UI.language,"hu");
assert.equal(browser({saved:"invalid"}).context.UI.language,"en");
b.context.UI.setLanguage("en");
for (const fn of b.events.storage) fn({key:"vantiq_lang",newValue:"hu"});
assert.equal(b.context.UI.language,"hu");
b.context.UI.setLanguage("en");
for (const section of Object.values(input.schema)) {
  for (const label of [section.title, ...Object.values(section.groups || {}).map(g => g[0]), ...Object.values(section.fields).flatMap(s => [s.label, s.hint].filter(Boolean))]) {
    if (/[áéíóöőúüű]/i.test(label)) assert.notEqual(b.context.UI.text(label), label, "Missing schema translation: "+label);
  }
}
for(const file of ["login.html","verify.html","faq.html","leaderboard.html","home.html","index.html","status.html","advent.html","roadmap.html","docs.html","builder.html","terms.html","privacy.html","refund.html","commands.html","changelog.html"]) for(const script of scripts(file)) new vm.Script(script,{filename:file});
// Home bootstrap must actually execute, not merely parse successfully.
const home = browser({shared: ["site.js"]});
for(const script of scripts("home.html")) home.run(script);
assert.equal(home.document.documentElement.lang,"en");
home.context.UI.setLanguage("hu");
assert.equal(home.document.documentElement.lang,"hu");
const dash = browser({shared: ["builder.js"]});
dash.context.fixture = input;
for(const script of scripts("index.html")) dash.run(script.replace(/\nboot\(\);/,"\n// boot is exercised separately by browser smoke tests"));
dash.run(fs.readFileSync(path.join(root, "manage.js"), "utf8"));
dash.run(fs.readFileSync(path.join(root, "community.js"), "utf8"));
for (const file of ["savebar.js", "admin.js", "look.js", "autoboard.js", "events.js", "own.js", "shop.js", "shell.js", "alerts.js", "roles.js"]) dash.run(fs.readFileSync(path.join(root, file), "utf8"));
dash.run(`
state.info={platform:"Dawgcord",oauth:true};
state.schema=fixture.schema;
state.me={user:{name:"Mentés"},guilds:[{id:"1",name:"Mentés",bot:true,members:12}],bot:{name:"Mentés",platform:"Dawgcord",guilds:2,users:12,commands:98},owner:true,perks:fixture.perks};
state.g={guild:{name:"Mentés",members:12,channels:4,roles:3,boosts:0,can_edit:true,description:"",afk_timeout:300,verification_level:0},premium:{active:false},
stats:{total_messages:100,today_messages:12,total_voice_seconds:3600,total_tracks_played:3,total_music_seconds:600},
leaderboard:[],cases:[],channels:[{id:"2",name:"Mentés",kind:"channel"}],roles:[{id:"3",name:"Mentés"}],rewards:[],limits:{words:20,rewards:5},values:{}};
for(const [key,sec] of Object.entries(state.schema)) {
  state.g.values[key]=Object.fromEntries(Object.entries(sec.fields).map(([k,s])=>[k,["roles","channels","words","multi","domains"].includes(s.type)?[]:s.type==="bool"?false:s.type==="int"?s.min:s.type==="choice"?s.options[0]:""]));
}
bk={items:[],limit:5,can_restore:false}; adminRows=[];
rp={panels:[],roles:[{id:"3",name:"Mentés",assignable:true,dangerous:[]}],channels:[{id:"2",name:"Mentés",missing:[]}],bot:{manage_roles:false},
limits:{panels:5,buttons:25,title:256,description:4096,footer:2048,label:80,per_row:5}};
`);
const view = name => dash.run(`${name}()`);
dash.run("renderPicker()");
assert.match(dash.nodes.get("#root").innerHTML, /Choose a server/);
assert.match(dash.nodes.get("#root").innerHTML, />Mentés /); // user name is preserved
assert.match(view("sidebar"), /Switch server/);
assert.match(view("overview"), /Total messages/);
assert.match(view("serverPage"), /Server and bot/);
assert.match(view("rewards"), /Level rewards/);
assert.match(view("backupsPage"), /Available backups/);
assert.match(view("premiumPage"), /What does Premium include/);
assert.match(dash.run("adminTab='premium';adminPage()"), /Active subscriptions/);
assert.match(view("adminSide"), /Maintenance[\s\S]*Blocklist|Blocklist[\s\S]*Maintenance/);
assert.match(dash.run('section("welcome")'), /Welcome enabled/);
assert.match(view("rpList"), /New role panel/);
dash.run('rpEdit=rpNewDraft(); rpEdit.title="Mentés"; rpEdit.description="Üdvözlő üzenet";');
assert.match(view("rpEditor"), /Panel settings/);
assert.match(view("rpEditor"), /value="Mentés"/);
assert.match(view("rpEditor"), />Üdvözlő üzenet<\/textarea>/);
dash.run(`
rpEdit.buttons=[{role_id:"3",label:"Mentés",emoji:"",style:"primary"}];
rp.panels=[{id:1,name:"Mentés",title:"Mentés",channel_id:"2",status:"published",buttons:rpEdit.buttons}];
state.g.rewards=[{level:3,role_id:"3"}];
bk.items=[{id:1,name:"Mentés",created_at:1700000000,roles:3,categories:1,channels:4,bans:0}];
`);
assert.match(view("rpEditor"), />Primary<\/option>/);
assert.match(view("rpList"), /Published/);
assert.match(view("rewards"), /Level <b>3/);
assert.match(view("backupsPage"), /3 roles/);
dash.run(`
state.g.guild.id="1"; state.g.values.general.language="en"; // the preview speaks the guild bot language
st={items:[{id:1,platform:"twitch",account:"mentes",display_name:"Mentés",url:"https://www.twitch.tv/mentes",channel_id:"2",role_id:"1",
  live_message:"",video_message:"",notify_live:true,notify_videos:true,enabled:true,live:true,last_checked:Math.floor(Date.now()/1000)-600,last_error:""},
 {id:2,platform:"tiktok",account:"mentes",display_name:"Mentés",url:"https://www.tiktok.com/@mentes",channel_id:"2",role_id:"",
  live_message:"",video_message:"",notify_live:true,notify_videos:false,enabled:false,live:false,last_checked:null,last_error:"A platform nem érhető el."}],
 limit:5,check_minutes:2,ready:{twitch:false,youtube_api:false,tiktok_videos:false},
 sources:{twitch:null,youtube:null,tiktok:null},keys:{twitch_client_id:"",twitch_secret:"",youtube_key:"",tiktok_rss_url:""}};
stEdit=stNewDraft(); stEdit.platform="tiktok";
lg={main:"2",ignored_channels:[],ignore_bots:true,audit_log:false,
 diagnostics:[{id:"2",name:"Mentés",uses:["main"],problem:"Hiányzó botjogosultság: Üzenetek küldése"}],
 categories:[{key:"members",emoji:"👥",title:"Tagok",title_en:"Members",channel_id:"",events:[{key:"member_join",label:"Belépés",label_en:"Joins",enabled:true}]}]};
lgResults=[{id:"2",ok:false,problem:"A log csatorna törölve lett - állíts be újat."}];
ct={items:[{id:1,channel_id:"2",template:"Mentés {members}",channel_name:"Mentés",exists:true,last_error:"A csatorna törölve lett.",next_update_in:120,preview:"Mentés 151"}],
 limit:5,variables:[{key:"members",label:"Összes tag",label_en:"All members",value:"151"}],role_counts:{},presets:["Mentés {members}"],can_manage:false};
ctEdit=null;
`);
assert.match(view("countersPage"), /Statistics channels/);
assert.match(view("countersPage"), /next update in ~2 min/);
assert.match(view("countersPage"), /All members/);
assert.match(view("countersPage"), /Manage Channels/);
dash.run('ctEdit={id:null,template:"Mentés {members}",mode:"existing",channel_id:"",category_id:""}');
assert.match(view("countersPage"), /Take over an existing channel/);
assert.match(view("countersPage"), /Mentés 151/);
const ctEditorText = view("countersPage");
dash.run('ctEdit=null');
dash.run(`sa={config:{enabled:true,panel_channel_id:"2",review_channel_id:"2",ping_role_id:"",reviewer_role_id:"",accept_role_ids:[],
 min_days:7,cooldown_days:30,title:"Mentés",description:"Mentés",button_label:"Mentés",color:"#8B5CF6",
 questions:[{label:"Mentés?",placeholder:"Mentés",long:false,required:true},{label:"Mentés",placeholder:"",long:true,required:false}],
 dm_enabled:true,accept_message:"Mentés {user}",reject_message:"Mentés {reason}"},
 items:[{id:4,user_id:"5",user_name:"Mentés",user_tag:"Mentés",avatar:null,in_guild:true,joined_at:1700000000,answers:[{q:"Mentés?",a:"Mentés"}],status:"pending",reason:null,decided_by:null,created_at:1700000000,decided_at:null},
  {id:3,user_id:"6",user_name:"Mentés",user_tag:"Mentés",avatar:null,in_guild:false,joined_at:null,answers:[{q:"Mentés",a:""}],status:"rejected",reason:"Mentés",decided_by:"Mentés",created_at:1700000000,decided_at:1700000100}],
 filter:"all",counts:{pending:1,accepted:0,rejected:1},
 problems:["A botnak nincs joga üzenetet küldeni ide: #Mentés","Nincs beállítva a panel csatornája.","A(z) @Mentés rang a bot rangja felett van - húzd a bot rangját fölé."],
 panel:{published:false,channel:null,url:null},limits:{questions:5,label:45,placeholder:100,roles:5,positions:10}};saEdit=null;
 sa.config.panel_style="select"; sa.config.select_placeholder="Mentés"; sa.config.positions=[{label:"Mentés",emoji:"",description:""}]; sa.items[0].position="Mentés";`);
assert.match(view("staffAppsPage"), /Staff applications/);
assert.match(view("staffAppsPage"), /Waiting for review \(1\)/);
assert.match(view("staffAppsPage"), /Declined by Mentés/);
assert.match(view("staffAppsPage"), /No longer on the server/);
assert.match(view("staffAppsPage"), /The bot cannot send messages to #Mentés/);
assert.match(view("staffAppsPage"), /move the bot&#39;s role above it/);
assert.match(view("staffAppsPage"), /hasn.{1,5}t been sent yet/);
assert.match(view("staffAppsPage"), /data-sa-accept="4"/);
assert.doesNotMatch(view("staffAppsPage"), /data-sa-accept="3"/);
const saListText = view("staffAppsPage");
dash.run('saEdit=JSON.parse(JSON.stringify(sa.config))');
assert.match(view("staffAppsPage"), /Staff applications - settings/);
assert.match(view("staffAppsPage"), /Questions \(2\/5\)/);
assert.match(view("staffAppsPage"), /Question 2/);
assert.match(view("staffAppsPage"), /Save and post panel/);
assert.match(view("staffAppsPage"), /the reason for the decline/);
assert.match(view("staffAppsPage"), /Dropdown placeholder/);
assert.match(view("staffAppsPage"), /Positions \(1\/10\)/);
const saEditText = view("staffAppsPage");
dash.run('saEdit=null');
assert.match(view("logsPage"), /Main log channel/);
assert.match(view("logsPage"), /The bot is missing permissions: Üzenetek küldése/) ;
assert.match(view("logsPage"), /View Audit Log/);
assert.match(view("logsPage"), /Members/);
assert.match(view("stList"), /Social notifications/);
assert.match(view("stList"), /checked 10 min ago/);
assert.match(view("stList"), /Your keys/);
assert.match(view("stList"), /Not set/);
assert.doesNotMatch(view("stList"), /\.env/);
assert.match(view("stList"), /The platform is unreachable/);
assert.match(view("stEditor"), /New notification/);
assert.match(view("stEditor"), /TikTok videos need TIKTOK_RSS_URL/);
assert.match(dash.run('section("starboard")'), /Reaction emoji/);
assert.match(dash.run('section("gamenews")'), /Game notification channel/);
for (const sec of ["counting", "wordchain"]) {
  const t = dash.run(`section("${sec}")`);
  assert.doesNotMatch(t.replace(/<[^>]+>/g,"").replace(/[„“][^”]*”/g,"").replace(/\(a = á[^)]*\)/g,"").replaceAll("Mentés",""), /[áéíóöőúüű]/i, "Untranslated " + sec + ": " + (t.replace(/<[^>]+>/g,"").replace(/[„“][^”]*”/g,"").replaceAll("Mentés","").match(/.{0,60}[áéíóöőúüű].{0,30}/i)||[""])[0]);
}
assert.doesNotMatch(dash.run('section("counting")'), /class="info">📊/);
assert.match(dash.run('section("counting")'), /Where are we\? \(last correct number\)/);
assert.match(dash.run('section("wordchain")'), /Extra allowed words/);
dash.run(`state.commands=[{name:"ban",description:{en:"Ban a member.",hu:"Tag kitiltása."},configurable:true,group:false,category:"Moderáció"},
 {name:"play",description:{en:"Play music.",hu:"Zene."},configurable:true,group:false,category:"Zene"},
 {name:"help",description:{en:"Help",hu:"Súgó"},configurable:false,group:false,category:"Súgó"}];
 state.g.commands={disabled:["play"],channels:[]}; cmdDraft=null;`);
const cmdGrid = view("commandsPage");
assert.match(cmdGrid, /1 \/ 2 enabled/);
assert.match(cmdGrid, /Moderation/);
assert.match(cmdGrid, /class="cmd-grid"/);
assert.doesNotMatch(cmdGrid, /\/help/);
dash.run('store.set("cmdView","list")');
assert.match(view("commandsPage"), /class="cmd-list"/);
dash.run('cmdQuery="ban"');
assert.doesNotMatch(view("commandsPage"), /\/play/);
dash.run('cmdQuery=""; cmdShow="off"');
assert.doesNotMatch(view("commandsPage"), /\/ban</);
dash.run('cmdShow="all"');
assert.doesNotMatch(cmdGrid.replace(/<[^>]+>/g,"").replaceAll("Mentés",""), /[áéíóöőúüű]/i, "Untranslated commands page: " + cmdGrid.replace(/<[^>]+>/g," "));
dash.run(`state.page="embeds"; state.me.bot={name:"Vantiq",avatar:null}; state.me.user={id:"1",name:"Mentés"}; eb=null;`);
const ebView = view("embedsPage");
assert.match(ebView, /Embed creator/);
assert.match(ebView, /With a webhook/);
assert.match(ebView, /Preview/);
assert.match(ebView, /Embed 1/);
dash.run(`eb.msg=ebNormalize({content:"Szia <@&3> és <#2> **vastag** ||titok||",embeds:[{title:"T",description:"# Cím\\n> idézet\\n- elem\\n\`\`\`\\nkód\\n\`\`\`",color:0x112233,
  fields:[{name:"a",value:"1",inline:true},{name:"b",value:"2",inline:true}],footer:{text:"láb"},timestamp:"2026-01-01T00:00:00Z"}],buttons:[{label:"Web",url:"https://x.hu",emoji:""}]})`);
const pv = dash.run("ebPreview()");
assert.match(pv, /<span class="dc-mention">@Mentés<\/span>/);
assert.match(pv, /<span class="dc-mention">#Mentés<\/span>/);
assert.match(pv, /<b>vastag<\/b>/);
assert.match(pv, /dc-spoiler/);
assert.match(pv, /class="dc-h1"/);
assert.match(pv, /class="dc-quote"/);
assert.match(pv, /class="dc-pre">kód<\/pre>/);
assert.match(pv, /border-left-color:#112233/);
assert.match(pv, /grid-column:span 6/);
assert.match(pv, /Web ↗/);
dash.run(`eb.msg.content='<img src=x onerror=alert(1)> [x](javascript:alert(1))'`);
assert.doesNotMatch(dash.run("ebPreview()"), /<img src=x|href="javascript/);
const payload = JSON.parse(dash.run("JSON.stringify(ebPayload())"));
assert.equal(payload.embeds[0].color, 0x112233);
assert.equal(payload.embeds[0].fields.length, 2);
assert.equal(payload.buttons.length, 1);
const imported = JSON.parse(dash.run(`JSON.stringify(ebNormalize({messages:[{data:{content:"hi",embeds:[{title:"x",color:16711680}]}}]}))`));
assert.equal(imported.embeds[0].color, "#FF0000");
dash.run('eb.mode="webhook"');
assert.match(view("embedsPage"), /Webhook link/);
{ const t = view("embedsPage").replace(/<textarea[\s\S]*?<\/textarea>/g,"").replace(/<div class="eb-preview"[\s\S]*$/,"").replace(/<[^>]+>/g," ").replaceAll("Mentés","");
  assert.doesNotMatch(t, /[áéíóöőúüű]/i, "Untranslated embed page: " + (t.match(/.{50}[áéíóöőúüű].{30}/i) || [""])[0]); }
dash.run('state.page="overview"; eb=null');
dash.run('state.g.values.honeypot._problems=["A botnak nincs Tagok kitiltása joga."];state.g.values.honeypot._caught=3');
assert.match(dash.run('section("honeypot")'), /<h1>Honeypot<\/h1>/);
assert.match(dash.run('section("honeypot")'), /Softban \(recommended\)/);
assert.match(dash.run('section("honeypot")'), /Ban Members permission/);
assert.match(dash.run('section("honeypot")'), /Caught 3 accounts/);
assert.match(dash.run('section("automod")'), />Delete only</);
assert.doesNotMatch(dash.run('section("honeypot")').replace(/<[^>]+>/g,"").replaceAll("Mentés",""), /[áéíóöőúüű]/i);
assert.match(view("sidebar"), />Moderation &(amp;)? protection</);
assert.match(view("sidebar"), /Reaction roles/);
for (const [label, text] of [["staff list", saListText], ["staff settings", saEditText]])
  assert.doesNotMatch(text.replace(/<textarea[\s\S]*?<\/textarea>/g,"").replace(/<[^>]+>/g,"").replaceAll("Mentés",""), /[áéíóöőúüű]/i, "Untranslated text in " + label + ": " + text.replace(/<[^>]+>/g," "));
assert.doesNotMatch(ctEditorText.replace(/<[^>]+>/g,"").replaceAll("Mentés",""), /[áéíóöőúüű]/i, "Untranslated text in counter editor");
// Report any untranslated authored text in rendered pages (user content excluded).
for(const name of ["sidebar","overview","serverPage","rewards","backupsPage","premiumPage","adminPage","rpList","rpEditor","stList","stEditor","logsPage","countersPage"]) {
 const text=view(name).replace(/<textarea[\s\S]*?<\/textarea>/g,"").replace(/<[^>]+>/g,"").replaceAll("Mentés","").replaceAll("Üdvözlő üzenet","").replaceAll("Üzenetek küldése","");
 assert.doesNotMatch(text,/[áéíóöőúüű]/i,"Untranslated visible text in "+name+": "+text);
}
dash.run("renderApp = () => {}"); // needs a real DOM; the page functions are checked directly
dash.context.UI.setLanguage("hu");
assert.match(view("sidebar"), /Szerver váltása/);
assert.match(view("overview"), /Összes üzenet/);
assert.match(dash.run('section("welcome")'), /Üdvözlés bekapcsolva/);
assert.match(view("rpEditor"), /Panel beállítások/);
assert.match(view("rpEditor"), />Elsődleges<\/option>/);
assert.match(view("stList"), /Közösségi értesítők/);
assert.match(view("stEditor"), /Új értesítő/);
assert.match(view("logsPage"), /Fő log csatorna/);
assert.match(view("logsPage"), /Tagok/);
assert.match(view("staffAppsPage"), /Elbírálásra vár \(1\)/);
dash.run('saEdit=JSON.parse(JSON.stringify(sa.config))');
assert.match(view("staffAppsPage"), /Kérdések \(2\/5\)/);
dash.run('saEdit=null');
// Every language covers the whole catalogue with matching placeholders, and survives a reload.
const placeholders = text => (text.match(/\{\w+\}/g) || []).sort().join();
for (const code of ["de", "ja", "es", "fr"]) {
  const lang = browser();
  lang.context.UI.setLanguage(code);
  assert.equal(lang.context.UI.language, code);
  assert.equal(browser({ saved: lang.storage.get("vantiq_lang") }).context.UI.language, code, code + " must persist");
  for (const [key, en] of lang.context.VantiqMessages) {
    const text = lang.context.VantiqLanguages[code][key];
    assert.ok(text !== undefined, `Missing ${code}: ${key}`);
    assert.equal(placeholders(text), placeholders(en), `Placeholders differ (${code}): ${key}`);
  }
  assert.equal(lang.context.UI.pair("Leaves", "Kilépés"), {de:"Austritte",ja:"退出",es:lang.context.UI.pair("Leaves","Kilépés"),fr:lang.context.UI.pair("Leaves","Kilépés")}[code]);
  dash.context.UI.setLanguage(code);
  for (const name of ["sidebar","overview","serverPage","rewards","backupsPage","premiumPage","adminPage","commandsPage","logsPage","countersPage","staffAppsPage"]) {
    const text = view(name).replace(/<textarea[\s\S]*?<\/textarea>/g,"").replace(/<[^>]+>/g," ").replaceAll("Mentés","").replaceAll("Üzenetek küldése","");
    assert.doesNotMatch(text, /[őűŐŰ]|Mentés|Beállítás|Vissza/, `Hungarian left in ${code} ${name}: ` + text.match(/.{0,40}[őűŐŰ].{0,30}/)?.[0]);
    assert.doesNotMatch(text, /\b(Save|Settings|Channel|Delete|Overview|Backup and|Members)\b/, `English left in ${code} ${name}`);
  }
}
// The public pages carry Hungarian keys in data-ui-text / data-ui-html; each must exist in the catalogue.
const keys = new Set(b.context.VantiqMessages.map(m => m[0]));
for (const page of ["home", "status", "advent", "roadmap", "docs", "builder", "terms", "privacy", "refund"]) {
  const source = fs.readFileSync(path.join(root, page + ".html"), "utf8");
  for (const [, raw] of source.matchAll(/data-ui-(?:text|ph|label)="([^"]+)"/g)) {
    const key = raw.replaceAll("&amp;", "&").replaceAll("&quot;", '"');
    assert.ok(keys.has(key) || !/[áéíóöőúüű]/i.test(key), `${page}.html: not in the catalogue: ${key}`);
  }
}
console.log("Website i18n: syntax, bootstraps, both languages, schema, persistence, storage fallback, all dashboard views and user-content safety passed.");
