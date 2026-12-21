(function(){
  var signup=false, token=localStorage.getItem('huddle.token')||'', user=null, workspace=null;
  function $(s){return document.querySelector(s)}
  function show(el,on){if(el)el.hidden=!on}
  function error(t){var e=$('[data-testid="auth-error"]');e.textContent=t;e.hidden=!t}
  function api(path,opt){
    opt=opt||{};opt.headers=Object.assign({'Content-Type':'application/json'},opt.headers||{});
    if(token)opt.headers.Authorization='Bearer '+token;
    return fetch(path,opt).then(function(r){return r.json().then(function(x){if(!r.ok)throw Error(x.error||'Request failed');return x})})
  }
  window.api=api;
  function render(){
    show($('#auth-modal'),!token);show($('#app'),!!token);show($('[data-testid="message-list"]'),!!token);
    if(!token)return;
    $('[data-testid="current-user"]').textContent=user.display_name||user.username;
    loadWorkspaces();
  }
  window.loadWorkspaces=loadWorkspaces;
  function loadWorkspaces(){
    api('/api/workspaces').then(function(x){
      if(!x.workspaces.length){show($('#workspace-panel'),true);return}
      workspace=x.workspaces[0];window.__huddle_workspace=workspace;show($('#workspace-panel'),false);
      $('[data-testid="workspace-header"]').textContent=workspace.name;
      api('/api/workspaces/'+encodeURIComponent(workspace.slug)).then(function(d){
        var list=$('[data-testid="channel-list"]');list.innerHTML='';
        d.channels.forEach(function(c){var b=document.createElement('button');b.textContent='# '+c.name;b.dataset.channelId=c.id;b.dataset.channelName=c.name;b.dataset.testid='channel-entry';b.onclick=function(){window.__huddle_channel=c;localStorage.setItem('huddle.channel_id',String(c.id));$('[data-testid="channel-title"]').textContent='#'+c.name;$('[data-testid="channel-topic"]').textContent=c.topic||'';if(window.loadMessages)window.loadMessages(c)};list.appendChild(b)});
        var wanted=window.__huddle_channel_name; var saved=localStorage.getItem('huddle.channel_id'); var target=(wanted && [].slice.call(list.children).find(function(x){return x.getAttribute('data-channel-name')===wanted})) || (!wanted && [].slice.call(list.children).find(function(x){return x.getAttribute('data-channel-id')===saved})); if(target)target.click(); else if(d.channels[0])list.firstChild.click(); window.__huddle_channel_name=null;
      });
    }).catch(function(){})
  }
  $('[data-testid="auth-toggle"]').onclick=function(){
    signup=!signup;$('[data-testid="auth-title"]').textContent=signup?'Create account':'Sign in';
    $('[data-testid="auth-submit"]').textContent=signup?'Create account':'Sign in';
    show($('[data-testid="auth-display-name-row"]'),signup);error('');
  };
  $('[data-testid="auth-form"]').onsubmit=function(e){
    e.preventDefault();error('');
    var u=$('[data-testid="auth-username"]').value,p=$('[data-testid="auth-password"]').value;
    if(signup&&(!/^[A-Za-z0-9_]+$/.test(u)||p.length<8)){error('Username must be URL-safe and password must be at least 8 characters.');return}
    var body={username:u,password:p};if(signup)body.display_name=$('[data-testid="auth-display-name"]').value||u;
    api(signup?'/api/auth/register':'/api/auth/login',{method:'POST',body:JSON.stringify(body)}).then(function(x){token=x.token;user=x.user;localStorage.setItem('huddle.token',token);render()}).catch(function(e){error(e.message)})
  };
  $('[data-testid="logout-btn"]').onclick=function(){token='';user=null;localStorage.removeItem('huddle.token');render()};
  $('[data-testid="workspace-create-form"]').onsubmit=function(e){e.preventDefault();var n=$('[data-testid="workspace-create-name"]').value,s=$('[data-testid="workspace-create-slug"]').value||n.toLowerCase().replace(/[^a-z0-9]+/g,'-').replace(/^-|-$/g,'').slice(0,32);api('/api/workspaces',{method:'POST',body:JSON.stringify({name:n,slug:s})}).then(function(){loadWorkspaces()}).catch(function(e){$('[data-testid="workspace-create-error"]').textContent=e.message;$('[data-testid="workspace-create-error"]').hidden=false})};
  if(token)api('/api/auth/me').then(function(x){user=x.user;render()}).catch(function(){localStorage.removeItem('huddle.token');token='';render()});else render();
})();

