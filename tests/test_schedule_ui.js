"use strict";
const assert=require("node:assert/strict");
const fs=require("node:fs");
const vm=require("node:vm");
const path=require("node:path");
const src=fs.readFileSync(path.join(__dirname,"../photoframe_app/src/web/app.js"),"utf8");
const from=src.indexOf("function renderTimeline(rows)");
const to=src.indexOf("function paint(){",from);
assert.ok(from>=0&&to>from);
function node(tag){return {tag,children:[],style:{},attrs:{},append(...nodes){this.children.push(...nodes)},appendChild(n){this.children.push(n)},replaceChildren(){this.children=[]},setAttribute(k,v){this.attrs[k]=v;}}}
const root=node("root");
const context={$:()=>root,document:{createElement:node}};
vm.createContext(context);
vm.runInContext(src.slice(from,to),context);
context.renderTimeline([
 {key:"saturday",label:"토요일",current:true,segments:[
  {start:"00:00",end:"07:00",minutes:420,mode:"info",quiet:true},
  {start:"07:00",end:"09:00",minutes:120,mode:"info",quiet:false},
  {start:"09:00",end:"22:00",minutes:780,mode:"art",quiet:false},
  {start:"22:00",end:"24:00",minutes:120,mode:"art",quiet:true}
 ]},
 {key:"sunday",label:"일요일",current:false,segments:[
  {start:"00:00",end:"07:00",minutes:420,mode:"art",quiet:true},
  {start:"07:00",end:"18:30",minutes:690,mode:"art",quiet:false},
  {start:"18:30",end:"22:00",minutes:210,mode:"info",quiet:false},
  {start:"22:00",end:"24:00",minutes:120,mode:"info",quiet:true}
 ]}
]);
assert.equal(root.children.length,2);
const [sat,sun]=root.children;
assert.equal(sat.children[0].textContent,"토요일 · 오늘");
assert.equal(sat.children[1].children[2].style.flexGrow,"780");
assert.equal(sat.children[1].children[3].className,"timeline-segment art hold");
assert.match(sat.children[2].textContent,/22:00–24:00 명화 유지/);
assert.match(sun.children[1].attrs["aria-label"],/18:30–22:00 알림장/);
assert.equal(sun.children[1].children[0].className,"timeline-segment art hold");
context.renderTimeline([{key:"saturday",label:"토요일",current:true,segments:[
 {start:"00:00",end:"07:00",minutes:420,mode:"info",quiet:true},
 {start:"07:00",end:"22:00",minutes:900,mode:"art",quiet:false},
 {start:"22:00",end:"24:00",minutes:120,mode:"art",quiet:true}
]}]);
assert.equal(root.children[0].children[1].children.length,3);
assert.equal(root.children[0].children[1].children[1].style.flexGrow,"900");
assert.match(root.children[0].children[2].textContent,/07:00–22:00 명화/);
assert.doesNotMatch(root.children[0].children[2].textContent,/07:00–09:00 알림장/);
context.renderTimeline([]);
assert.equal(root.children.length,0);
console.log("Weekend timeline rendering passed.");
