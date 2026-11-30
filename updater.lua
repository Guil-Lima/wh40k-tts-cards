--wh40k-autoupdate 586ee1fc
local R="https://raw.githubusercontent.com/Guil-Lima/wh40k-tts-cards/main/"
local LV="586ee1fc"
local A="https://api.github.com/repos/Guil-Lima/wh40k-tts-cards/contents/"
local B="main"
local function G(f)local o,v=pcall(f)if o then return v end end
local function gv(n)return G(function()return Global.getVar(n)end)end
local function sv(n,x)G(function()Global.setVar(n,x)end)end
local function up(V,u)if type(u)~="string"or u:sub(1,#R)~=R then return end
local p,o=u:sub(#R+1):match("^([^%?]+)%?v=(.+)$")local w=p and V[p]
if type(w)=="string"and w~=o then return R..p.."?v="..w,p end end
local function fix(o,V,S,L)local n,ps=0,nil
local ci=o.CustomImage if type(ci)=="table"then local w,p=up(V,ci.ImageURL)if w then ci.ImageURL=w n=n+1 ps=p end end
if type(o.CustomDeck)=="table"then for _,c in pairs(o.CustomDeck)do
local w,p=up(V,c.FaceURL)if w then c.FaceURL=w n=n+1 ps=ps or p end
w=up(V,c.BackURL)if w then c.BackURL=w n=n+1 end end end
local s=ps and tonumber(S[ps])if s and type(o.Transform)=="table"then o.Transform.scaleX=s o.Transform.scaleZ=s end
if L and type(o.LuaScript)=="string"and o.LuaScript~=L and o.LuaScript:find("^%-%-wh40k%-autoupdate")then o.LuaScript=L n=n+1 end
if type(o.ContainedObjects)=="table"then for _,c in ipairs(o.ContainedObjects)do n=n+fix(c,V,S,L)end end
return n end
local function apply(V,L)if self==nil then return end
local S=type(V["@scale"])=="table"and V["@scale"]or{}
local d=G(function()return self.getData()end)
if d and fix(d,V,S,L)>0 then local nm=G(function()return self.getName()end)or""
d.GUID=nil self.destruct()spawnObjectData({data=d})print("[WH40K] Updated: "..nm)end end
local function fetch(u,k,want,cb)local x=gv(k)if x then return cb(x)end
if gv(k.."_P")then Wait.condition(function()cb(gv(k))end,function()return gv(k)~=nil or not gv(k.."_P")end,30)return end
sv(k.."_P",true)
local function ok(q)return type(q.text)=="string"and q.text:find(want)~=nil end
local function done(x)sv(k.."_P",false)if x then sv(k,x)end cb(x)end
local function raw()WebRequest.get(R..u,function(q)done(ok(q)and q.text or nil)end)end
if A==""then return raw()end
local f=G(function()WebRequest.custom(A..u.."?ref="..B,"GET",true,"",{Accept="application/vnd.github.raw"},
function(q)if ok(q)then done(q.text)else raw()end end)return true end)
if not f then raw()end end
function wh40kCheck()fetch("versions.json","WH40K_VJ",'"@lua"',function(t)
local V=t and G(function()return JSON.decode(t)end)
if type(V)~="table"then if not gv("WH40K_ERR")then sv("WH40K_ERR",true)print("[WH40K] Could not check for card updates")end return end
if type(V["@lua"])=="string"and V["@lua"]~=LV then fetch("updater.lua","WH40K_LUA","^%-%-wh40k%-autoupdate",function(L)
if type(L)=="string"and L:find("^%-%-wh40k%-autoupdate")then apply(V,L)else apply(V)end end)
else apply(V)end end)end
function onLoad()Wait.frames(wh40kCheck,20)end
