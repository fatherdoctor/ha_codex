"""The attachments of a chat: the files a person sends with a message, the pictures Codex makes, the records that
describe them, their daily removal and the one-time move of uploads older versions kept in the task folder.

The class holds the storage and takes what it uses from the worker as arguments: the folders, the state, the chat
store, the clock and the redactor. The task folders are the store's own look-ups (store.task_dir and store.run_dir,
the same ones TaskRecords makes). The rollout lookup, the file hash and the plain-folder check are plain functions
of task_records and start_files, and the log line is written through task_records.write_task_log with the clock and
the redactor as its inputs; each is read at the moment of the call, so a test that replaces it there reaches this
code too. The daily removal, cleanup_attachments, is a plain function of this module that takes the folders; the
cleanup loop in data_keeping.py calls it directly. The state (the tasks, the lock) stays in server.py; this module
never imports it.
"""
from __future__ import annotations

import base64
import binascii
import json
import os
import shutil
import time
import uuid
from pathlib import Path
from typing import Any, Callable

import media_files
import start_files
import task_records
import task_store
import worker_constants
from worker_constants import TASK_ID_RE, UPLOADS_PER_MESSAGE_MAX, UPLOAD_NAME_MAX_LENGTH, UUID_RE
from worker_state import WorkerPaths, WorkerState

# Built-in Codex image generation writes files under CODEX_HOME and records
# each result in the session rollout; the app server's item events do not report it.
IMAGE_GENERATION_KIND = "image_gen.generation"
IMAGE_SIGNATURES = (
    (b"\x89PNG\r\n\x1a\n", "image/png", ".png"),
    (b"\xff\xd8\xff", "image/jpeg", ".jpg"),
    (b"GIF87a", "image/gif", ".gif"),
    (b"GIF89a", "image/gif", ".gif"),
)
UPLOAD_SUFFIXES = (".png", ".jpg", ".jpeg", ".gif", ".webp")
DOCUMENT_SUFFIXES = frozenset({'.txt', '.md', '.yaml', '.yml', '.json', '.csv', '.log',
                               '.py', '.js', '.html', '.css', '.xml', '.pdf'})
# Why a generated picture is not in the reply; left_out_note turns these into the sentence a person reads.
PICTURE_TOO_LARGE = "larger than the size limit"
PICTURE_PAST_COUNT = "attachment limit reached"


def left_out_note(omitted: list[str]) -> str:
    """Say how many generated pictures a reply left out, why, and what to ask for; empty when none was left out."""
    if not omitted:
        return ""
    size = f"{worker_constants.ATTACHMENT_MAX_BYTES / (1024 * 1024):g} MB"
    reasons = (
        (PICTURE_TOO_LARGE, f"larger than {size}", "ask for a smaller picture"),
        (PICTURE_PAST_COUNT, f"over the limit of {worker_constants.ATTACHMENTS_PER_TURN_MAX} for one reply",
         "ask for the rest in a separate request"),
    )
    causes = []
    advice = []
    for reason, cause, step in reasons:
        count = omitted.count(reason)
        if count:
            subject = "it is" if len(omitted) == 1 else f"{count} {'is' if count == 1 else 'are'}"
            causes.append(f"{subject} {cause}")
            advice.append(step)
    total = "1 picture was" if len(omitted) == 1 else f"{len(omitted)} pictures were"
    steps = ", or ".join(advice)
    return f"{total} left out of this reply: {' and '.join(causes)}. {steps[:1].upper()}{steps[1:]}."


def cleanup_attachments(paths: WorkerPaths, now: float | None = None) -> int:
    """Delete attachments a person uploaded more than ATTACHMENT_KEEP_DAYS days ago; return how many.

    The age is the file's own modified time. Folders left empty are removed too, on the
    run after they were last changed by an hour or more.

    A message waiting in the queue is no exception to the age: the queue reads every file its message recorded
    before the message starts, and one whose file is gone here does not start. It keeps the message and names the
    files, so the person can attach them again (message_queue.missing_upload_names).
    """
    now_time = time.time() if now is None else now
    cutoff = now_time - worker_constants.ATTACHMENT_KEEP_DAYS * 86400
    removed = 0
    if not paths.attachments_root.is_dir():
        return 0
    for path in sorted(paths.attachments_root.rglob("*"), reverse=True):
        try:
            if path.is_symlink():
                continue
            if path.is_file() and path.stat().st_mtime < cutoff:
                path.unlink()
                removed += 1
            elif path.is_dir() and path.stat().st_mtime < now_time - worker_constants.ATTACHMENT_FOLDER_GRACE_SECONDS:
                # A folder changed in the last hour stays: a new upload's folder is empty for
                # a moment before its file is written, and a folder just emptied here is
                # removed by the next run. Fails, and is skipped, while the folder holds anything.
                path.rmdir()
        except OSError:
            continue
    if removed:
        print(f"Removed {removed} attachment(s) older than {worker_constants.ATTACHMENT_KEEP_DAYS} days.", flush=True)
    return removed


