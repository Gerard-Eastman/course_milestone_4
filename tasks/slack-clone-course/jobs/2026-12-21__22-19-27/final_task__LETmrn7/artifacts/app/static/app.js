var S={token:null,user:null,ws:null,cur:null,workspaces:[],channels:[]};
var authMode="login";

function $(t){return document.querySelector('[data-testid="'+t+'"],[data-'+t+'],#'+t)}
function show(t,on){var e=$(t)||document.getElementById(t);if(e)e.hidden=!on}
function setText(t,text){var e=$(t);if(e)e.textContent=text==null?"":String(text)}
function setError(t,text){var e=$(t);if(e){e.textContent=text||"";e.hidden=!text}}
async function api(method,path,body){
  try{
    var o={method:method,headers:{}};
    if(S.token)o.headers.Authorization="Bearer "+S.token;
    if(body!==undefined){o.headers["Content-Type"]="application/json";o.body=JSON.stringify(body)}
    var r=await fetch(path,o), d={};
    try{d=await r.json()}catch(_){}
    return {status:r.status,data:d}
  }catch(_){return {status:0,data:{error:"Network error"}}}
}
function errText(r,fallback){return r&&r.data&&typeof r.data.error==="string"&&r.data.error?r.data.error:fallback}
function setToken(t){
  S.token=t||null;
  window.__huddle_token=t||null;
  if(t)localStorage.setItem("huddle.token",t);else localStorage.removeItem("huddle.token")
}
function setAuthMode(m){
  authMode=m;
  setText("auth-title",m==="register"?"Create an account":"Sign in");
  setText("auth-submit",m==="register"?"Create account":"Sign in");
  setText("auth-toggle",m==="register"?"Already have an account? Sign in":"New here? Create an account");
  show("auth-display-name-row",m==="register");
  setError("auth-error","");
}
function showAuth(){
  show("app-shell",false);show("workspace-panel",false);show("create-channel-modal",false);
  show("channel-settings-modal",false);show("workspace-settings-modal",false);
  var p=$("auth-password");if(p)p.value="";
  setAuthMode("login");show("auth-modal",true)
}
async function onAuth(e){
  e.preventDefault();
  var u=($("auth-username").value||"").trim(),p=$("auth-password").value||"",dn=($("auth-display-name").value||"").trim();
  if(!u||!p){setError("auth-error","Enter a username and a password.");return}
  if(authMode==="register"&&!/^[A-Za-z0-9_]+$/.test(u)){setError("auth-error","Username may use only letters, digits and _ (no spaces).");return}
  if(authMode==="register"&&p.length<8){setError("auth-error","Password must be at least 8 characters.");return}
  var body={username:u,password:p};
  if(authMode==="register"&&dn)body.display_name=dn;
  var r=await api("POST",authMode==="register"?"/api/auth/register":"/api/auth/login",body);
  var ok=authMode==="register"?r.status===201:r.status===200;
  if(!ok){setError("auth-error",r.status===401?"Wrong username or password.":r.status===409?"That username is already taken.":errText(r,"Something went wrong. Try again."));return}
  setToken(r.data.token);S.user=r.data.user;setError("auth-error","");$("auth-password").value="";enterApp()
}
function enterApp(){
  show("auth-modal",false);show("app-shell",true);
  setText("current-user",(S.user.display_name||S.user.username)+(S.user.display_name!==S.user.username?" @"+S.user.username:""));
  loadWorkspaces()
}
function logout(){
  if(typeof closeSocket==="function")closeSocket();
  setToken(null);S.user=null;S.ws=null;S.cur=null;S.channels=[];showAuth()
}
async function loadWorkspaces(prefer){
  var r=await api("GET","/api/workspaces");S.workspaces=r.status===200&&Array.isArray(r.data.workspaces)?r.data.workspaces:[];
  renderWorkspaceList();
  if(!S.workspaces.length){S.ws=null;openWorkspacePanel();return}
  var slug=prefer||localStorage.getItem("huddle.workspace");
  var w=S.workspaces.find(function(x){return x.slug===slug})||S.workspaces[0];
  show("workspace-panel",false);openWorkspace(w.slug)
}
function renderWorkspaceList(){
  var e=$("workspace-list");if(!e)return;e.replaceChildren();
  S.workspaces.forEach(function(w){
    var b=document.createElement("button");b.type="button";b.className="link";b.dataset.workspaceSlug=w.slug;b.textContent="Open "+w.name;
    b.addEventListener("click",function(){show("workspace-panel",false);openWorkspace(w.slug)});e.appendChild(b)
  })
}
function openWorkspacePanel(){
  show("workspace-empty-copy",!S.workspaces.length);show("workspace-panel-close",!!S.ws);
  setError("workspace-create-error","");setError("join-workspace-error","");show("workspace-panel",true)
}
function slugify(name){
  var s=name.toLowerCase().replace(/[^a-z0-9]+/g,"-").replace(/^-+|-+$/g,"").slice(0,26);
  return s.length<2?"ws-"+s:s
}
async function openWorkspace(slug,channelId){
  var r=await api("GET","/api/workspaces/"+encodeURIComponent(slug)+"?include_archived=1");
  if(r.status!==200){openWorkspacePanel();return}
  S.ws=r.data.workspace;S.channels=r.data.channels||[];localStorage.setItem("huddle.workspace",slug);
  setText("workspace-header",S.ws.name);renderChannels();
  var wanted=channelId||Number(localStorage.getItem("huddle.channel"));
  var c=S.channels.find(function(x){return Number(x.id)===Number(wanted)})||S.channels.find(function(x){return x.name==="general"})||S.channels[0];
  if(c)openChannel(c.id)
}
function renderChannels(){
  var e=$("channel-list");if(!e)return;e.replaceChildren();
  S.channels.forEach(function(c){
    var b=document.createElement("button");b.type="button";b.className="channel-entry"+(S.cur&&S.cur.id===c.id?" active":"")+(c.is_archived?" archived":"");
    b.dataset.testid="channel-entry";b.dataset.channelId=c.id;b.dataset.channelName=c.name;
    b.textContent="#"+c.name+(c.is_private?" (private)":"")+(c.is_archived?" (archived)":"");
    b.addEventListener("click",function(){openChannel(c.id)});e.appendChild(b)
  })
}
function renderHeader(){
  if(!S.cur)return;
  setText("channel-title","#"+S.cur.name);setText("channel-topic",S.cur.topic||"No topic set");
  var i=$("message-input");if(i)i.placeholder="Message #"+S.cur.name
}
function updateChannel(c){
  var i=S.channels.findIndex(function(x){return x.id===c.id});if(i>=0)S.channels[i]=c;else S.channels.push(c);
  if(S.cur&&S.cur.id===c.id){S.cur=c;renderHeader()}renderChannels()
}
async function openChannel(id){
  var c=S.channels.find(function(x){return Number(x.id)===Number(id)});if(!c)return;
  S.cur=c;localStorage.setItem("huddle.channel",String(id));renderChannels();renderHeader();
  if(!c.is_private&&!c.is_archived)await api("POST","/api/channels/"+c.id+"/join");
  if(typeof loadMessages==="function")loadMessages()
}
function openCreateChannel(){
  $("create-channel-name").value="";$("create-channel-private").checked=false;setError("create-channel-error","");
  show("create-channel-modal",true);$("create-channel-name").focus()
}
async function onCreateWorkspace(e){
  e.preventDefault();var name=($("workspace-create-name").value||"").trim();
  if(!name){setError("workspace-create-error","Enter a workspace name.");return}
  var input=($("workspace-create-slug").value||"").trim(),slug=input||slugify(name);
  var r=await api("POST","/api/workspaces",{slug:slug,name:name});
  if(r.status===409&&!input){slug=slug+"-"+Math.floor(1000+Math.random()*9000);r=await api("POST","/api/workspaces",{slug:slug,name:name})}
  if(r.status!==201){setError("workspace-create-error",r.status===409?"That workspace slug is already taken.":errText(r,"Could not create the workspace."));return}
  $("workspace-create-name").value="";$("workspace-create-slug").value="";await loadWorkspaces(r.data.workspace.slug)
}
async function onJoinWorkspace(e){
  e.preventDefault();var code=($("join-workspace-input").value||"").trim();
  if(!code){setError("join-workspace-error","Enter an invitation code.");return}
  var r=await api("POST","/api/invitations/"+encodeURIComponent(code)+"/accept");
  if(r.status===200){$("join-workspace-input").value="";await loadWorkspaces(r.data.workspace.slug);return}
  var w=await api("GET","/api/workspaces/"+encodeURIComponent(code));
  if(w.status===200&&w.data.workspace&&w.data.workspace.join_mode==="open"){
    var cs=w.data.channels||[],g=cs.find(function(x){return x.name==="general"})||cs[0];
    if(g)await api("POST","/api/channels/"+g.id+"/join");
    $("join-workspace-input").value="";await loadWorkspaces(code);return
  }
  setError("join-workspace-error",r.status===403?"This invitation is for another user.":"Invalid or expired invitation code.")
}
async function onCreateChannel(e){
  e.preventDefault();var name=($("create-channel-name").value||"").trim().toLowerCase().replace(/\s+/g,"-");
  if(!name){setError("create-channel-error","Enter a channel name.");return}
  var r=await api("POST","/api/workspaces/"+encodeURIComponent(S.ws.slug)+"/channels",{name:name,is_private:$("create-channel-private").checked});
  if(r.status!==201){setError("create-channel-error",r.status===409?"A channel named #"+name+" already exists.":errText(r,"Could not create the channel."));return}
  show("create-channel-modal",false);S.channels.push(r.data.channel);await openChannel(r.data.channel.id)
}
function wireApp(){
  $("auth-form").addEventListener("submit",onAuth);$("auth-toggle").addEventListener("click",function(){setAuthMode(authMode==="login"?"register":"login")});
  $("logout-btn").addEventListener("click",logout);$("new-channel-btn").addEventListener("click",openCreateChannel);
  $("create-channel-form").addEventListener("submit",onCreateChannel);$("create-channel-cancel").addEventListener("click",function(){show("create-channel-modal",false)});
  $("workspace-create-form").addEventListener("submit",onCreateWorkspace);$("join-workspace-form").addEventListener("submit",onJoinWorkspace);
  $("empty-state-create-workspace").addEventListener("click",function(){$("workspace-create-name").focus()});
  $("switch-workspace-btn").addEventListener("click",openWorkspacePanel);$("workspace-panel-close").addEventListener("click",function(){show("workspace-panel",false)})
}
async function boot(){
  wireApp();var q=new URLSearchParams(location.search),t=q.get("token")||localStorage.getItem("huddle.token");
  if(t){setToken(t);var r=await api("GET","/api/auth/me");if(r.status===200){S.user=r.data.user;enterApp();return}setToken(null)}
  showAuth()
}
document.addEventListener("DOMContentLoaded",boot);
