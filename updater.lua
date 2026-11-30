--wh40k-autoupdate e010974b
local RB="https://raw.githubusercontent.com/Guil-Lima/wh40k-tts-cards/"
local REF="main"
local A="https://api.github.com/repos/Guil-Lima/wh40k-tts-cards/"
local LV="e010974b"
local function G(f)local o,v=pcall(f)if o then return v end end
local function gv(n)return G(function()return Global.getVar(n)end)end
local function sv(n,x)G(function()Global.setVar(n,x)end)end
local function up(V,u,SHA)if type(u)~="string"or u:sub(1,#RB)~=RB then return end
local r,p,o=u:sub(#RB+1):match("^([^/]+)/([^%?]+)%?v=(.+)$")local w=p and V[p]
if type(w)~="string"then return end
if w~=o or(SHA and r==REF)then return RB..(SHA or REF).."/"..p.."?v="..w,p,w~=o end end
local function fix(o,V,S,L,SHA)local n,ps=0,nil
local function one(t,k)local w,p,nv=up(V,t[k],SHA)if w then t[k]=w n=n+1 if nv then ps=ps or p end end end
if type(o.CustomImage)=="table"then one(o.CustomImage,"ImageURL")end
if type(o.CustomDeck)=="table"then for _,c in pairs(o.CustomDeck)do one(c,"FaceURL")one(c,"BackURL")end end
local s=ps and tonumber(S[ps])if s and type(o.Transform)=="table"then o.Transform.scaleX=s o.Transform.scaleZ=s end
if L and type(o.LuaScript)=="string"and o.LuaScript~=L and o.LuaScript:find("^%-%-wh40k%-autoupdate")then o.LuaScript=L n=n+1 end
if type(o.ContainedObjects)=="table"then for _,c in ipairs(o.ContainedObjects)do n=n+fix(c,V,S,L,SHA)end end
return n end
local function apply(V,L,SHA)if self==nil then return end
local S=type(V["@scale"])=="table"and V["@scale"]or{}
local d=G(function()return self.getData()end)
if d and fix(d,V,S,L,SHA)>0 then local nm=G(function()return self.getName()end)or""
d.GUID=nil self.destruct()spawnObjectData({data=d})print("[WH40K] Updated: "..nm)end end
local function req(u,h,want,cb)local function ok(q)return type(q.text)=="string"and q.text:find(want)~=nil end
local f=G(function()if h then WebRequest.custom(u,"GET",true,"",h,function(q)cb(ok(q)and q.text or nil)end)
else WebRequest.get(u,function(q)cb(ok(q)and q.text or nil)end)end return true end)if not f then cb(nil)end end
local function once(k,run,cb)local x=gv(k)if x then return cb(x)end
if gv(k.."_P")then Wait.condition(function()cb(gv(k))end,function()return gv(k)~=nil or not gv(k.."_P")end,30)return end
sv(k.."_P",true)run(function(v)sv(k.."_P",false)if v then sv(k,v)end cb(v)end)end
local function sha(cb)if A==""then return cb(nil)end
once("WH40K_SHA",function(done)req(A.."commits/"..REF,{Accept="application/vnd.github.sha"},"^%x%x%x%x%x%x%x%x",
function(t)done(t and t:match("^%x+")or"-")end)end,function(s)cb(s and #s==40 and s or nil)end)end
local function file(name,want,k,SHA,cb)once(k,function(done)req(RB..(SHA or REF).."/"..name,nil,want,function(t)
if t or not SHA then return done(t)end req(RB..REF.."/"..name,nil,want,done)end)end,cb)end
function wh40kCheck()sha(function(SHA)file("versions.json",'"@lua"',"WH40K_V4",SHA,function(t)
local V=t and G(function()return JSON.decode(t)end)
if type(V)~="table"then if not gv("WH40K_ERR")then sv("WH40K_ERR",true)print("[WH40K] Could not check for card updates")end return end
if type(V["@lua"])=="string"and V["@lua"]~=LV then file("updater.lua","^%-%-wh40k%-autoupdate","WH40K_L4",SHA,function(L)
if type(L)=="string"then apply(V,L,SHA)else apply(V,nil,SHA)end end)
else apply(V,nil,SHA)end end)end)end
function onLoad()Wait.frames(wh40kCheck,20)end
