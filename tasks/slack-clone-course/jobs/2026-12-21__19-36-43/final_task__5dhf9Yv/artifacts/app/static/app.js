var S={token:null,user:null,ws:null,cur:null,workspaces:[],channels:[]};
var authMode='login';
function $(t){return document.querySelector('[data-testid="'+t+'"]')||document.getElementById(t)||document.querySelector('[data-'+t+']')}
function show(t,on){var e=$(t);if(e)e.hidden=!on}
function setText(t,x){var e=$(t);if(e)e.textContent=x==null?'':x}
function setError(t,x){var e=$(t);if(e){e.textContent=x||'';e.hidden=!x}}
async function api(method,path,body){
  try{var o={method:method,headers:{}};if(S.token)o.headers.Authorization='Bearer '+S.token;if(body!==undefined){o.headers['Content-Type']='application/json';o.body=JSON.stringify(body)}
    var r=await fetch(path,o),d={};try{d=await r.json()}catch(e){}return {status:r.status,data:d}
  }catch(e){return {status:0,data:{error:'Network error'}}}
}
function errText(r,f){return r&&r.data&&typeof r.data.error==='string'&&r.data.error?r.data.error:f}
function setToken(t){S.token=t||null;window.__huddle_token=t||null;if(t)localStorage.setItem('huddle.token',t);else localStorage.removeItem('huddle.token')}
function setAuthMode(m){authMode=m;setText('auth-title',m==='register'?'Create an account':'Sign in');setText('auth-submit',m==='register'?'Create account':'Sign in');setText('auth-toggle',m==='register'?'Already have an account? Sign in':'New here? Create an account');show('auth-display-name-row',m==='register');setError('auth-error','')}
function showAuth(){show('app-shell',false);show('workspace-panel',false);show('create-channel-modal',false);show('channel-settings-modal',false);show('workspace-settings-modal',false);var p=$('auth-password');if(p)p.value='';setAuthMode('login');show('auth-modal',true)}
function wireApp(){
  $('auth-form').addEventListener('submit',onAuth);$('auth-toggle').addEventListener('click',function(){setAuthMode(authMode==='login'?'register':'login')});
  $('logout-btn').addEventListener('click',logout);$('new-channel-btn').addEventListener('click',openCreateChannel);
  $('create-channel-form').addEventListener('submit',onCreateChannel);$('create-channel-cancel').addEventListener('click',function(){show('create-channel-modal',false)});
  $('workspace-create-form').addEventListener('submit',onCreateWorkspace);$('join-workspace-form').addEventListener('submit',onJoinWorkspace);
  $('empty-state-create-workspace').addEventListener('click',function(){show('workspace-panel',true);$('workspace-create-name').focus()});
  $('switch-workspace-btn').addEventListener('click',openWorkspacePanel);$('workspace-panel-close').addEventListener('click',function(){show('workspace-panel',false)});
}
async function onAuth(e){
  e.preventDefault();var u=$('auth-username').value.trim(),p=$('auth-password').value,d=$('auth-display-name').value.trim();
  if(!u||!p){setError('auth-error','Enter a username and a password.');return}
  if(authMode==='register'&&!/^[A-Za-z0-9_]+$/.test(u)){setError('auth-error','Username may use only letters, digits and _ (no spaces).');return}
  if(authMode==='register'&&p.length<8){setError('auth-error','Password must be at least 8 characters.');return}
  var b={username:u,password:p};if(authMode==='register'&&d)b.display_name=d;
  var r=await api(authMode==='register'?'POST':'POST',authMode==='register'?'/api/auth/register':'/api/auth/login',b);
  if(r.status!==(authMode==='register'?201:200)){setError('auth-error',r.status===401?'Wrong username or password.':r.status===409?'That username is already taken.':errText(r,'Something went wrong. Try again.'));return}
  setToken(r.data.token);S.user=r.data.user;$('auth-password').value='';enterApp()
}
function enterApp(){show('auth-modal',false);show('app-shell',true);setText('current-user',S.user.display_name+(S.user.display_name!==S.user.username?' @'+S.user.username:''));loadWorkspaces()}
function logout(){if(typeof closeSocket==='function')closeSocket();setToken(null);S.user=null;S.ws=null;S.cur=null;S.channels=[];showAuth()}
async function loadWorkspaces(prefer){
  var r=await api('GET','/api/workspaces');S.workspaces=r.status===200&&Array.isArray(r.data.workspaces)?r.data.workspaces:[];renderWorkspaceList();
  if(!S.workspaces.length){S.ws=null;openWorkspacePanel();return}
  var slug=prefer||localStorage.getItem('huddle.workspace'),w=S.workspaces.find(function(x){return x.slug===slug})||S.workspaces[0];show('workspace-panel',false);openWorkspace(w.slug)
}
function renderWorkspaceList(){var e=$('workspace-list');e.textContent='';S.workspaces.forEach(function(w){var b=document.createElement('button');b.type='button';b.className='link';b.dataset.workspaceSlug=w.slug;b.textContent='Open '+w.name;b.onclick=function(){show('workspace-panel',false);openWorkspace(w.slug)};e.appendChild(b)})}
function openWorkspacePanel(){setText('workspace-empty-copy','You are not in a workspace yet. Create one or join one with an invitation code.');show('workspace-empty-copy',!S.workspaces.length);show('workspace-panel-close',!!S.ws);setError('workspace-create-error','');setError('join-workspace-error','');show('workspace-panel',true)}
async function openWorkspace(slug,channelId){
  var r=await api('GET','/api/workspaces/'+encodeURIComponent(slug)+'?include_archived=1');if(r.status!==200){openWorkspacePanel();return}
  S.ws=r.data.workspace;S.channels=r.data.channels||[];localStorage.setItem('huddle.workspace',slug);setText('workspace-header',S.ws.name);renderChannels();
  var id=channelId||Number(localStorage.getItem('huddle.channel')),c=S.channels.find(function(x){return x.id===id})||S.channels.find(function(x){return x.name==='general'})||S.channels[0];if(c)openChannel(c.id)
}
function slugify(n){var s=n.toLowerCase().replace(/[^a-z0-9]+/g,'-').replace(/^-+|-+$/g,'').slice(0,26);return s.length<2?'ws-'+s:s}
async function onCreateWorkspace(e){e.preventDefault();var n=$('workspace-create-name').value.trim();if(!n){setError('workspace-create-error','Enter a workspace name.');return}var input=$('workspace-create-slug').value.trim(),slug=input||slugify(n),r=await api('POST','/api/workspaces',{slug:slug,name:n});if(r.status===409&&!input)r=await api('POST','/api/workspaces',{slug:slug+'-'+Math.floor(1000+Math.random()*9000),name:n});if(r.status!==201){setError('workspace-create-error',r.status===409?'That workspace slug is already taken.':errText(r,'Could not create the workspace.'));return}$('workspace-create-name').value='';$('workspace-create-slug').value='';loadWorkspaces(r.data.workspace.slug)}
async function onJoinWorkspace(e){e.preventDefault();var code=$('join-workspace-input').value.trim();if(!code){setError('join-workspace-error','Enter an invitation code.');return}var r=await api('POST','/api/invitations/'+encodeURIComponent(code)+'/accept');if(r.status===200){$('join-workspace-input').value='';loadWorkspaces(r.data.workspace.slug);return}var w=await api('GET','/api/workspaces/'+encodeURIComponent(code));if(w.status===200&&w.data.workspace.join_mode==='open'){var c=(w.data.channels||[]).find(function(x){return x.name==='general'})||(w.data.channels||[])[0];if(c)await api('POST','/api/channels/'+c.id+'/join');$('join-workspace-input').value='';loadWorkspaces(w.data.workspace.slug);return}setError('join-workspace-error',r.status===403?'This invitation is for another user.':'Invalid or expired invitation code.')}
function renderChannels(){var e=$('channel-list');e.textContent='';S.channels.forEach(function(c){var b=document.createElement('button');b.type='button';b.className='channel-entry'+(S.cur&&S.cur.id===c.id?' active':'')+(c.is_archived?' archived':'');b.dataset.testid='channel-entry';b.dataset.channelId=c.id;b.dataset.channelName=c.name;b.textContent='#'+c.name+(c.is_private?' (private)':'')+(c.is_archived?' (archived)':'');b.onclick=function(){openChannel(c.id)};e.appendChild(b)})}
function renderHeader(){if(!S.cur)return;setText('channel-title','#'+S.cur.name);setText('channel-topic',S.cur.topic||'No topic set');$('message-input').placeholder='Message #'+S.cur.name}
function updateChannel(c){var i=S.channels.findIndex(function(x){return x.id===c.id});if(i>=0)S.channels[i]=c;else S.channels.push(c);if(S.cur&&S.cur.id===c.id){S.cur=c;renderHeader()}renderChannels()}
async function openChannel(id){var c=S.channels.find(function(x){return x.id===id});if(!c)return;S.cur=c;localStorage.setItem('huddle.channel',id);renderChannels();renderHeader();if(!c.is_private&&!c.is_dm&&!c.is_archived)await api('POST','/api/channels/'+id+'/join');if(typeof loadMessages==='function')loadMessages()}
function openCreateChannel(){$('create-channel-name').value='';$('create-channel-private').checked=false;setError('create-channel-error','');show('create-channel-modal',true);$('create-channel-name').focus()}
async function onCreateChannel(e){e.preventDefault();var raw=$('create-channel-name').value.trim(),n=raw.toLowerCase().replace(/\s+/g,'-');if(!n){setError('create-channel-error','Enter a channel name.');return}var r=await api('POST','/api/workspaces/'+encodeURIComponent(S.ws.slug)+'/channels',{name:n,is_private:$('create-channel-private').checked});if(r.status!==201){setError('create-channel-error',r.status===409?'A channel named #'+n+' already exists.':errText(r,'Could not create the channel.'));return}show('create-channel-modal',false);S.channels.push(r.data.channel);openChannel(r.data.channel.id)}
async function boot(){wireApp();var q=new URLSearchParams(location.search).get('token'),t=q||localStorage.getItem('huddle.token');if(t){setToken(t);var r=await api('GET','/api/auth/me');if(r.status===200){S.user=r.data.user;enterApp();return}else setToken(null)}showAuth()}
document.addEventListener('DOMContentLoaded',boot)
