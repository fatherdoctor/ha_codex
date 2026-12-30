**A new sensor shows how much disk space the Codex add-on uses.** The **Disk space used** sensor on the Codex
device reports the space the add-on keeps in its own data folder: chats, uploads, and Codex's own files, shown
in gigabytes. The program itself and files elsewhere in your Home Assistant configuration are not in the
number. The worker measures it in the background at most about once an hour, so the sensor stays unknown for
the first minutes after an update, and a worker that has not measured yet never shows 0.