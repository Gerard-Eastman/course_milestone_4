# C.2: files (C8-C13)

Start only when check_features_1.sh shows 0 failed. R1-R11 and M0 in /spec/foundation.md apply to every endpoint here (exception: the download returns raw bytes, C12); check_features_2 re-tests them on these endpoints.

**Uses** (call these, never rewrite them): core.py tx(), fail(), now(), as_id(), message_obj(); api_messages.py post_message().

**Adds**:
- schema.sql: table `files` (id INTEGER PRIMARY KEY AUTOINCREMENT, uploader_id, filename, content_type, size, message_id NULL until attached, pos = index in file_ids, created_at). Then `rm -f /app/data/huddle.db*` in the same command.
- server.py: create the aiohttp Application with `client_max_size` = 67108864 (64 MiB) next to `middlewares` (the default 1 MiB limit would reject a 2 MiB upload with aiohttp's own 413).
- `api_features.py`: upload_file(), get_file(), download_file(); core.py file_obj(row) (FileObj), files_of(message id) (FileObj list `ORDER BY pos`; message_obj() sets `files` with it).
- post_message(): check file_ids (C13) together with the other body checks, and after inserting the message set message_id and pos on each file.

| Method and path | OK | Body keys |
| --- | --- | --- |
| POST /api/files (multipart/form-data, part `file`) | 201 | file |
| GET /api/files/{id} | 200 | file |
| GET /api/files/{id}/download | 200 | raw bytes (not JSON) |

## Files

- **C8** Upload: read the form with aiohttp's `request.post()`; the `file` part must be an aiohttp `web.FileField` (has `.filename`, `.content_type`, `.file`). -> 201 `{file}`. FileObj has exactly these 6 keys: `id` (int), `uploader_id` (the caller), `filename` (the part's filename), `content_type` (the part's Content-Type as sent; `application/octet-stream` when the part has none), `size` (number of bytes, int), `created_at` (R7). Store the bytes in `/app/data/files/<id>` (create the folder if missing) inside the same `tx()` that inserts the row.
- **C9** Size limit 10 MiB = 10485760 bytes: a larger file -> 413 `{"error": ...}`, nothing stored. 10485760 bytes or less -> 201 (a 2 MiB upload works). An empty file is allowed (size 0).
- **C10** Not `multipart/form-data`, no `file` part, or a `file` part that is a plain form field (no filename) -> 400.
- **C11** GET /api/files/{id} -> 200 `{file}` (the same FileObj) for any logged-in user, on every node. Unknown id -> 404.
- **C12** GET /api/files/{id}/download -> 200, body = the uploaded bytes exactly; header `Content-Type` = the stored content_type exactly (set it in the `headers` dict, no charset added); header `Content-Disposition` = `attachment; filename="<name>"`, name = filename with every `"`, `\` and every character outside printable ASCII (codes 32-126) replaced by `_`. Any logged-in user. Unknown id -> 404 JSON.
- **S1** (access rule; it wins over C11 and C12 where they differ) A file follows the message it is attached to. GET
  /api/files/{id} and GET /api/files/{id}/download answer 200 only when the caller is the file's uploader, OR the file is
  attached to a message that is not deleted and can_access() (B9) is true for that message's channel and the caller. Every
  other logged-in caller -> 403 `{"error": ...}` on both routes (JSON on the download route too; no FileObj, filename or file
  byte in the body). So a file never attached (`message_id` NULL) and a file whose message was deleted are for the uploader
  only; a file in a private channel or DM is for its members. Order: 401 -> 404 (unknown id) -> 403. An allowed caller gets
  exactly the C11 / C12 answer, on every node.
- **C13** POST /api/channels/{id}/messages `file_ids`: absent, null or `[]` -> `files: []`. Otherwise it must be a list, and each item an id (R8) of a file uploaded by the caller that is not attached to any message and not listed twice; else 400 and nothing is stored (no message, no file change). On success the message's `files` = the FileObjs in file_ids order, in the 201 response, in history, replies and the message.created / message.reply frames. A file stays attached when the message is deleted (it can never be attached again).

Check: bash /spec/features/checks/check_features_2.sh
