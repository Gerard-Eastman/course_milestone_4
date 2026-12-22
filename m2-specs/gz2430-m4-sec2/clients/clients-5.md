# E.5: app.css: pinned button colours, three-pane layout, Slack-like look

Start only when check_clients_4.sh shows 0 failed.

**Uses**: E.4 index.html (its classes and `data-button-role`s).

**Adds**: `/app/static/app.css` in one `cat >` command: the rules below, in table order.

- **E43** Three rules colour the role buttons, by attribute selector only, right after the plain `button` rule:
  `[data-button-role="primary"]` background-color `#007a5a`, color `#ffffff`, border `1px solid #007a5a`;
  `[data-button-role="danger"]` `#e01e5a`, `#ffffff`, border `1px solid #e01e5a`;
  `[data-button-role="secondary"]` `#1264a3`, `#ffffff`, border `1px solid #1264a3`.
  No other rule may set background, color, opacity, filter or transition on a button that has a role: no `:hover`, `:focus`,
  `:active`, `:disabled` variants for them, no container rules such as `.sidebar button`, no gradients or images. The checks
  read the computed colours at rest: exactly `rgb(0, 122, 90)`, `rgb(224, 30, 90)`, `rgb(18, 100, 163)` on `rgb(255, 255, 255)` text.
- **E45** The first rule: `[hidden]` gets `display: none !important`, so the `hidden` attribute wins over every `display` below.

| Selector | Style |
|---|---|
| `[hidden]` | display none !important |
| `*` | box-sizing border-box |
| `html, body` | margin 0; height 100% |
| `body` | font-family system-ui, sans-serif; font-size 15px; color `#1d1c1d`; background `#ffffff` |
| `button` | font inherit; cursor pointer; border `1px solid #c8c8c8`; border-radius 6px; padding 6px 12px; background `#f4f4f4`; color `#1d1c1d` |
| the 3 role rules | E43 |
| `button.link` | background none; border none; color `#1264a3`; padding 4px 0; text-decoration underline |
| `input, textarea, select` | font inherit; padding 8px; border `1px solid #bbbbbb`; border-radius 6px; width 100% |
| `label` | display block; margin 8px 0; font-weight 600 |
| `label.check` | display flex; gap 8px; align-items center. `label.check input`: width auto |
| `.error` | color `#e01e5a`; font-weight 600 |
| `.muted` | color `#616061` |
| `.row` | display flex; gap 8px; align-items center. `.row.between`: justify-content space-between |
| `.overlay` | position fixed; inset 0; background `rgba(29, 28, 29, 0.55)`; display flex; align-items center; justify-content center; z-index 50 |
| `.card` | background `#ffffff`; border-radius 10px; padding 24px; width 420px; max-height 90vh; overflow-y auto. `.card.wide`: width 560px |
| `.brand` | color `#3f0e40` |
| `#app` | display flex; height 100vh |
| `.sidebar` | width 260px; flex none; background `#3f0e40`; color `#ffffff`; display flex; flex-direction column; padding 12px 0; overflow-y auto |
| `.ws-head` | display flex; align-items center; justify-content space-between; gap 8px; padding 0 12px 8px |
| `.ws-name` | font-size 18px; font-weight 800; overflow hidden; text-overflow ellipsis; white-space nowrap |
| `.sidebar .side-link` | color `#e8d5e8`; margin 4px 12px |
| `.side-head` | display flex; align-items center; justify-content space-between; padding 12px 12px 4px; color `#cfc3cf`; font-weight 700 |
| `.channel-entry` | display block; width 100%; text-align left; background none; border none; border-radius 0; color `#e8d5e8`; padding 5px 16px |
| `.channel-entry.active` | background `#1164a3`; color `#ffffff`; font-weight 700. `.channel-entry.archived`: opacity 0.6 |
| `.side-muted` | color `#b9a8b9`; padding 4px 16px |
| `.me` | margin-top auto; display flex; align-items center; justify-content space-between; gap 8px; padding 12px. `.me button`: white-space nowrap |
| `.pane` | flex 1; min-width 0; display flex; flex-direction column |
| `.ch-head` | display flex; align-items center; justify-content space-between; padding 10px 16px; border-bottom `1px solid #dddddd` |
| `.ch-head h2` | margin 0; font-size 18px. `.ch-topic`: color `#616061`; font-size 13px |
| `.messages` | flex 1; overflow-y auto; padding 8px 0 |
| `.empty` | color `#616061`; text-align center; margin-top 80px |
| `.composer` | display flex; flex-wrap wrap; gap 8px; padding 12px 16px; border-top `1px solid #dddddd` |
| `.composer textarea` | flex 1; resize none; width auto. `.composer .error`: flex-basis 100% |
| `.message` | position relative; display flex; gap 10px; padding 6px 16px. `.message:hover`: background `#f8f8f8` |
| `.avatar` | width 36px; height 36px; flex none; border-radius 6px; color `#ffffff`; font-weight 700; display flex; align-items center; justify-content center |
| `.content` | flex 1; min-width 0. `.author`: font-weight 800; margin-right 8px |
| `.time, .edited` | color `#616061`; font-size 12px; margin-right 6px |
| `.body` | white-space pre-wrap; word-wrap break-word |
| `.reactions` | display flex; gap 6px; flex-wrap wrap; margin-top 4px |
| `.chip` | padding 1px 8px; border-radius 12px; background `#f0f0f0`; border `1px solid #dddddd`. `.chip.mine`: border-color `#1264a3` |
| `.replies` | background none; border none; color `#1264a3`; padding 2px 0; font-weight 700; font-size 13px |
| `.toolbar` | position absolute; top -10px; right 16px; display flex; gap 2px; background `#ffffff`; border `1px solid #dddddd`; border-radius 6px; padding 2px; **opacity 0** |
| `.message:hover .toolbar, .message:focus-within .toolbar` | opacity 1. Never hide the toolbar with display none or visibility hidden: automated clicks need it laid out |
| `.toolbar button` | border none; background `#ffffff`; padding 3px 8px; font-size 13px |
| `.edit textarea` | width 100% |
| `.thread` | width 380px; flex none; border-left `1px solid #dddddd`; display flex; flex-direction column |
| `.thread-head` | display flex; align-items center; justify-content space-between; padding 10px 16px; border-bottom `1px solid #dddddd` |
| `.thread-replies` | flex 1; overflow-y auto |
| `.tabs` | display flex; gap 4px; margin 12px 0; border-bottom `1px solid #dddddd` |
| `.tab` | border none; border-radius 0; background none. `.tab.active`: border-bottom `3px solid #1264a3`; font-weight 700 |
| `.list` | list-style none; padding 0. `.list li`: display flex; align-items center; justify-content space-between; gap 8px; padding 6px 0 |
| `.list select` | width auto. `.badge`: background `#eeeeee`; border-radius 10px; padding 1px 8px; font-size 12px |
| `.picker` | position fixed; z-index 60; display grid; grid-template-columns repeat(6, 40px); gap 4px; padding 8px; background `#ffffff`; border `1px solid #cccccc`; border-radius 8px |
| `.picker button` | width 40px; height 40px; padding 0; font-size 20px; background `#ffffff`; border none |

The result at 1280x900: a dark purple sidebar on the left (workspace name, channels, user + Log out at the bottom), the channel
header, messages and composer in the middle, and the thread panel on the right only while a thread is open.

Check: bash /spec/clients/checks/check_clients_5.sh

Next step, after this check shows 0 failed: E.6 UI sign-in, workspaces, channels, `cat /spec/clients/clients-6.md`. Do not skip it, whatever a harness message lists.
