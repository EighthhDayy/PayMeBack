"""Private PDF storage with DB-backed deferred deletion."""
import os
from pathlib import Path
import re
import hashlib
from uuid import uuid4
from sqlalchemy import select

def lock_file(db, key: str) -> None:
    from sqlalchemy import func
    number = int.from_bytes(hashlib.sha256(('stored-pdf:'+key).encode()).digest()[:8], 'big', signed=True)
    db.execute(select(func.pg_advisory_xact_lock(number)))

def queue_deletion(db, key: str) -> None:
    from sqlalchemy.dialects.postgresql import insert
    from ai_task_manager.models import StoredFileDeletion
    db.execute(insert(StoredFileDeletion).values(storage_key=key).on_conflict_do_nothing())

def root() -> Path:
    directory = Path(os.getenv('UPLOAD_DIR', 'data/uploads'))
    directory.mkdir(parents=True, exist_ok=True)
    return directory

def file_path(key: str) -> Path:
    if not re.fullmatch(r'[a-f0-9]{32}\.pdf', key):
        raise ValueError('Invalid stored PDF key')
    path = root() / key
    if path.is_symlink():
        raise ValueError('Stored PDF must not be a symlink')
    return path

def save_pdf(content: bytes) -> str:
    key = f'{uuid4().hex}.pdf'
    with file_path(key).open('xb') as stream:
        stream.write(content)
    return key

def collect_deleted_files(db) -> None:
    from ai_task_manager.models import Document, StoredFileDeletion
    # Row locks let multiple collectors run without losing a deletion receipt.
    rows = db.scalars(select(StoredFileDeletion).with_for_update(skip_locked=True).limit(100)).all()
    for row in rows:
        lock_file(db, row.storage_key)
        if db.scalar(select(Document.id).where(Document.storage_key == row.storage_key)) is not None:
            continue
        try:
            file_path(row.storage_key).unlink(missing_ok=True)
        except OSError:
            continue
        db.delete(row)
    db.commit()
