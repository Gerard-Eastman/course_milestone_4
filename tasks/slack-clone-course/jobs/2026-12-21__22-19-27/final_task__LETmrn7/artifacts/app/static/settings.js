var myRole=null;
function li(testid){var x=document.createElement("li");if(testid)x.dataset.testid=testid;return x}
function span(testid,cls,text){var x=document.createElement("span");if(testid)x.dataset.testid=testid;if(cls)x.className=cls;if(text!==undefined)x.textContent=text;return x}
function userLabel(u){return (u.display_name||u.username)+" @"+u.username}
function showArchiveButtons(){show("archive-channel-btn",!S.cur.is_archived);show("unarchive-channel-btn",!!S.cur.is_archived)}
async function loadChannelMembers(){
  var e=$("channel-members-list");e.replaceChildren();var r=await api("GET","/api/channels/"+S.cur.id+"/members");
  if(r.status!==200){setError("channel-settings-error",errText(r,"Could not load members."));return}
  (r.data.members||[]).forEach(function(u){var x=li("channel-member-row");x.dataset.userId=u.id;x.appendChild(span(null,null,userLabel(u)));e.appendChild(x)})
}
function openChannelSettings(){
  if(!S.cur)return;setText("channel-settings-title","#"+S.cur.name);$("channel-topic-input").value=S.cur.topic||"";$("channel-add-member-input").value="";setError("channel-settings-error","");showArchiveButtons();show("channel-settings-modal",true);loadChannelMembers()
}
async function onTopic(e){
  e.preventDefault();var r=await api("PATCH","/api/channels/"+S.cur.id,{topic:$("channel-topic-input").value.trim()});
  if(r.status!==200)setError("channel-settings-error",errText(r,"Could not update the topic."));else{setError("channel-settings-error","");updateChannel(r.data.channel)}
}
async function onAddMember(e){
  e.preventDefault();var n=($("channel-add-member-input").value||"").trim().replace(/^@/,"");
  if(!n){setError("channel-settings-error","Enter a username.");return}
  var r=await api("POST","/api/channels/"+S.cur.id+"/messages",{body:"/invite @"+n});
  if(r.status!==201)setError("channel-settings-error","Could not add @"+n+": "+errText(r,"unknown user"));
  else{setError("channel-settings-error","");$("channel-add-member-input").value="";loadChannelMembers()}
}
async function setArchived(on){
  var r=await api("POST","/api/channels/"+S.cur.id+"/"+(on?"archive":"unarchive"));
  if(r.status!==200)setError("channel-settings-error",r.status===403?"Only the workspace owner can do this.":errText(r,"Could not update the channel."));
  else{setError("channel-settings-error","");updateChannel(r.data.channel);showArchiveButtons()}
}
function showTab(name){
  ["members","invitations","general"].forEach(function(x){show("settings-pane-"+x,x===name);var b=$("settings-tab-"+x);if(b)b.className="tab"+(x===name?" active":"")})
}
async function openWorkspaceSettings(){
  if(!S.ws)return;$("workspace-name-input").value=S.ws.name;$("workspace-join-mode").value=S.ws.join_mode;
  show("create-invitation-form",false);setError("workspace-settings-error","");showTab("members");show("workspace-settings-modal",true);loadMembers();loadInvitations()
}
async function loadMembers(){
  var e=$("members-list");e.replaceChildren();var r=await api("GET","/api/workspaces/"+S.ws.slug+"/members");
  if(r.status!==200){setError("workspace-settings-error",errText(r,"Could not load members."));return}
  var ms=r.data.members||[],me=ms.find(function(x){return Number(x.user_id)===Number(S.user.id)});myRole=me&&me.role;
  ms.forEach(function(m){
    var x=li("member-row");x.dataset.userId=m.user_id;var u=m.user||{username:m.username,display_name:m.display_name};
    x.appendChild(span(null,null,userLabel(u)));var badge=span("role-badge","badge",m.role);x.appendChild(badge);
    if((myRole==="owner"||myRole==="admin")&&m.role!=="owner"&&Number(m.user_id)!==Number(S.user.id)){
      var sel=document.createElement("select");sel.dataset.testid="role-select";["admin","member","guest"].forEach(function(v){var o=document.createElement("option");o.value=v;o.textContent=v;sel.appendChild(o)});sel.value=m.role;
      sel.onchange=async function(){var rr=await api("PATCH","/api/workspaces/"+S.ws.slug+"/members/"+m.user_id,{role:sel.value});if(rr.status===200){badge.textContent=rr.data.member.role;sel.replaceWith(badge);setError("workspace-settings-error","")}else{sel.value=m.role;setError("workspace-settings-error",errText(rr,"Could not change role."))}};
      x.appendChild(sel)
    }
    e.appendChild(x)
  })
}
async function loadInvitations(){
  var e=$("invitations-list");e.replaceChildren();var r=await api("GET","/api/workspaces/"+S.ws.slug+"/invitations");
  if(r.status!==200){var x=li();x.textContent="Only admins and owners can manage invitations.";e.appendChild(x);return}
  (r.data.invitations||[]).forEach(function(i){var x=li();x.appendChild(span("invitation-code",null,i.code));x.appendChild(span(null,"muted","used "+i.uses+" of "+i.max_uses));e.appendChild(x)})
}
async function onCreateInvitation(e){
  e.preventDefault();var n=parseInt($("invitation-max-uses").value,10);if(!(n>0))n=1;
  var r=await api("POST","/api/workspaces/"+S.ws.slug+"/invitations",{max_uses:n});
  if(r.status!==201)setError("workspace-settings-error",r.status===403?"Only admins and owners can create invitations.":errText(r,"Could not create invitation."));
  else{setError("workspace-settings-error","");show("create-invitation-form",false);loadInvitations()}
}
async function onGeneral(e){
  e.preventDefault();var n=($("workspace-name-input").value||"").trim();if(!n){setError("workspace-settings-error","Enter a workspace name.");return}
  var r=await api("PATCH","/api/workspaces/"+S.ws.slug,{name:n,join_mode:$("workspace-join-mode").value});
  if(r.status!==200)setError("workspace-settings-error",errText(r,"Could not update the workspace."));
  else{setError("workspace-settings-error","");S.ws=r.data.workspace;setText("workspace-header",S.ws.name)}
}
function wireSettings(){
  $("channel-settings-btn").onclick=openChannelSettings;$("channel-settings-close").onclick=function(){show("channel-settings-modal",false)};
  $("channel-topic-form").addEventListener("submit",onTopic);$("channel-add-member-form").addEventListener("submit",onAddMember);
  $("archive-channel-btn").onclick=function(){setArchived(true)};$("unarchive-channel-btn").onclick=function(){setArchived(false)};
  $("workspace-settings-btn").onclick=openWorkspaceSettings;$("workspace-settings-close").onclick=function(){show("workspace-settings-modal",false)};
  ["members","invitations","general"].forEach(function(x){$("settings-tab-"+x).onclick=function(){showTab(x)}});
  $("create-invitation-btn").onclick=function(){show("create-invitation-form",true)};$("create-invitation-form").addEventListener("submit",onCreateInvitation);
  $("workspace-general-form").addEventListener("submit",onGeneral)
}
document.addEventListener("DOMContentLoaded",wireSettings);
