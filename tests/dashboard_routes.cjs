"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const script = [...fs.readFileSync(require("node:path").join(__dirname,"../bot/dashboard/static/index.html"),"utf8").matchAll(/<script>([\s\S]*?)<\/script>/g)][0][1];
const GID = "1558113471973847414";
const me = {user:{name:"Owner"},guilds:[{id:GID,name:"Personal Server",bot:true,members:10}],bot:{name:"Bot",guilds:2,users:20,commands:98},owner:true,perks:[]};
function setup(pathname, admin = false) {
  const nodes = new Map(); const calls = []; const paths = [];
  const node = () => ({innerHTML:"",textContent:"",value:"",dataset:{},style:{},focus(){},setSelectionRange(){},setAttribute(){},remove(){},append(){},addEventListener(){},insertAdjacentHTML(){},
    classList:{add(){},remove(){},toggle(){}},closest:()=>null,insertAdjacentElement(){},prepend(){},append(){},querySelectorAll:()=>[],querySelector:q => q === ":scope > .layout" ? null : node(),get firstElementChild(){return node();}});
  const document = {documentElement:node(),querySelector:q => {if(!nodes.has(q)) nodes.set(q,node());return nodes.get(q);},querySelectorAll:()=>[],addEventListener(){},createElement:()=>node(),getElementById:()=>null,body:node()};
  const location = { pathname, href: pathname };
  const stateStorage = new Map([["gid",GID]]); // previously selected server MUST be ignored on bare routes
  const reply = (body) => ({ok:true,status:200,headers:{get:()=>"application/json"},json:async()=>body});
  const fetch = async (url) => {
    calls.push(url);
    if(url === "/api/info") return reply({name:"Bot",guilds:2});
    if(url === "/api/me") return reply(me);
    if(url === "/api/schema") return reply({});
    if(url === "/api/admin/servers") return reply({guilds:[{id:GID,name:"Personal Server",members:10,bot:true},{id:"1558113471973847415",name:"Other Server",members:10,bot:true}]});
    if(url === `/api/guild/${GID}`) return reply({guild:{id:GID,name:"Personal Server",members:10,channels:3,roles:3,boosts:0},premium:{active:false},
      stats:{},leaderboard:[],cases:[],channels:[],roles:[],rewards:[],values:{}});
    return {ok:false,status:403,headers:{get:()=>"text/plain"},text:async()=>"no access"};
  };
  const UI = {text:v=>v,html: (l,...xs)=>l.reduce((s,c,i)=>s+c+(xs[i]??""),""),message:v=>v,locale:"en",language:"en",apply(){},onChange(){}};
  const context = vm.createContext({document,location,navigator:{},console,UI,fetch,
    localStorage:{getItem:k=>stateStorage.get(k)||null,setItem:(k,v)=>stateStorage.set(k,v)},
    history:{pushState(_a,_b,v){paths.push(v);location.pathname=v;},replaceState(_a,_b,v){location.pathname=v;}}, scrollTo(){},clearTimeout(){},setTimeout(){},
  });
  context.window=context; context.msIcon=()=>"";
  context.window.addEventListener=()=>{}; context.addEventListener=()=>{}; context.MutationObserver=class{observe(){}};
  context.VQ={off:[],docsOff:[],languageMenu:()=>"",appearanceMenu:()=>""};
  vm.runInContext(fs.readFileSync(require("node:path").join(__dirname,"../bot/dashboard/static/builder.js"),"utf8"), context);
  vm.runInContext(script.replace(/\nboot\(\);/,"\n// manually start boot"), context);
  vm.runInContext(fs.readFileSync(require("node:path").join(__dirname,"../bot/dashboard/static/manage.js"),"utf8"), context);
  vm.runInContext(fs.readFileSync(require("node:path").join(__dirname,"../bot/dashboard/static/community.js"),"utf8"), context);
  for (const file of ["board.js","savebar.js","admin.js","look.js","autoboard.js","events.js", "own.js", "shop.js", "shell.js", "alerts.js", "roles.js"]) vm.runInContext(fs.readFileSync(require("node:path").join(__dirname,"../bot/dashboard/static",file),"utf8"), context);
  return {context,nodes,calls,paths};
}
(async()=>{
  const root=setup("/dashboard");
  await vm.runInContext("boot()",root.context);
  assert.equal(vm.runInContext("initials('')",root.context),"?", "missing server title needs a visible fallback");
  assert.equal(vm.runInContext("state.picker",root.context),true);
  assert.equal(vm.runInContext("state.gid",root.context),null);
  assert.ok(!root.calls.includes(`/api/guild/${GID}`),"must not restore localStorage guild");
  const specific=setup(`/dashboard/${GID}`);
  await vm.runInContext("boot()",specific.context);
  assert.equal(vm.runInContext("state.gid",specific.context),GID);
  const dev=setup("/admin");
  await vm.runInContext("boot()",dev.context);
  assert.equal(vm.runInContext("state.page + '/' + adminTab",dev.context),"admin/overview","/admin opens the panel, not a list of servers");
  const old=setup("/admin/panel");
  await vm.runInContext("boot()",old.context);
  assert.equal(old.context.location.pathname,"/admin");
  const managed=setup(`/admin/${GID}`);
  await vm.runInContext("boot()",managed.context);
  assert.equal(vm.runInContext("state.gid",managed.context),GID);
  assert.ok(dev.calls.includes("/api/admin/servers"));
  assert.equal(vm.runInContext("state.adminGuilds.length",dev.context),2);
  console.log("Dashboard routes: bare dashboard ignores previous guild, explicit guild URLs and owner directory passed.");
})().catch(e=>{console.error(e);process.exitCode=1;});