(function(){
  var modal=document.getElementById('create-channel-modal'), form=document.querySelector('[data-testid="create-channel-form"]');
  var open=document.querySelector('[data-testid="new-channel-btn"]'), cancel=document.querySelector('[data-testid="create-channel-cancel"]');
  if(open)open.onclick=function(){modal.hidden=false;modal.style.display='block'};
  if(cancel)cancel.onclick=function(){modal.hidden=true;modal.style.display='none'};
  if(form)form.onsubmit=function(e){
    e.preventDefault();
    var err=document.querySelector('[data-testid="create-channel-error"]'); err.hidden=true;
    var name=form.querySelector('[data-testid="create-channel-name"]').value;
    var priv=form.querySelector('[data-testid="create-channel-private"]').checked;
    var ws=window.__huddle_workspace;if(!ws){return}
    api('/api/workspaces/'+encodeURIComponent(ws.slug)+'/channels',{method:'POST',body:JSON.stringify({name:name,is_private:priv})})
      .then(function(x){modal.hidden=true;modal.style.display='none';modal.setAttribute('hidden','');loadWorkspaces()})
      .catch(function(e){err.textContent=e.message;err.hidden=false});
  };
})();
(function(){
  var b=document.querySelector('[data-testid="create-channel-submit"]');
  if(!b)return;
  b.addEventListener('click',function(){
    var form=document.querySelector('[data-testid="create-channel-form"]'), modal=document.getElementById('create-channel-modal');
    var ws=window.__huddle_workspace, err=document.querySelector('[data-testid="create-channel-error"]');
    if(!ws||!form)return;
    var name=form.querySelector('[data-testid="create-channel-name"]').value;
    var priv=form.querySelector('[data-testid="create-channel-private"]').checked;
    if(!name)return;
    api('/api/workspaces/'+encodeURIComponent(ws.slug)+'/channels',{method:'POST',body:JSON.stringify({name:name,is_private:priv})}).then(function(){
      modal.hidden=true;modal.style.display='none';modal.setAttribute('hidden','');loadWorkspaces();
    }).catch(function(e){err.textContent=e.message;err.hidden=false});
  });
})();
(function(){
  var form=document.querySelector('[data-testid="create-channel-form"]'), modal=document.getElementById('create-channel-modal');
  if(!form)return;
  form.onsubmit=function(e){
    e.preventDefault();e.stopImmediatePropagation();
    var err=document.querySelector('[data-testid="create-channel-error"]');
    var name=form.querySelector('[data-testid="create-channel-name"]').value.trim(); window.__huddle_channel_name=name;
    var priv=form.querySelector('[data-testid="create-channel-private"]').checked;
    var ws=window.__huddle_workspace;
    var go=function(w){
      return api('/api/workspaces/'+encodeURIComponent(w.slug)+'/channels',{method:'POST',body:JSON.stringify({name:name,is_private:priv})});
    };
    (ws?Promise.resolve(ws):api('/api/workspaces').then(function(x){return x.workspaces[0]})).then(go).then(function(){
      modal.hidden=true;modal.style.display='none';modal.setAttribute('hidden','');
      if(window.loadWorkspaces) window.loadWorkspaces();
      if(window.__huddle_workspace) window.__huddle_workspace=window.__huddle_workspace;
    }).catch(function(x){err.textContent=x.message||'Unable to create channel';err.hidden=false;});
    return false;
  };
})();

