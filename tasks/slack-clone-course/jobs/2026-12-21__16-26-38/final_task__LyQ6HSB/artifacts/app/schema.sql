CREATE TABLE IF NOT EXISTS users (
 id INTEGER PRIMARY KEY AUTOINCREMENT, username TEXT NOT NULL UNIQUE, display_name TEXT NOT NULL,
 timezone TEXT NOT NULL DEFAULT 'UTC', avatar_url TEXT NOT NULL DEFAULT '', status_text TEXT NOT NULL DEFAULT '',
 status_emoji TEXT NOT NULL DEFAULT '', password_salt BLOB NOT NULL, password_hash BLOB NOT NULL, created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS tokens (token TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id), created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS workspaces (
 id INTEGER PRIMARY KEY AUTOINCREMENT, slug TEXT NOT NULL UNIQUE, name TEXT NOT NULL, owner_id INTEGER NOT NULL,
 join_mode TEXT NOT NULL DEFAULT 'open', created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS members (
 workspace_id INTEGER NOT NULL REFERENCES workspaces(id), user_id INTEGER NOT NULL REFERENCES users(id),
 role TEXT NOT NULL DEFAULT 'member', joined_at TEXT NOT NULL, PRIMARY KEY(workspace_id,user_id)
);
CREATE TABLE IF NOT EXISTS channels (
 id INTEGER PRIMARY KEY AUTOINCREMENT, workspace_id INTEGER NOT NULL REFERENCES workspaces(id), name TEXT NOT NULL,
 is_private INTEGER NOT NULL DEFAULT 0, is_dm INTEGER NOT NULL DEFAULT 0, topic TEXT NOT NULL DEFAULT '',
 is_archived INTEGER NOT NULL DEFAULT 0, created_by INTEGER NOT NULL, created_at TEXT NOT NULL,
 UNIQUE(workspace_id,name)
);
CREATE TABLE IF NOT EXISTS channel_members (
 channel_id INTEGER NOT NULL REFERENCES channels(id), user_id INTEGER NOT NULL REFERENCES users(id),
 joined_at TEXT NOT NULL, PRIMARY KEY(channel_id,user_id)
);
CREATE TABLE IF NOT EXISTS messages (
 id INTEGER PRIMARY KEY AUTOINCREMENT, channel_id INTEGER NOT NULL REFERENCES channels(id), author_id INTEGER NOT NULL,
 body TEXT NOT NULL, parent_id INTEGER, event_id INTEGER, created_at TEXT NOT NULL, edited_at TEXT, deleted INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS mentions (message_id INTEGER NOT NULL, user_id INTEGER NOT NULL, PRIMARY KEY(message_id,user_id));
CREATE TABLE IF NOT EXISTS reactions (message_id INTEGER NOT NULL, user_id INTEGER NOT NULL, emoji TEXT NOT NULL, PRIMARY KEY(message_id,user_id,emoji));
CREATE TABLE IF NOT EXISTS pins (
 id INTEGER PRIMARY KEY AUTOINCREMENT, message_id INTEGER NOT NULL UNIQUE, channel_id INTEGER NOT NULL,
 pinned_by INTEGER NOT NULL, pinned_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS read_state (user_id INTEGER NOT NULL, channel_id INTEGER NOT NULL, last_read_event_id INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(user_id,channel_id));
CREATE TABLE IF NOT EXISTS invitations (
 code TEXT PRIMARY KEY, workspace_id INTEGER NOT NULL, created_by INTEGER NOT NULL, invited_user_id INTEGER,
 max_uses INTEGER NOT NULL DEFAULT 1, uses INTEGER NOT NULL DEFAULT 0, expires_at TEXT, revoked INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS events (
 seq INTEGER PRIMARY KEY AUTOINCREMENT, channel_id INTEGER NOT NULL, event_id INTEGER NOT NULL,
 kind TEXT NOT NULL, payload TEXT NOT NULL, UNIQUE(channel_id,event_id)
);
CREATE INDEX IF NOT EXISTS idx_messages_channel ON messages(channel_id,id);
CREATE INDEX IF NOT EXISTS idx_events_seq ON events(seq);
CREATE INDEX IF NOT EXISTS idx_events_channel ON events(channel_id,event_id);
;
CREATE TABLE IF NOT EXISTS files (
 id INTEGER PRIMARY KEY AUTOINCREMENT, uploader_id INTEGER NOT NULL, filename TEXT NOT NULL,
 content_type TEXT NOT NULL, size INTEGER NOT NULL, message_id INTEGER, pos INTEGER, created_at TEXT NOT NULL
);
;
CREATE TABLE IF NOT EXISTS groups (
 id INTEGER PRIMARY KEY AUTOINCREMENT, workspace_id INTEGER NOT NULL, handle TEXT NOT NULL,
 name TEXT NOT NULL, created_by INTEGER NOT NULL, created_at TEXT NOT NULL,
 UNIQUE(workspace_id,handle)
);
CREATE TABLE IF NOT EXISTS group_members (group_id INTEGER NOT NULL, user_id INTEGER NOT NULL, PRIMARY KEY(group_id,user_id));
CREATE TABLE IF NOT EXISTS presence (conn_id TEXT PRIMARY KEY, user_id INTEGER NOT NULL, node_id INTEGER NOT NULL);
