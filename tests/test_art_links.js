"use strict";
const assert=require("node:assert/strict");
const fs=require("node:fs");
const path=require("node:path");
const vm=require("node:vm");
const src=fs.readFileSync(path.join(__dirname,"../photoframe_app/src/web/app.js"),"utf8");
const start=src.indexOf("// Only canonical public images");
const end=src.indexOf("function paint(){",start);
assert.ok(start>=0 && end>start);
function node(tag){
 return {tag, children:[], append(...nodes){this.children.push(...nodes)},
   appendChild(n){this.children.push(n)},replaceChildren(){this.children=[]}};
}
const root=node("ol");
const context={ $:()=>root, list:()=>{root.children=[node("empty")]},
 time:()=>"09:00",document:{createElement:node,createTextNode:text=>({text})}};
vm.createContext(context);
vm.runInContext(src.slice(start,end),context);
const image="https://www.artic.edu/iiif/2/2d484387-2509-5e8e-2c43-22f9981972eb/full/843,/0/default.jpg";
const source="https://www.artic.edu/artworks/27992";
assert.equal(context.artworkLink({image_url:image,source_url:source}),image);
assert.equal(context.artworkLink({source_url:source}),source);
assert.equal(context.artworkLink({image_url:"javascript:alert(1)",source_url:"https://www.artic.edu.evil.test/artworks/1"}),null);
assert.equal(context.artworkLink({image_url:image+"?redirect=1"}),null);
context.listArtworks([{title:"<safe text>",artist:"Artist",reason:"Reason",image_url:image}],["slot"]);
const [time,title,tail]=root.children[0].children;
assert.equal(time.text,"09:00　");
assert.equal(title.tag,"a");assert.equal(title.textContent,"<safe text>");assert.equal(title.href,image);
assert.equal(title.target,"_blank");assert.equal(title.rel,"noopener noreferrer");assert.equal(title.className,"artwork-title");
assert.equal(tail.text," · Artist — Reason");
context.listArtworks([{title:"제목",image_url:"https://other.test/img"}],[]);
assert.equal(root.children[0].children[1].tag,"strong");
context.listArtworks([],[]);assert.equal(root.children[0].tag,"empty");
console.log("Artwork link security and DOM rendering passed.");
