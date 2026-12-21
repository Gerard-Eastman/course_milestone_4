CREATE TABLE IF NOT EXISTS users (
 id INTEGER PRIMARY KEY AUTOINCREMENT, username TEXT UNIQUE NOT NULL, display_name TEXT NOT NULL,
 timezone TEXT NOT NULL DEFAULT 'UTC', avatar_url TEXT NOT NULL DEFAULT '', status_text TEXT NOT NULL DEFAULT '',
 status_emoji TEXT NOT NULL DEFAULT '', password_salt BLOB NOT NULL, password_hash BLOB NOT NULL
);
CREATE TABLE IF NOT EXISTS tokens (token TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id));
CREATE TABLE IF NOT EXISTS workspaces (
 id INTEGER PRIMARY KEY AUTOINCREMENT, slug TEXT UNIQUE NOT NULL, name TEXT NOT NULL, owner_id INTEGER NOT NULL,
 join_mode TEXT NOT NULL DEFAULT 'open', created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS members (
 workspace_id INTEGER NOT NULL, user_id INTEGER NOT NULL, role TEXT NOT NULL DEFAULT 'member', joined_at TEXT NOT NULL,
 PRIMARY KEY(workspace_id,user_id)
);
CREATE TABLE IF NOT EXISTS channels (
 id INTEGER PRIMARY KEY AUTOINCREMENT, workspace_id INTEGER NOT NULL, name TEXT NOT NULL, is_private INTEGER NOT NULL DEFAULT 0,
 is_dm INTEGER NOT NULL DEFAULT 0, topic TEXT NOT NULL DEFAULT '', is_archived INTEGER NOT NULL DEFAULT 0,
 created_by INTEGER NOT NULL, created_at TEXT NOT NULL, UNIQUE(workspace_id,name)
);
CREATE TABLE IF NOT EXISTS channel_members (channel_id INTEGER NOT NULL, user_id INTEGER NOT NULL, joined_at TEXT NOT NULL, PRIMARY KEY(channel_id,user_id));
CREATE TABLE IF NOT EXISTS messages (
 id INTEGER PRIMARY KEY AUTOINCREMENT, channel_id INTEGER NOT NULL, author_id INTEGER NOT NULL, body TEXT NOT NULL,
 parent_id INTEGER, event_id INTEGER, created_at TEXT NOT NULL, edited_at TEXT, deleted INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS mentions (message_id INTEGER NOT NULL,user_id INTEGER NOT NULL,PRIMARY KEY(message_id,user_id));
CREATE TABLE IF NOT EXISTS reactions (message_id INTEGER NOT NULL,user_id INTEGER NOT NULL,emoji TEXT NOT NULL,PRIMARY KEY(message_id,user_id,emoji));
CREATE TABLE IF NOT EXISTS pins (id INTEGER PRIMARY KEY AUTOINCREMENT,message_id INTEGER UNIQUE,channel_id INTEGER,pinned_by INTEGER,pinned_at TEXT);
CREATE TABLE IF NOT EXISTS read_state (user_id INTEGER NOT NULL,channel_id INTEGER NOT NULL,last_read_event_id INTEGER NOT NULL DEFAULT 0,PRIMARY KEY(user_id,channel_id));
CREATE TABLE IF NOT EXISTS invitations (code TEXT PRIMARY KEY,workspace_id INTEGER,created_by INTEGER,invited_user_id INTEGER,max_uses INTEGER,uses INTEGER DEFAULT 0,expires_at TEXT,revoked INTEGER DEFAULT 0,created_at TEXT);
CREATE TABLE IF NOT EXISTS events (seq INTEGER PRIMARY KEY AUTOINCREMENT,channel_id INTEGER,event_id INTEGER,kind TEXT,payload TEXT,UNIQUE(channel_id,event_id));
CREATE TABLE IF NOT EXISTS files (id INTEGER PRIMARY KEY AUTOINCREMENT,uploader_id INTEGER,filename TEXT,content_type TEXT,size INTEGER,data BLOB,message_id INTEGER,pos INTEGER,created_at TEXT);
CREATE TABLE IF NOT EXISTS groups_tbl (id INTEGER PRIMARY KEY AUTOINCREMENT,workspace_id INTEGER,handle TEXT,name TEXT,creator_id INTEGER,UNIQUE(workspace_id,handle));
CREATE TABLE IF NOT EXISTS group_members (group_id INTEGER,user_id INTEGER,PRIMARY KEY(group_id,user_id));

CREATE TABLE IF NOT EXISTS online_users (user_id INTEGER PRIMARY KEY, updated_at REAL);