def attachment_base(
    paths: WorkerPaths, task_dir: Callable[[str], Path], task_id: str, attachment: dict[str, Any],
) -> Path:
    """Return the folder an attachment record's relative path starts from.

    task_dir is called only for a record without a store, which an older version kept in the task's folder.
    """
    if attachment.get("store") == "data":
        return paths.attachments_root / task_id
    if attachment.get("store") == "media":
        return media_files.files_root(paths.codex_workdir)
    return task_dir(task_id)


class Uploads:
    """The attachment storage of the worker: where an attachment lives, what its record says, and when it goes."""

    def __init__(
        self,
        paths: WorkerPaths,
        state: WorkerState,
        store: task_store.TaskStore,
        utc_now: Callable[[], str],
        redact: Callable[[str], str],
    ) -> None:
        """Keep the folders, the state, the store, the clock and the redactor.

        The task folders are the store's own look-ups, the same ones TaskRecords makes. The clock and the redactor
        are inputs of the log line, which this module writes through task_records.write_task_log.
        """
        self._paths = paths
        self._state = state
        self._store = store
        self.utc_now = utc_now
        self._redact = redact

    def write_task_log(self, task_id: str, stream: str, text: str) -> None:
        """Append a redacted, timestamped line to the codex.log in the task's folder."""
        task_records.write_task_log(self._store.task_dir(task_id), stream, text, clock=self.utc_now, redact=self._redact)

    def upload_dir(self, task_id: str, turn_id: str) -> Path:
        """Return the folder that holds the files a person attached to one message."""
        return self._paths.attachments_root / task_id / turn_id

    def attachment_base(self, task_id: str, attachment: dict[str, Any]) -> Path:
        """Return the folder an attachment record's relative path starts from (the plain function of this module)."""
        return attachment_base(self._paths, self._store.task_dir, task_id, attachment)

    def generated_images_dir(self, session_id: str) -> Path:
        """Codex saves built-in image generation output here by default."""
        return self._paths.codex_home / "generated_images" / session_id

    def remove_session_files(self, session_id: str) -> None:
        """Best-effort removal of the Codex session a deleted chat could resume."""
        if not session_id:
            return
        rollout = task_records.session_rollout_path(self._paths.codex_home, session_id)
        targets = [rollout] if rollout else []
        images = self.generated_images_dir(session_id)
        if UUID_RE.fullmatch(session_id) and images.is_dir():
            targets.append(images)
        for target in targets:
            try:
                if target.is_dir():
                    shutil.rmtree(target)
                else:
                    target.unlink()
            except OSError as exc:
                print(f"Could not remove session data {target}: {exc}", flush=True)

    def image_generation_items(self, session_id: str) -> list[dict[str, Any]]:
        """Return the image generation items recorded in a session rollout.

        Each `item_completed` event carries the saved path, the revised prompt and
        the inline result. Later records for the same item id replace earlier ones.
        """
        rollout = task_records.session_rollout_path(self._paths.codex_home, session_id) if session_id else None
        if rollout is None:
            return []
        items: dict[str, dict[str, Any]] = {}
        try:
            with rollout.open("r", encoding="utf-8", errors="replace") as handle:
                for line in handle:
                    if IMAGE_GENERATION_KIND not in line:
                        continue
                    try:
                        record = json.loads(line)
                    except ValueError:
                        continue
                    payload = record.get("payload") if isinstance(record, dict) else None
                    item = payload.get("item") if isinstance(payload, dict) else None
                    if not isinstance(item, dict) or item.get("kind") != IMAGE_GENERATION_KIND:
                        continue
                    item_id = item.get("id")
                    if not isinstance(item_id, str) or not item_id:
                        continue
                    result = item.get("result")
                    items[item_id] = {
                        "id": item_id,
                        "status": str(item.get("status") or ""),
                        "failure": item.get("failure"),
                        "revised_prompt": str(item.get("revisedPrompt") or item.get("revised_prompt") or ""),
                        "saved_path": str(item.get("savedPath") or item.get("saved_path") or ""),
                        "result": result if isinstance(result, str) else "",
                        "turn_id": str(payload.get("turn_id") or ""),
                    }
        except OSError as exc:
            print(f"Could not read the Codex session rollout for {session_id}: {exc}", flush=True)
        return list(items.values())

    def sniff_image(self, header: bytes) -> tuple[str, str] | None:
        """Identify supported image content from its leading bytes."""
        for signature, mime_type, suffix in IMAGE_SIGNATURES:
            if header.startswith(signature):
                return mime_type, suffix
        if header[:4] == b"RIFF" and header[8:12] == b"WEBP":
            return "image/webp", ".webp"
        return None

    def _image_generation_source(self, item: dict[str, Any], session_id: str) -> Path | bytes | None:
        """Prefer the file Codex saved; otherwise decode the inline result."""
        saved_path = item.get("saved_path") or ""
        if saved_path:
            try:
                path = Path(saved_path).resolve()
                if path.is_relative_to(self.generated_images_dir(session_id).resolve()) and path.is_file():
                    return path
            except OSError:
                pass
        result = self._inline_result(item)
        if not result or self._inline_too_long(result):
            return None
        try:
            return base64.b64decode(result, validate=True)
        except (ValueError, binascii.Error):
            return None

    def _inline_result(self, item: dict[str, Any]) -> str:
        """Return the base64 text of an item's inline result, without a data URL prefix."""
        result = str(item.get("result") or "")
        return result.split(",", 1)[-1] if result.startswith("data:") else result

    def _inline_too_long(self, result: str) -> bool:
        """Whether base64 text is certain to hold more bytes than the size limit, so it is not decoded."""
        return len(result) > worker_constants.ATTACHMENT_MAX_BYTES * 4 // 3 + 4

    def _size_and_header(self, source: Path | bytes) -> tuple[int, bytes]:
        """Return the size of a picture and the first bytes that tell its type."""
        if isinstance(source, Path):
            size = source.stat().st_size
            with source.open("rb") as handle:
                return size, handle.read(16)
        return len(source), source[:16]

    def _picture_too_large(self, source: Path | bytes | None, item: dict[str, Any]) -> bool:
        """Whether an item that was not stored is a real picture over the size limit, not unusable content."""
        if source is not None:
            size, header = self._size_and_header(source)
            return size > worker_constants.ATTACHMENT_MAX_BYTES and self.sniff_image(header) is not None
        result = self._inline_result(item)
        if not self._inline_too_long(result):
            return False
        try:
            return self.sniff_image(base64.b64decode(result[:24], validate=True)) is not None
        except (ValueError, binascii.Error):
            return False

    def _write_attachment_file(
        self, task_id: str, source: Path | bytes, turn_id: str | None = None, *, uploaded: bool = False,
        folder: Path | None = None,
    ) -> tuple[str, Path, str] | None:
        """Verify image content and copy it into folder, or into an exchange's attachment directory without one.

        Returns the attachment id, the stored path and the MIME type, or None when
        the content is empty, too large, or not a supported image.
        Failed writes attempt to remove partial files before re-raising the original error.
        """
        size, header = self._size_and_header(source)
        sniffed = self.sniff_image(header)
        if sniffed is None or size == 0 or size > worker_constants.ATTACHMENT_MAX_BYTES:
            return None
        mime_type, suffix = sniffed
        attachment_id = uuid.uuid4().hex
        if folder is not None:
            target_dir = folder
        elif uploaded and turn_id:
            target_dir = self.upload_dir(task_id, turn_id)
        else:
            run_dir = self._store.task_dir(task_id) / "turns" / turn_id if turn_id else self._store.run_dir(task_id)
            target_dir = run_dir / "attachments"
        target_dir.mkdir(parents=True, exist_ok=True)
        target = target_dir / f"{attachment_id}{suffix}"
        try:
            if isinstance(source, Path):
                shutil.copyfile(source, target)
            else:
                target.write_bytes(source)
        except OSError:
            try:
                target.unlink(missing_ok=True)
            except OSError:
                pass  # Preserve the original write failure if cleanup also fails.
            raise
        try:
            target.chmod(0o600)
        except OSError:
            pass
        return attachment_id, target, mime_type

    def attachment_record(
        self, task_id: str, attachment_id: str, target: Path, mime_type: str, *, name: str, origin: str, **extra: Any,
    ) -> dict[str, Any]:
        """Describe a stored image so the UI, API and result event can reference it."""
        store_name = None
        if target.is_relative_to(self._paths.attachments_root):
            store_name = "data"
        elif target.is_relative_to(media_files.files_root(self._paths.codex_workdir)):
            store_name = "media"
        place = {"store": store_name} if store_name else {}
        return {
            "attachment_id": attachment_id,
            "kind": "image",
            "origin": origin,
            "name": name,
            "mime_type": mime_type,
            "size": target.stat().st_size,
            "sha256": task_records.file_hash(target),
            "created_at": self.utc_now(),
            **extra,
            **place,
            "path": target.relative_to(self.attachment_base(task_id, place)).as_posix(),
            "url": f"/tasks/{task_id}/attachments/{attachment_id}",
        }

    def store_attachment(
        self, task_id: str, source: Path | bytes | None, item: dict[str, Any], before_answer: bool = False,
    ) -> dict[str, Any] | None:
        """Copy a generated image into the chat's folder in /media, or into this exchange's directory when that fails.

        The record gets a place only when the picture is known to come before the answer text.
        """
        if source is None:
            return None
        stored = None
        fallback = ""
        if start_files.is_plain_folder(self._paths.codex_workdir):
            try:
                folder = media_files.make_chat_folder(self._paths.codex_workdir, task_id)
                stored = self._write_attachment_file(task_id, source, folder=folder)
            except OSError as exc:
                fallback = str(exc) or type(exc).__name__
        else:
            fallback = f"{self._paths.codex_workdir} is missing or is not a plain folder"
        if fallback:
            stored = self._write_attachment_file(task_id, source)
        if stored is None:
            return None
        attachment_id, target, mime_type = stored
        if fallback:
            self.write_task_log(task_id, "worker", f"Stored picture {attachment_id} in the chat's folder, not in /media: {fallback}")
        return self.attachment_record(
            task_id, attachment_id, target, mime_type,
            name=f"codex-image-{attachment_id[:8]}{target.suffix}", origin="codex",
            revised_prompt=str(item.get("revised_prompt") or "")[:2000],
            generation_id=str(item.get("id") or ""),
            **({"place": "before_answer"} if before_answer else {}),
        )

    def upload_name(self, value: Any, suffix: str, *, document: bool = False) -> str:
        """Keep a user-supplied file name safe for captions, downloads and logs."""
        name = str(value or "").replace("\\", "/").rsplit("/", 1)[-1]
        name = "".join(ch for ch in name if ch.isprintable() and ch not in '"<>:|?*')
        name = " ".join(name.split())[:UPLOAD_NAME_MAX_LENGTH].strip(" .")
        if not name:
            name = "image"
        suffixes = DOCUMENT_SUFFIXES if document else UPLOAD_SUFFIXES
        if not name.lower().endswith(tuple(suffixes)):
            name += suffix
        return name

    def document_type(self, name, content):
        """Validate a passive document without executing or rendering its contents."""
        suffix = Path(str(name or '')).suffix.lower()
        if suffix not in DOCUMENT_SUFFIXES:
            raise ValueError('Upload a text, source, configuration or PDF file.')
        if suffix == '.pdf':
            if not content.startswith(b'%PDF-'):
                raise ValueError('This file is not a PDF document.')
            return 'application/pdf'
        try:
            text = content.decode('utf-8')
        except UnicodeDecodeError as exc:
            raise ValueError('Text files must use UTF-8.') from exc
        if '\x00' in text:
            raise ValueError('Binary data cannot be uploaded as a text file.')
        return 'text/plain'

    def parse_uploads(self, payload: dict[str, Any]) -> list[tuple[Any, bytes]]:
        """Validate the images attached to a message: base64 PNG, JPEG, GIF or WebP only."""
        raw = payload.get("attachments")
        if raw is None:
            return []
        if not isinstance(raw, list):
            raise ValueError("attachments must be a list")
        if len(raw) > UPLOADS_PER_MESSAGE_MAX:
            raise ValueError(f"Attach at most {UPLOADS_PER_MESSAGE_MAX} images per message.")
        too_large = f"Each attached image must be {worker_constants.UPLOAD_MAX_BYTES // (1024 * 1024)} MB or smaller."
        uploads: list[tuple[Any, bytes]] = []
        for item in raw:
            if not isinstance(item, dict) or not isinstance(item.get("data"), str):
                raise ValueError("Each attachment needs base64 image data.")
            data = item["data"]
            if data.startswith("data:"):
                data = data.split(",", 1)[-1]
            if len(data) > worker_constants.UPLOAD_MAX_BYTES * 4 // 3 + 4:
                raise ValueError(too_large)
            try:
                content = base64.b64decode(data, validate=True)
            except (ValueError, binascii.Error) as exc:
                raise ValueError("Attachment data is not valid base64.") from exc
            if not content:
                raise ValueError("An attached image is empty.")
            if len(content) > worker_constants.UPLOAD_MAX_BYTES:
                raise ValueError(too_large)
            if item.get('kind') == 'file':
                self.document_type(item.get('name'), content)
            elif self.sniff_image(content[:16]) is None:
                raise ValueError("Only PNG, JPEG, GIF, and WebP images can be attached.")
            uploads.append((item.get("name"), content))
        return uploads

    def _write_uploaded_document(self, task_id: str, turn_id: str, name: Any, content: bytes) -> tuple[str, Path, str]:
        """Save a validated document privately alongside the current exchange."""
        mime_type = self.document_type(name, content)
        attachment_id = uuid.uuid4().hex
        target_dir = self.upload_dir(task_id, turn_id)
        target_dir.mkdir(parents=True, exist_ok=True)
        target = target_dir / (attachment_id + Path(str(name)).suffix.lower())
        with target.open('xb') as handle:
            os.chmod(target, 0o600)
            handle.write(content)
        return attachment_id, target, mime_type

    def store_uploads(self, task_id: str, turn_id: str, uploads: list[tuple[Any, bytes]]) -> list[dict[str, Any]]:
        """Save the attachments belonging to this exchange."""
        stored: list[dict[str, Any]] = []
        for name, content in uploads:
            written = self._write_attachment_file(task_id, content, turn_id, uploaded=True)
            kind = 'image'
            if written is None:
                written = self._write_uploaded_document(task_id, turn_id, name, content)
                kind = 'file'
            attachment_id, target, mime_type = written
            stored.append(self.attachment_record(
                task_id, attachment_id, target, mime_type,
                name=self.upload_name(name, target.suffix, document=kind == "file"), origin="user", kind=kind,
            ))
        return stored

    def prompt_attachment_paths(self, task_id: str, turn: dict[str, Any]) -> list[Path]:
        """Return the stored files for a turn's attached images, ignoring anything outside the task directory."""
        paths: list[Path] = []
        for attachment in turn.get("prompt_attachments") or []:
            relative = str(attachment.get("path") or "") if isinstance(attachment, dict) else ""
            if not relative or Path(relative).is_absolute() or attachment.get("kind") == "file":
                continue
            base = self.attachment_base(task_id, attachment).resolve()
            path = (base / relative).resolve()
            if path.is_relative_to(base) and path.is_file():
                paths.append(path)
        return paths

    def collect_generated_images(
        self, task_id: str, session_id: str, known_ids: set[str], reported: tuple[int, int] = (0, 0),
        omitted: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        """Attach the images this exchange generated, skipping earlier turns' items.

        reported is how many pictures Codex reported in the turn, and how many of them before the answer text. The ids in
        the report and in the session file may differ, so the two lists are tied by count and order, skipped items
        included. When the counts differ, no picture gets a place.

        omitted, when given, receives the reason of each picture left out by the size or the count limit, for
        left_out_note.
        """
        if not session_id:
            return []
        omitted = [] if omitted is None else omitted
        attachments: list[dict[str, Any]] = []
        items = [item for item in self.image_generation_items(session_id) if item["id"] not in known_ids]
        reported_count, before_answer = reported
        if len(items) != reported_count:
            before_answer = 0
            self.write_task_log(task_id, "worker", f"No place known for {len(items)} picture(s)")
        for index, item in enumerate(items):
            if (item["status"] and item["status"] != "completed") or item.get("failure"):
                self.write_task_log(task_id, "worker", f"Skipped image generation {item['id']}: status={item['status'] or 'unknown'}")
                continue
            if len(attachments) >= worker_constants.ATTACHMENTS_PER_TURN_MAX:
                self.write_task_log(task_id, "worker", f"Skipped image generation {item['id']}: {PICTURE_PAST_COUNT}")
                omitted.append(PICTURE_PAST_COUNT)
                continue
            try:
                source = self._image_generation_source(item, session_id)
                attachment = self.store_attachment(task_id, source, item, index < before_answer)
                too_large = attachment is None and self._picture_too_large(source, item)
            except Exception as exc:
                self.write_task_log(task_id, "worker", f"Could not attach image generation {item['id']}: {exc}")
                continue
            if attachment is None:
                reason = PICTURE_TOO_LARGE if too_large else "no usable image content"
                self.write_task_log(task_id, "worker", f"Skipped image generation {item['id']}: {reason}")
                if too_large:
                    omitted.append(PICTURE_TOO_LARGE)
                continue
            attachments.append(attachment)
        return attachments

    def find_attachment(self, task: dict[str, Any], attachment_id: str) -> dict[str, Any] | None:
        """Return the recorded metadata for an attachment id, newest exchange first."""
        for turn in reversed(task_store.task_turns(task)):
            for attachment in [*(turn.get("prompt_attachments") or []), *(turn.get("attachments") or []), *(turn.get("verification_attachments") or [])]:
                if isinstance(attachment, dict) and attachment.get("attachment_id") == attachment_id:
                    return attachment
        return None

    def cleanup_attachments(self, now: float | None = None) -> int:
        """Delete the attachments past their age; return how many (the plain function of this module)."""
        return cleanup_attachments(self._paths, now)

    def migrate_attachments(self) -> int:
        """Move uploads that earlier versions kept under the task folder into ATTACHMENTS_ROOT.

        It runs at every start: a chat that moves out of CONFIG_ROOT at a later start (see
        migrate_task_folders) still gets its old uploads moved. A record already marked
        store "data" is skipped, so a start with nothing to move only reads the records.
        Each moved file keeps its modified time, so the daily cleanup removes the old
        ones on its first run. A record whose file is already gone is left as it is.
        """
        moved = 0
        failed = 0
        with self._state.lock:
            for task_id, task in self._state.tasks.items():
                if TASK_ID_RE.fullmatch(task_id) is None:
                    continue
                changed = False
                for turn in task.get("turns") or []:
                    for attachment in turn.get("prompt_attachments") or []:
                        relative = str(attachment.get("path") or "") if isinstance(attachment, dict) else ""
                        if attachment.get("store") == "data" or not relative or Path(relative).is_absolute():
                            continue
                        task_dir = self._store.task_dir(task_id).resolve()
                        source = (task_dir / relative).resolve()
                        if not source.is_relative_to(task_dir) or not source.is_file():
                            continue
                        target = self.upload_dir(task_id, str(turn.get("turn_id") or "legacy")) / source.name
                        try:
                            target.parent.mkdir(parents=True, exist_ok=True)
                            shutil.move(str(source), str(target))
                        except OSError as exc:
                            print(f"Could not move attachment {source.name}: {exc}", flush=True)
                            failed += 1
                            continue
                        attachment["store"] = "data"
                        attachment["path"] = target.relative_to(self._paths.attachments_root / task_id).as_posix()
                        moved += 1
                        changed = True
                if changed:
                    try:
                        task_store.atomic_json_write(self._store.task_dir(task_id) / "task.json", task)
                    except OSError as exc:
                        print(f"Could not save task {task_id} after moving attachments: {exc}", flush=True)
        if failed:
            print(f"{failed} attachment(s) did not move; the move runs again at the next start.", flush=True)
        if moved:
            print(f"Moved {moved} attachment(s) out of the task folder into {self._paths.attachments_root}.", flush=True)
        return moved
