"""Delete activity and source records with their dependent indexed data."""

from pathlib import Path


class ActivityDeletionMixin:
    """ActivityStore deletion operations that preserve database consistency."""

    @staticmethod
    def _install_copy_cleanup(connection) -> None:
        """사본 삭제 예약과 본문 삭제를 같은 트랜잭션으로 묶는다. 외래 키에 따른 삭제도 포함한다."""
        connection.execute(
            "CREATE TABLE IF NOT EXISTS pending_copy_deletions ("
            "path TEXT PRIMARY KEY, file_identity TEXT)"
        )
        connection.execute("""
            CREATE TRIGGER IF NOT EXISTS enqueue_deleted_document_copy
            AFTER DELETE ON document_records
            WHEN OLD.stored_file_path IS NOT NULL AND OLD.stored_file_path != ''
             AND OLD.stored_file_path IS NOT OLD.original_file_path COLLATE NOCASE
            BEGIN
                INSERT OR IGNORE INTO pending_copy_deletions(path) VALUES(OLD.stored_file_path);
            END
        """)

    def retry_copy_cleanup(self, directory: Path) -> int:
        """등록된 앱 사본만 지운다. 잠긴 파일은 식별자를 보존해 같은 이름의 새 파일을 보호한다."""
        connection = self._connect()
        try:
            with connection:
                if not connection.execute("SELECT 1 FROM pending_copy_deletions LIMIT 1").fetchone():
                    return 0
                connection.execute("BEGIN IMMEDIATE")
                root = directory.resolve()
                # 재사용 중인 자료나 사용자가 원본으로 지정한 파일을 정리 대상으로 삼지 않는다.
                protected = {Path(row[0]) for row in connection.execute(
                    "SELECT stored_file_path FROM document_records WHERE stored_file_path IS NOT NULL "
                    "UNION SELECT original_file_path FROM document_records WHERE original_file_path IS NOT NULL "
                    "UNION SELECT original_file_path FROM activity_records WHERE original_file_path IS NOT NULL"
                )}
                rows = connection.execute("SELECT path, file_identity FROM pending_copy_deletions").fetchall()
                for raw, identity in rows:
                    path = Path(raw)
                    try:
                        # 업로드 사본은 관리 폴더 바로 아래에만 생성된다. 링크는 따라가지 않는다.
                        if (path.is_absolute() and path.parent == root and path not in protected
                                and path.suffix.lower() in {".pdf", ".docx"} and not path.is_symlink()):
                            stat = path.stat()
                            current = f"{stat.st_dev}:{stat.st_ino}:{stat.st_mtime_ns}:{stat.st_size}"
                            if identity is None or identity == current:
                                try:
                                    path.unlink()
                                except FileNotFoundError:
                                    pass
                                except OSError:
                                    connection.execute(
                                        "UPDATE pending_copy_deletions SET file_identity=? WHERE path=?",
                                        (current, raw),
                                    )
                                    continue
                    except FileNotFoundError:
                        pass  # 이전 실행이 파일만 지우고 종료한 경우에도 대기 행은 정리한다.
                    except OSError:
                        continue
                    connection.execute("DELETE FROM pending_copy_deletions WHERE path=?", (raw,))
                return connection.execute("SELECT COUNT(*) FROM pending_copy_deletions").fetchone()[0]
        finally:
            connection.close()

    @staticmethod
    def _validate_record_id(record_id: int, name: str) -> None:
        """Validate a positive integer database identifier."""
        if isinstance(record_id, bool) or not isinstance(record_id, int):
            raise TypeError(f"{name} must be an integer")
        if record_id < 1:
            raise ValueError(f"{name} must be positive")

    def delete_document_record(self, document_id: int) -> bool:
        """Delete a document record and its indexed chunks, not its file copy."""
        self._validate_record_id(document_id, "document_id")
        connection = self._connect()
        try:
            with connection:
                cursor = connection.execute(
                    "DELETE FROM document_records WHERE id = ?",
                    (document_id,),
                )
                return cursor.rowcount > 0
        finally:
            connection.close()

    def delete_browser_content_record(self, content_id: int) -> bool:
        """Delete one captured page body while retaining its source URL record."""
        self._validate_record_id(content_id, "content_id")
        connection = self._connect()
        try:
            with connection:
                row = connection.execute(
                    "SELECT browser_source_id FROM browser_content_records WHERE id = ?",
                    (content_id,),
                ).fetchone()
                if row is None:
                    return False
                # The body is indexed separately. Remove its search source and
                # dependent chunks/embeddings too, while retaining the URL row.
                connection.execute(
                    "DELETE FROM search_sources WHERE browser_source_id = ?",
                    (row["browser_source_id"],),
                )
                connection.execute(
                    "DELETE FROM browser_content_records WHERE id = ?",
                    (content_id,),
                )
                return True
        finally:
            connection.close()

    def delete_browser_source_record(self, browser_source_id: int) -> bool:
        """Delete a browser source and all its dependent content/index data."""
        self._validate_record_id(browser_source_id, "browser_source_id")
        connection = self._connect()
        try:
            with connection:
                cursor = connection.execute(
                    "DELETE FROM browser_source_records WHERE id = ?",
                    (browser_source_id,),
                )
                return cursor.rowcount > 0
        finally:
            connection.close()

    def delete_activity_record(self, activity_id: int) -> bool:
        """복사 항목 등 종속 행은 실제 외래 키로 지우고 남은 작업의 세션 경계를 갱신한다."""
        self._validate_record_id(activity_id, "activity_id")
        connection = self._connect()
        try:
            with connection:
                row = connection.execute(
                    "SELECT session_id FROM activity_records WHERE id = ?",
                    (activity_id,),
                ).fetchone()
                if row is None:
                    return False

                linked_browser_sources = connection.execute(
                    "SELECT source_id AS browser_source_id FROM record_browser_sources WHERE record_id=? "
                    "UNION SELECT browser_source_id FROM search_sources WHERE context_id=? "
                    "AND browser_source_id IS NOT NULL",
                    (activity_id, activity_id),
                ).fetchall()
                if linked_browser_sources:
                    source_ids = [int(item["browser_source_id"]) for item in linked_browser_sources]
                    placeholders = ",".join("?" for _ in source_ids)
                    connection.execute(
                        f"DELETE FROM browser_source_records WHERE id IN ({placeholders})",
                        source_ids,
                    )
                connection.execute(
                    "DELETE FROM activity_records WHERE id = ?",
                    (activity_id,),
                )

                session_id = row["session_id"]
                if session_id is not None:
                    remaining = connection.execute(
                        """SELECT started_at, ended_at
                        FROM activity_records WHERE session_id = ?""",
                        (session_id,),
                    ).fetchall()
                    if not remaining:
                        connection.execute(
                            "DELETE FROM sessions WHERE id = ?",
                            (session_id,),
                        )
                    else:
                        parsed_starts = [
                            (self._session_timestamp(item["started_at"]), item["started_at"])
                            for item in remaining
                        ]
                        parsed_ends = [
                            (self._session_timestamp(item["ended_at"]), item["ended_at"])
                            for item in remaining
                        ]
                        valid_starts = [item for item in parsed_starts if item[0] is not None]
                        valid_ends = [item for item in parsed_ends if item[0] is not None]
                        if valid_starts and valid_ends:
                            session_start = min(valid_starts, key=lambda item: item[0])[1]
                            session_end = max(valid_ends, key=lambda item: item[0])[1]
                        else:
                            session_start = min(item[1] for item in parsed_starts)
                            session_end = max(item[1] for item in parsed_ends)
                        connection.execute(
                            "UPDATE sessions SET started_at = ?, ended_at = ? WHERE id = ?",
                            (session_start, session_end, session_id),
                        )
                return True
        finally:
            connection.close()

    def delete_all_records(self) -> dict[str, int]:
        """Delete all collected records while preserving tables and indexes."""
        table_order = (
            "semantic_embeddings",
            "search_chunks",
            "search_sources",
            "document_chunks",
            "document_records",
            "browser_content_records",
            "browser_source_records",
            "clipboard_records",
            "activity_records",
            "sessions",
        )
        connection = self._connect()
        try:
            counts: dict[str, int] = {}
            with connection:
                for table in table_order:
                    cursor = connection.execute(f"DELETE FROM {table}")
                    counts[table] = max(0, cursor.rowcount)
            return counts
        finally:
            connection.close()