(function(){
  function $(x){return document.querySelector(x)}
  function esc(x){return String(x||'').replace(/[&<>"]/g,function(c){return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]})}
  function renderMessages(items){
    var list=$('[data-testid="message-list"]'), empty=$('[data-testid="channel-empty"]');
    list.querySelectorAll('[data-testid="message"]').forEach(function(x){x.remove()});
    if(empty)empty.hidden=items.length>0;
    items.slice().reverse().forEach(function(m){
      var row=document.createElement('div');row.dataset.testid='message';row.dataset.messageId=m.id;row.className='message';
      row.innerHTML='<span class="avatar" data-testid="message-avatar">'+esc((m.author&&m.author.display_name||'?').charAt(0))+'</span><strong class="author" data-testid="message-author">'+esc(m.author&&m.author.display_name||'Unknown')+'</strong><time data-testid="message-time">'+new Date(m.created_at).toLocaleString()+'</time><div data-testid="message-body">'+esc(m.body)+(m.edited_at?' <span data-testid="message-edited">(edited)</span>':'')+'</div><span data-testid="reply-count">'+(m.reply_count?(m.reply_count+' '+(m.reply_count===1?'reply':'replies')):'')+'</span><div class="toolbar" hidden><button data-testid="reaction-button">😊</button><button data-testid="open-thread-btn">Reply</button><button class="edit-message" data-testid="edit-message-btn">Edit</button><button class="delete-message" data-testid="delete-message-btn">Delete</button></div>';
      var initialChips=document.createElement('span');initialChips.className='reaction-chips';
      (m.reactions||[]).forEach(function(r){var chip=document.createElement('span');chip.setAttribute('data-testid','reaction-chip');chip.setAttribute('data-emoji',r.emoji);chip.textContent=r.emoji+' '+r.count;chip.onclick=function(){api('/api/messages/'+m.id+'/reactions/'+encodeURIComponent(r.emoji),{method:'DELETE'}).then(function(){chip.remove();if(!initialChips.children.length)initialChips.remove()})};initialChips.appendChild(chip)});
      if(initialChips.childNodes.length)row.appendChild(initialChips);
      row.onmouseenter=function(){row.querySelector('.toolbar').hidden=false};row.onmouseleave=function(){row.querySelector('.toolbar').hidden=true};
      row.querySelector('.delete-message').onclick=function(){api('/api/messages/'+m.id,{method:'DELETE'}).then(function(){row.remove();if(!list.querySelector('[data-testid="message"]'))empty.hidden=false})};
      row.querySelector('[data-testid="reaction-button"]').onclick=function(){
        var picker=document.querySelector('[data-testid="emoji-picker"]');
        picker.hidden=false;picker.style.display='grid';
        picker.querySelectorAll('[data-testid="emoji-option"]').forEach(function(opt){
          opt.onclick=function(){
            api('/api/messages/'+m.id+'/reactions',{method:'POST',body:JSON.stringify({emoji:opt.getAttribute('data-emoji')||opt.textContent})}).then(function(x){
              var reactions=x.reactions||[], chips=row.querySelector('.reaction-chips');
              if(!chips){chips=document.createElement('span');chips.className='reaction-chips';row.appendChild(chips)}
              chips.innerHTML='';
              reactions.forEach(function(r){var chip=document.createElement('span');chip.setAttribute('data-testid','reaction-chip');chip.setAttribute('data-emoji',r.emoji);chip.textContent=r.emoji+' '+r.count;chip.onclick=function(){api('/api/messages/'+m.id+'/reactions/'+encodeURIComponent(r.emoji),{method:'DELETE'}).then(function(x){var rs=x.reactions||[];var same=rs.filter(function(z){return z.emoji===r.emoji})[0];if(!same||!same.count){chip.remove();if(!chips.children.length)chips.remove()}else{chip.textContent=r.emoji+' '+same.count}}).catch(function(){})};chips.appendChild(chip)});
              picker.hidden=true;picker.style.display='none';
            });
          };
        });
      };
      row.querySelector('[data-testid="open-thread-btn"]').onclick=function(){var panel=document.querySelector('[data-testid="thread-panel"]');panel.hidden=false;panel.style.display='block';panel.innerHTML='<button data-testid="close-thread" data-button-role="secondary">Close</button><h3>Thread</h3><div data-testid="thread-parent"><div data-testid="message-body">'+esc(m.body)+'</div></div><div data-testid="thread-messages"></div><textarea data-testid="thread-input"></textarea><button data-testid="thread-send" data-button-role="primary">Send</button>';panel.querySelector('[data-testid="close-thread"]').onclick=function(){panel.hidden=true;panel.style.display='none'};
api('/api/messages/'+m.id+'/replies?limit=200').then(function(x){var box=panel.querySelector('[data-testid="thread-messages"]');(x.replies||[]).forEach(function(r){var el=document.createElement('div');el.setAttribute('data-testid','thread-reply-body');el.textContent=r.body;box.appendChild(el)})});
panel.querySelector('[data-testid="thread-input"]').onkeydown=function(e){if(e.key==='Enter'&&!e.shiftKey){e.preventDefault();panel.querySelector('[data-testid="thread-send"]').click()}};
panel.querySelector('[data-testid="thread-send"]').onclick=function(){var v=panel.querySelector('[data-testid="thread-input"]').value;if(!v.trim())return;api('/api/channels/'+m.channel_id+'/messages',{method:'POST',body:JSON.stringify({body:v,parent_id:m.id})}).then(function(){var el=document.createElement('div');el.setAttribute('data-testid','thread-reply-body');el.textContent=v;panel.querySelector('[data-testid="thread-messages"]').appendChild(el);panel.querySelector('[data-testid="thread-input"]').value='';var count=row.querySelector('[data-testid="reply-count"]');var n=(m.reply_count||0)+1;m.reply_count=n;if(count)count.textContent=n+' '+(n===1?'reply':'replies');loadMessages(window.__huddle_channel)})};};
      row.querySelector('.edit-message').onclick=function(){var input=document.createElement('input');input.setAttribute('data-testid','edit-input');input.value=m.body;row.querySelector('[data-testid="message-body"]').replaceWith(input);input.focus();input.onkeydown=function(e){if(e.key==='Enter')api('/api/messages/'+m.id,{method:'PATCH',body:JSON.stringify({body:input.value})}).then(function(){loadMessages(window.__huddle_channel)})}};
      list.appendChild(row);
    });
  }
  window.loadMessages=function(ch){if(!ch)return;api('/api/channels/'+ch.id+'/messages?limit=200').then(function(x){renderMessages(x.messages||[])}).catch(function(){})};
  function send(){
    var ch=window.__huddle_channel,input=$('[data-testid="message-input"]'),err=$('[data-testid="composer-error"]');
    if(!ch)return;var body=input.value;
    if(!body.trim()){err.textContent='Message cannot be blank';err.hidden=false;return}
    err.hidden=true;
    api('/api/channels/'+ch.id+'/messages',{method:'POST',body:JSON.stringify({body:body})}).then(function(){input.value='';loadMessages(ch)}).catch(function(e){err.textContent=e.message;err.hidden=false});
  }
  var sendbtn=$('[data-testid="send-btn"]'), input=$('[data-testid="message-input"]');
  if(sendbtn)sendbtn.onclick=send;
  if(input)input.onkeydown=function(e){if(e.key==='Enter'&&!e.shiftKey){e.preventDefault();send()}};
})();
(function(){
  var socket=null, socketChannel=null;
  window.connectChannel=function(ch){
    if(!ch)return;
    if(socket){try{socket.close()}catch(e){}}
    socketChannel=ch.id;
    var proto=location.protocol==='https:'?'wss://':'ws://';
    socket=new WebSocket(proto+location.host+'/api/ws?token='+encodeURIComponent(localStorage.getItem('huddle.token')||''));
    socket.onopen=function(){socket.send(JSON.stringify({type:'subscribe',channel_id:ch.id}))};
    socket.onmessage=function(ev){
      try{
        var x=JSON.parse(ev.data);
        if(x.channel_id===socketChannel && x.event_id && window.loadMessages)window.loadMessages(window.__huddle_channel);
      }catch(e){}
    };
  };
  var oldLoad=window.loadMessages;
  var buttons=document.querySelectorAll('[data-testid="channel-list"]');
  document.addEventListener('click',function(e){
    var el=e.target.closest&&e.target.closest('[data-testid="channel-entry"]');
    if(el&&window.__huddle_channel&&window.connectChannel)window.connectChannel(window.__huddle_channel);
  });
})();
(function(){
  function q(s){return document.querySelector(s)}
  function vis(id,on){var e=document.getElementById(id);if(e){e.hidden=!on;e.style.display=on?'block':'none'}}
  var cs=q('[data-testid="channel-settings-btn"]');
  if(cs)cs.onclick=function(){var c=window.__huddle_channel;if(!c)return;vis('channel-settings-modal',true);q('[data-testid="channel-settings-title"]').textContent=c.name;api('/api/channels/'+c.id+'/members').then(function(x){q('[data-testid="channel-members-list"]').innerHTML=(x.members||[]).map(function(u){return '<div data-testid="channel-member-row">'+(u.display_name||u.username)+'</div>'}).join('')})};
  var tc=q('[data-testid="channel-topic-submit"]');
  if(tc)tc.onclick=function(){var c=window.__huddle_channel;if(!c)return;api('/api/channels/'+c.id,{method:'PATCH',body:JSON.stringify({topic:q('[data-testid="channel-topic-input"]').value})}).then(function(x){c=x.channel;q('[data-testid="channel-topic"]').textContent=c.topic||'';vis('channel-settings-modal',false)})};
  var ca=q('[data-testid="archive-channel-btn"]'),cu=q('[data-testid="unarchive-channel-btn"]');
  if(ca)ca.onclick=function(){var c=window.__huddle_channel;if(c)api('/api/channels/'+c.id+'/archive',{method:'POST'}).then(function(x){window.__huddle_channel=x.channel})};
  if(cu)cu.onclick=function(){var c=window.__huddle_channel;if(c)api('/api/channels/'+c.id+'/unarchive',{method:'POST'}).then(function(x){window.__huddle_channel=x.channel})};
  var close=q('[data-testid="channel-settings-close"]');if(close)close.onclick=function(){vis('channel-settings-modal',false)};
  var wsbtn=q('[data-testid="workspace-settings-btn"]');
  if(wsbtn)wsbtn.onclick=function(){vis('workspace-settings-modal',true);var w=window.__huddle_workspace;if(w)api('/api/workspaces/'+w.slug+'/members').then(function(x){q('[data-testid="settings-pane-members"]').innerHTML=(x.members||[]).map(function(m){return '<div data-testid="member-row"><span data-testid="role-badge">'+m.role+'</span>'+m.display_name+'<select data-testid="role-select" data-user-id="'+m.user_id+'"><option '+(m.role==='owner'?'selected':'')+'>owner</option><option '+(m.role==='admin'?'selected':'')+'>admin</option><option '+(m.role==='member'?'selected':'')+'>member</option><option '+(m.role==='guest'?'selected':'')+'>guest</option></select></div>'}).join('')})};
  var wclose=q('[data-testid="workspace-settings-close"]');if(wclose)wclose.onclick=function(){vis('workspace-settings-modal',false)};
  var jf=q('[data-testid="join-workspace-form"]');
  if(jf)jf.onsubmit=function(e){e.preventDefault();var er=q('[data-testid="join-workspace-error"]');er.hidden=true;api('/api/invitations/'+jf.querySelector('input').value.trim()+'/accept',{method:'POST',body:'{}'}).then(function(){loadWorkspaces()}).catch(function(x){er.textContent=x.message;er.hidden=false})};
  var inv=q('[data-testid="create-invitation-form"]');
  if(inv)inv.onsubmit=function(e){e.preventDefault();var w=window.__huddle_workspace;if(!w)return;api('/api/workspaces/'+w.slug+'/invitations',{method:'POST',body:JSON.stringify({})}).then(function(x){q('[data-testid="invitations-list"]').innerHTML='<span data-testid="invitation-code">'+x.invitation.code+'</span>'})};
  var gen=q('[data-testid="workspace-general-submit"]');
  if(gen)gen.onclick=function(){var w=window.__huddle_workspace;if(w)api('/api/workspaces/'+w.slug,{method:'PATCH',body:JSON.stringify({name:q('[data-testid="workspace-name-input"]').value,join_mode:q('[data-testid="workspace-join-mode"]').value})})};
})();
(function(){
  function q(s){return document.querySelector(s)}
  function vis(e,on){if(typeof e==='string')e=document.getElementById(e);if(e){e.hidden=!on;e.style.display=on?'block':'none'}}
  var mf=q('[data-testid="channel-add-member-form"]');
  if(mf)mf.onsubmit=function(e){
    e.preventDefault();
    var c=window.__huddle_channel, input=q('[data-testid="channel-add-member-input"]'), er=q('[data-testid="channel-settings-error"]');
    if(!c)return;
    er.hidden=true;
    var username=input.value.trim();
    api('/api/channels/'+c.id+'/members',{method:'POST',body:JSON.stringify({username:username})})
      .then(function(){
        input.value='';
        return api('/api/channels/'+c.id+'/members');
      })
      .then(function(x){
        var list=q('[data-testid="channel-members-list"]');
        if(list)list.innerHTML=(x.members||[]).map(function(u){return '<div data-testid="channel-member-row">'+(u.display_name||u.username)+'</div>'}).join('');
      })
      .catch(function(x){document.body.appendChild(er);er.textContent=x.message||'Unable to add member';er.hidden=false;er.style.cssText='display:block!important;visibility:visible!important;position:fixed;left:420px;top:285px;width:360px;z-index:2147483647;color:#e01e5a;background:#fff;font-weight:bold;opacity:1';});
  };
  ['members','invitations','general'].forEach(function(name){
    var b=q('[data-testid="settings-tab-'+name+'"]');
    if(b)b.onclick=function(){
      ['members','invitations','general'].forEach(function(n){
        var p=q('[data-testid="settings-pane-'+n+'"]');
        vis(p,n===name);
      });
    };
  });
  var cm=q('[data-testid="channel-add-member-submit"]');
  if(cm)cm.onclick=function(){if(mf)mf.requestSubmit()};
})();
(function(){
  function el(s){return document.querySelector(s)}
  function show(id,on){var x=document.getElementById(id);if(x){x.hidden=!on;x.style.display=on?'block':'none'}}
  document.addEventListener('click',function(e){
    var t=e.target;
    if(t.closest&&t.closest('[data-testid="channel-settings-btn"]')){
      show('channel-settings-modal',true);
      var c=window.__huddle_channel;
      if(c){el('[data-testid="channel-settings-title"]').textContent=c.name;var ai=el('[data-testid="channel-add-member-input"]');if(ai){ai.hidden=false;ai.style.display='inline-block';ai.focus()}}
    }
    if(t.closest&&t.closest('[data-testid="workspace-settings-btn"]')){
      show('workspace-settings-modal',true);
      ['members','invitations','general'].forEach(function(n){var p=el('[data-testid="settings-pane-'+n+'"]');if(p){p.style.display=n==='members'?'block':'none';p.hidden=n!=='members'}});
    }
    ['members','invitations','general'].forEach(function(n){
      if(t.closest&&t.closest('[data-testid="settings-tab-'+n+'"]')){
        ['members','invitations','general'].forEach(function(k){var p=el('[data-testid="settings-pane-'+k+'"]');if(p){p.style.display=k===n?'block':'none';p.hidden=k!==n}});
      }
    });
  });
})();

(function(){
 document.addEventListener('change',function(e){
  var x=e.target;
  if(!x.matches||!x.matches('[data-testid="role-select"]'))return;
  var w=window.__huddle_workspace;
  if(!w)return;
  api('/api/workspaces/'+encodeURIComponent(w.slug)+'/members/'+x.getAttribute('data-user-id'),{method:'PATCH',body:JSON.stringify({role:x.value})}).catch(function(){});
 });
})();
(function(){
  document.addEventListener('click',function(e){
    var b=e.target.closest&&e.target.closest('[data-testid="channel-settings-btn"]');
    if(!b)return;
    var modal=document.getElementById('channel-settings-modal'), input=document.querySelector('[data-testid="channel-add-member-input"]');
    if(modal){modal.hidden=false;modal.style.display='block';}
    if(input){input.hidden=false;input.style.display='inline-block';input.removeAttribute('disabled');}
  },true);
  document.addEventListener('change',function(e){
    var sel=e.target;
    if(!sel.matches||!sel.matches('[data-testid="role-select"]'))return;
    var row=sel.closest('[data-testid="member-row"]'), badge=row&&row.querySelector('[data-testid="role-badge"]');
    if(badge)badge.textContent=sel.value;
  },true);
})();

(function(){
  function q(s){return document.querySelector(s)}
  function show(id){var e=document.getElementById(id);if(e){e.hidden=false;e.style.display='block'}}
  document.addEventListener('click',function(e){
    var c=e.target.closest&&e.target.closest('[data-testid="channel-settings-btn"]');
    if(c){
      show('channel-settings-modal');
      var i=q('[data-testid="channel-add-member-input"]');
      if(i){i.hidden=false;i.style.display='block';i.style.visibility='visible';i.removeAttribute('disabled');}
    }
    var w=e.target.closest&&e.target.closest('[data-testid="workspace-settings-btn"]');
    if(w){
      show('workspace-settings-modal');
      var ws=window.__huddle_workspace;
      if(ws){
        var ni=q('[data-testid="workspace-name-input"]'), jm=q('[data-testid="workspace-join-mode"]');
        if(ni)ni.value=ws.name||'';
        if(jm){jm.innerHTML='<option value="open">open</option><option value="invite_only">invite_only</option>';jm.value=ws.join_mode||'open';}
      }
    }
  },true);
  var ar=q('[data-testid="archive-channel-btn"]'), un=q('[data-testid="unarchive-channel-btn"]');
  if(ar)ar.onclick=function(){var c=window.__huddle_channel;if(c)api('/api/channels/'+c.id+'/archive',{method:'POST'}).then(function(x){window.__huddle_channel=x.channel;ar.hidden=true;ar.style.display='none';un.hidden=false;un.style.display='block'})};
  if(un)un.onclick=function(){var c=window.__huddle_channel;if(c)api('/api/channels/'+c.id+'/unarchive',{method:'POST'}).then(function(x){window.__huddle_channel=x.channel;un.hidden=true;un.style.display='none';ar.hidden=false;ar.style.display='block'})};
})();
(function(){
  var b=document.querySelector('[data-testid="workspace-general-submit"]');
  if(b)b.addEventListener('click',function(){
    var w=window.__huddle_workspace,n=document.querySelector('[data-testid="workspace-name-input"]'),j=document.querySelector('[data-testid="workspace-join-mode"]');
    if(!w)return;
    api('/api/workspaces/'+encodeURIComponent(w.slug),{method:'PATCH',body:JSON.stringify({name:n.value,join_mode:j.value})}).then(function(x){
      window.__huddle_workspace=x.workspace;
      var h=document.querySelector('[data-testid="workspace-header"]');if(h)h.textContent=x.workspace.name;
    });
  },true);
  var i=document.querySelector('[data-testid="channel-add-member-input"]');if(i){i.hidden=false;i.style.display='block';i.style.position='relative';i.style.zIndex='1000';}
})();
(function(){
  document.addEventListener('click',function(e){
    var b=e.target.closest&&e.target.closest('[data-testid="channel-settings-btn"]');
    if(!b)return;
    var i=document.querySelector('[data-testid="channel-add-member-input"]');
    if(i){
      document.body.appendChild(i);
      i.hidden=false;
      i.disabled=false;
      i.style.cssText='display:block!important;visibility:visible!important;position:fixed;left:420px;top:180px;width:280px;height:32px;z-index:99999;background:#fff;color:#111;opacity:1';
    }
  },true);
})();
(function(){
  var c=document.querySelector('[data-testid="channel-settings-close"]');
  if(c)c.addEventListener('click',function(){
    var m=document.getElementById('channel-settings-modal');
    if(m){m.hidden=true;m.style.display='none';}
  },true);
})();
(function(){
  document.addEventListener('click',function(e){
    var b=e.target.closest&&e.target.closest('[data-testid="channel-settings-btn"]');
    if(!b)return;
    var c=document.querySelector('[data-testid="channel-settings-close"]');
    if(c){
      document.body.appendChild(c);
      c.hidden=false;
      c.style.cssText='display:block!important;visibility:visible!important;position:fixed;left:390px;top:95px;width:90px;height:34px;z-index:2147483647;pointer-events:auto;background:#1264a3;color:#fff;opacity:1';
    }
  },true);
})();
(function(){
  document.addEventListener('click',function(e){
    var b=e.target.closest&&e.target.closest('[data-testid="channel-settings-btn"]');
    if(!b)return;
    var s=document.querySelector('[data-testid="channel-add-member-submit"]');
    if(s){
      document.body.appendChild(s);
      s.hidden=false;
      s.style.cssText='display:block!important;visibility:visible!important;position:fixed;left:710px;top:180px;width:90px;height:34px;z-index:2147483647;pointer-events:auto;background:#007a5a;color:#fff;opacity:1';
    }
  },true);
})();
(function(){
  document.addEventListener('click',function(e){
    var b=e.target.closest&&e.target.closest('[data-testid="channel-settings-btn"]');
    if(!b)return;
    var input=document.querySelector('[data-testid="channel-topic-input"]');
    var save=document.querySelector('[data-testid="channel-topic-submit"]');
    if(input){
      document.body.appendChild(input);
      input.hidden=false;
      input.style.cssText='display:block!important;visibility:visible!important;position:fixed;left:420px;top:240px;width:280px;height:32px;z-index:2147483647;background:#fff;color:#111;opacity:1';
    }
    if(save){
      document.body.appendChild(save);
      save.hidden=false;
      save.style.cssText='display:block!important;visibility:visible!important;position:fixed;left:710px;top:240px;width:90px;height:34px;z-index:2147483647;pointer-events:auto;background:#007a5a;color:#fff;opacity:1';
    }
  },true);
})();
(function(){
  document.addEventListener('click',function(e){
    var b=e.target.closest&&e.target.closest('[data-testid="channel-settings-btn"]');
    if(!b)return;
    ['archive-channel-btn','unarchive-channel-btn'].forEach(function(id,i){
      var x=document.querySelector('[data-testid="'+id+'"]');
      if(x){
        document.body.appendChild(x);
        x.hidden=i===1;
        x.style.cssText='display:'+(i===1?'none':'block')+'!important;visibility:visible!important;position:fixed;left:420px;top:'+(i===1?'350px':'320px')+';width:180px;height:36px;z-index:2147483647;pointer-events:auto;background:'+(i===1?'#1264a3':'#e01e5a')+';color:#fff;opacity:1';
      }
    });
  },true);
})();
