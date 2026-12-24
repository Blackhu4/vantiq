"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const path = require("node:path");
const html = fs.readFileSync(path.join(__dirname,"../bot/dashboard/static/index.html"),"utf8");
let src = [...html.matchAll(/<script>([\s\S]*?)<\/script>/g)][0][1];
src = src.replace(/\nboot\(\);/, '\n// boot called by tests');
const guildId = '1558113471973847414';
function create(pathname){
 const apiCalls=[]; const pushed=[]; const handlers={};
 const nodes = new Map(); const node = () => ({innerHTML:'',textContent:'',dataset:{},style:{},value:'',focus(){},setSelectionRange(){}});
 const document = {querySelector(q){if(!nodes.has(q))nodes.set(q,node());return nodes.get(q);},querySelectorAll(){return []},addEventListener(){},getElementById(id){return this.querySelector('#'+id)}};
 const location = {pathname,href:pathname,replace(v){this.pathname=v}};
 const response = body => ({ok:true, status:200,headers:{get:()=> 'application/json'},json:async()=>body});
 const me = {owner:true,guilds:[{id:guildId,name:'Guild',bot:true}],bot:{avatar:null,commands:3,users:5}};
 const fetch = async url => {apiCalls.push(url);
   if(url==='/api/info')return response({name:'Bot'});
   if(url==='/api/me')return response(me);
   if(url==='/api/schema')return response({});
   if(url==='/api/commands')return response({commands:[]});
   if(url==='/api/admin/servers')return response({guilds:me.guilds});
   if(url===`/api/guild/${guildId}`)return response({guild:{id:guildId,name:'Guild'},premium:{active:false}});
   return {ok:false,status:403,headers:{get:()=> 'text/plain'},text:async()=> 'forbidden'};
 };
 const context = vm.createContext({console,document,location,fetch,history:{pushState(_a,_b,p){pushed.push(p);location.pathname=p}},
  localStorage:{getItem:k=>k==='gid'?guildId:null,setItem(){}},window:{addEventListener(name,fn){handlers[name]=fn}},
  UI:{language:'en',locale:'en-US',html:(s,...xs)=>s.map((x,i)=>x+(xs[i]||'')).join(''),text:x=>x,message:x=>x,apply(){},onChange(){}},
  setTimeout(){},clearTimeout(){},scrollTo(){},navigator:{}});
 vm.runInContext(src,context);
 vm.runInContext('renderApp=()=>{};renderAuth=()=>{};',context);
 return {context,apiCalls,pushed,location,handlers};
}
(async()=>{
 const bare=create('/dashboard'); await vm.runInContext('boot()',bare.context);
 assert.equal(vm.runInContext('state.gid',bare.context),null,'bare dashboard must ignore saved guild ID');
 assert(!bare.apiCalls.includes(`/api/guild/${guildId}`));
 await vm.runInContext(`openGuild('${guildId}')`,bare.context);
 assert.equal(bare.location.pathname,`/dashboard/${guildId}`,'clicking a guild must change pathname');
 assert(bare.pushed.includes(`/dashboard/${guildId}`));
 const deep=create(`/dashboard/${guildId}`);await vm.runInContext('boot()',deep.context);
 assert.equal(vm.runInContext('state.gid',deep.context),guildId,'direct URL must load guild');
 const admin=create('/admin');await vm.runInContext('boot()',admin.context);
 assert(admin.apiCalls.includes('/api/admin/servers'));
 await vm.runInContext(`openGuild('${guildId}')`,admin.context);
 assert.equal(admin.location.pathname,`/admin/${guildId}`);
 console.log('Dashboard URL navigation OK');
})().catch(err=>{console.error(err);process.exitCode=1});
