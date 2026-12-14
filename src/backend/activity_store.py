
"""SQLite persistence for activity records."""

import json
import math
import sqlite3
import uuid
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path, PureWindowsPath
from typing import Callable
from urllib.parse import unquote

from backend.activity_deletion import ActivityDeletionMixin
from backend.privacy import PrivacyPolicy
from backend.privacy_settings import StoredPrivacySettings
from shared.activity import (
    ActiveWindow,
    ActivityRecord,
    BrowserContentRecord,
    BrowserSourceRecord,
    ClipboardRecord,
    DocumentRecord,
)
from shared.browser import BrowserPage
from shared.browser_values import is_legacy_article_viewer
from shared.document import LocalDocument
from shared.records import ContextRecord, PrimaryMaterial
from shared.search_data import (
    MAX_CHUNK_TEXT_LENGTH,
    DocumentChunk,
    SourceMetadata,
)
from shared.semantic_search import MIN_SEMANTIC_SIMILARITY, SEMANTIC_PREVIEW_LENGTH


def _activity_time_key(value: str) -> str | None:
    """시간대와 소수초를 보존한 UTC 고정 길이 키로 실제 마지막 활성 순간을 비교한다."""
    try:
        instant = datetime.fromisoformat(value)
        # 시간대가 없는 과거 기록은 기존 SQLite 날짜 함수와 같이 UTC로 해석한다.
        if instant.tzinfo is None:
            instant = instant.replace(tzinfo=timezone.utc)
        return instant.astimezone(timezone.utc).isoformat(timespec="microseconds")
    except (ValueError, OverflowError):
        # 해석 불가인 기존 값은 julianday와 같이 NULL로 정렬한다. 저장 원문은 바꾸지 않는다.
        return None


def _standalone_window_title(metadata_json: str | None, page_title: str) -> str:
    """독립 웹 자료에 색인 당시 창 제목이 남아 있으면 함께 검색한다."""
    if metadata_json:
        try:
            snapshot = json.loads(metadata_json)
        except (TypeError, ValueError):
            snapshot = None
        if isinstance(snapshot, dict) and isinstance(snapshot.get("window_title"), str):
            return snapshot["window_title"] or page_title
    return page_title


def answer_passage_key(record: ContextRecord, text: str) -> tuple[str, str]:
    """AI 후보는 같은 출처에서 공백만 달라진 전체 조각을 한 번만 사용한다."""
    # URL 경로와 본문의 대소문자는 의미가 다를 수 있어 Windows 파일 경로만 통일한다.
    if record.browser is not None:
        source = record.browser.url
    elif record.document is not None:
        source = record.document.file_path.casefold()
    else:
        source = str(record.id)
    return source, " ".join(text.split())


class ActivityStore(ActivityDeletionMixin):
    """Persist activity, clipboard, browser, and document records."""

    def __init__(self, db_path: str | Path | None = None, *, pause_new_database: bool = False) -> None:
        # 표시명 변경 후에도 기존 기록·보호 설정을 같은 DB에서 읽는다.
        self._db_path = (
            Path(db_path)
            if db_path is not None
            else Path.home() / ".contexttrace" / "activity.db"
        )
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self.initialize(pause_new_database=pause_new_database)

    def _connect(self) -> sqlite3.Connection:
        """Open a database connection with row access and foreign keys enabled."""
        connection = sqlite3.connect(self._db_path, timeout=5.0)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        return connection

    def initialize(self, *, pause_new_database: bool = False) -> None:
        """기존 원문·실제 연결을 보존하면서 세션·검색 스키마를 추가하고 파생 자료 수명을 관리한다."""
        connection = self._connect()
        try:
            with connection:
                # 열 추가와 기존 행 연결을 한 번에 커밋하고, 동시 시작한 서버의 마이그레이션을 직렬화한다.
                connection.execute("BEGIN IMMEDIATE")
                # 스키마 커밋과 최초 일시정지를 한 번에 기록한다. 설정 행이 없는 구버전도 기존 DB다.
                pause_at_creation = pause_new_database and not connection.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='activity_records'"
                ).fetchone()
                connection.execute(
                    """
                    CREATE TABLE IF NOT EXISTS activity_records (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        application TEXT NOT NULL,
                        process_name TEXT NOT NULL,
                        process_id INTEGER NOT NULL,
                        window_title TEXT NOT NULL,
                        started_at TEXT NOT NULL,
                        ended_at TEXT NOT NULL,
                        active_duration_ms INTEGER NOT NULL
                            CHECK (active_duration_ms >= 0)
                    )
                    """
                )
                connection.execute(
                    """
                    CREATE TABLE IF NOT EXISTS sessions (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        started_at TEXT NOT NULL,
                        ended_at TEXT NOT NULL,
                        created_at TEXT NOT NULL
                    )
                    """
                )

                # Add the session relationship without rebuilding or losing the
                # activity table in databases created by earlier project phases.
                activity_columns = {
                    row["name"]
                    for row in connection.execute(
                        "PRAGMA table_info(activity_records)"
                    ).fetchall()
                }
                if "original_file_path" not in activity_columns:
                    connection.execute("ALTER TABLE activity_records ADD COLUMN original_file_path TEXT")
                # 지연된 자동 추출이 수동으로 교체한 원본을 덮어쓰지 않도록 세대를 보존한다.
                if "original_revision" not in activity_columns:
                    connection.execute("ALTER TABLE activity_records ADD COLUMN original_revision INTEGER NOT NULL DEFAULT 0")
                # 실패한 본문은 삭제한다. 다시 읽기 안내에 필요한 마지막 성공 시각만 보관한다.
                connection.execute("""
                    CREATE TABLE IF NOT EXISTS document_refresh_failures (
                        record_id INTEGER PRIMARY KEY REFERENCES activity_records(id) ON DELETE CASCADE,
                        last_success_at TEXT
                    )
                """)
                if "session_id" not in activity_columns:
                    connection.execute(
                        """
                        ALTER TABLE activity_records
                        ADD COLUMN session_id INTEGER
                        REFERENCES sessions(id) ON DELETE SET NULL
                        """
                    )

                connection.execute(
                    """
                    CREATE INDEX IF NOT EXISTS idx_activity_started_at
                    ON activity_records(started_at DESC, id DESC)
                    """
                )
                connection.execute(
                    """
                    CREATE INDEX IF NOT EXISTS idx_activity_session_id
                    ON activity_records(session_id, started_at, id)
                    """
                )
                connection.execute(
                    """
                    CREATE INDEX IF NOT EXISTS idx_sessions_started_at
                    ON sessions(started_at DESC, id DESC)
                    """
                )


                connection.execute(
                    """
                    CREATE TABLE IF NOT EXISTS clipboard_records (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        activity_record_id INTEGER REFERENCES activity_records(id) ON DELETE CASCADE,
                        application TEXT NOT NULL,
                        activity_started_at TEXT NOT NULL,
                        captured_at TEXT NOT NULL,
                        content TEXT NOT NULL
                    )
                    """
                )
                clipboard_columns = {row["name"] for row in connection.execute("PRAGMA table_info(clipboard_records)")}
                if "activity_record_id" not in clipboard_columns:
                    connection.execute(
                        "ALTER TABLE clipboard_records ADD COLUMN activity_record_id INTEGER "
                        "REFERENCES activity_records(id) ON DELETE CASCADE"
                    )
                    # 과거 키가 단 하나의 작업을 가리킬 때만 연결한다. 나중에 충돌 작업이
                    # 삭제되어도 당시에 모호했던 복사 항목을 남은 작업에 다시 배정하지 않는다.
                    connection.execute("""
                        WITH unique_activities AS (
                            SELECT application, started_at, MIN(id) AS record_id
                            FROM activity_records GROUP BY application, started_at HAVING COUNT(*) = 1
                        )
                        UPDATE clipboard_records AS clip SET activity_record_id = unique_activities.record_id
                        FROM unique_activities WHERE unique_activities.application = clip.application
                            AND unique_activities.started_at = clip.activity_started_at
                    """)
                connection.execute(
                    "CREATE INDEX IF NOT EXISTS idx_clipboard_activity ON clipboard_records(activity_record_id)"
                )
                connection.execute(
                    """
                    CREATE INDEX IF NOT EXISTS idx_clipboard_captured_at
                    ON clipboard_records(captured_at DESC, id DESC)
                    """
                )

                connection.execute(
                    """
                    CREATE TABLE IF NOT EXISTS browser_source_records (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        browser TEXT NOT NULL,
                        url TEXT NOT NULL,
                        page_title TEXT NOT NULL,
                        captured_at TEXT NOT NULL,
                        recovered_from_id INTEGER,
                        url_reduced INTEGER NOT NULL DEFAULT 0
                    )
                    """
                )
                # 원본 방문 삭제 후에도 복구본을 새 방문의 근거로 쓰지 않도록 원래 번호만 남긴다.
                if not any(row["name"] == "recovered_from_id"
                           for row in connection.execute("PRAGMA table_info(browser_source_records)")):
                    connection.execute("ALTER TABLE browser_source_records ADD COLUMN recovered_from_id INTEGER")
                # 쿼리 원문·지문을 저장하지 않고, 원문 이동이 불완전한 자료라는 표시만 보존한다.
                if not any(row["name"] == "url_reduced"
                           for row in connection.execute("PRAGMA table_info(browser_source_records)")):
                    connection.execute("ALTER TABLE browser_source_records ADD COLUMN url_reduced INTEGER NOT NULL DEFAULT 0")
                connection.execute(
                    """
                    CREATE INDEX IF NOT EXISTS idx_browser_source_captured_at
                    ON browser_source_records(captured_at DESC, id DESC)
                    """
                )

                connection.execute(
                    """
                    CREATE TABLE IF NOT EXISTS browser_content_records (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        browser_source_id INTEGER NOT NULL
                            REFERENCES browser_source_records(id)
                            ON DELETE CASCADE,
                        content_text TEXT NOT NULL,
                        captured_at TEXT NOT NULL,
                        UNIQUE(browser_source_id)
                    )
                    """
                )
                connection.execute(
                    """
                    CREATE INDEX IF NOT EXISTS idx_browser_content_captured_at
                    ON browser_content_records(captured_at DESC, id DESC)
                    """
                )

                connection.execute(
                    """
                    CREATE TABLE IF NOT EXISTS document_records (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        context_id INTEGER
                            REFERENCES activity_records(id)
                            ON DELETE CASCADE,
                        file_path TEXT NOT NULL,
                        file_name TEXT NOT NULL,
                        file_type TEXT NOT NULL,
                        extracted_text TEXT NOT NULL,
                        captured_at TEXT NOT NULL
                    )
                    """
                )

                # Migrate existing databases without losing old documents.
                document_columns = {
                    row["name"]
                    for row in connection.execute(
                        "PRAGMA table_info(document_records)"
                    ).fetchall()
                }

                if "context_id" not in document_columns:
                    connection.execute(
                        """
                        ALTER TABLE document_records
                        ADD COLUMN context_id INTEGER
                        REFERENCES activity_records(id)
                        ON DELETE CASCADE
                        """
                    )

                connection.execute(
                    """
                    CREATE INDEX IF NOT EXISTS idx_document_captured_at
                    ON document_records(captured_at DESC, id DESC)
                    """
                )
                # 기존 데이터를 추측해 연결하지 않고 명시적인 연결만 새 테이블에 보존한다.
                for kind, source_table in (("browser", "browser_source_records"),
                                           ("document", "document_records")):
                    connection.execute(
                        f"CREATE TABLE IF NOT EXISTS record_{kind}_sources ("
                        "record_id INTEGER NOT NULL REFERENCES activity_records(id) ON DELETE CASCADE, "
                        f"source_id INTEGER NOT NULL UNIQUE REFERENCES {source_table}(id) "
                        "ON DELETE CASCADE, PRIMARY KEY(record_id, source_id))"
                    )
                columns = {row["name"] for row in connection.execute("PRAGMA table_info(document_records)")}
                # UUID 경로나 과거 파일명에서 사용자 원본 경로를 추정하지 않는다.
                if "original_file_path" not in columns:
                    connection.execute("ALTER TABLE document_records ADD COLUMN original_file_path TEXT")
                if "stored_file_path" not in columns:
                    connection.execute("ALTER TABLE document_records ADD COLUMN stored_file_path TEXT")
                self._install_copy_cleanup(connection)
                if connection.execute("SELECT 1 FROM record_document_sources l JOIN activity_records a ON a.id=l.record_id "
                                      "JOIN document_records d ON d.id=l.source_id WHERE a.original_file_path IS NULL "
                                      "AND d.original_file_path IS NOT NULL LIMIT 1").fetchone():
                    # 이전 버전에서 실제 연결해 둔 문서 중 가장 먼저 지정된 원본만 복원한다.
                    connection.execute("""
                        UPDATE activity_records SET original_file_path=(
                            SELECT d.original_file_path FROM record_document_sources l
                            JOIN document_records d ON d.id=l.source_id
                            WHERE l.record_id=activity_records.id AND d.original_file_path IS NOT NULL
                            ORDER BY d.id LIMIT 1
                        ) WHERE original_file_path IS NULL
                    """)
                body_columns = {row["name"] for row in connection.execute("PRAGMA table_info(browser_content_records)")}
                if "truncated" not in body_columns:
                    connection.execute("ALTER TABLE browser_content_records ADD COLUMN truncated INTEGER NOT NULL DEFAULT 0")
                conflict = connection.execute(
                    "SELECT 1 FROM record_document_sources l JOIN document_records d ON d.id=l.source_id "
                    "WHERE d.context_id IS NOT NULL AND d.context_id != l.record_id LIMIT 1").fetchone()
                if conflict:
                    raise ValueError("Conflicting persisted document links")
                connection.execute("UPDATE document_records SET context_id=(SELECT record_id FROM "
                    "record_document_sources WHERE source_id=document_records.id) WHERE context_id IS NULL")
                connection.execute("INSERT OR IGNORE INTO record_document_sources SELECT context_id,id "
                    "FROM document_records WHERE context_id IS NOT NULL")
                # 설정만 한 행에 저장하며 기존 작업·출처 행에는 손대지 않는다.
                connection.execute(
                    "CREATE TABLE IF NOT EXISTS privacy_settings ("
                    "singleton INTEGER PRIMARY KEY CHECK(singleton = 1), payload TEXT NOT NULL)"
                )
                if pause_at_creation:
                    defaults = StoredPrivacySettings(paused=True, blocked_processes=[], clipboard_enabled=False)
                    connection.execute("INSERT OR IGNORE INTO privacy_settings(singleton,payload) VALUES (1,?)",
                                       (defaults.model_dump_json(),))

                connection.execute(
                    """
                    CREATE INDEX IF NOT EXISTS idx_document_context_id
                    ON document_records(context_id)
                    """
                )

                connection.execute(
                    """
                    CREATE TABLE IF NOT EXISTS document_chunks (
                        id TEXT PRIMARY KEY,
                        document_id INTEGER NOT NULL
                            REFERENCES document_records(id)
                            ON DELETE CASCADE,
                        context_id INTEGER NOT NULL
                            REFERENCES activity_records(id)
                            ON DELETE CASCADE,
                        chunk_index INTEGER NOT NULL
                            CHECK (chunk_index >= 0),
                        text TEXT NOT NULL,
                        semantic_data_id TEXT,
                        UNIQUE(document_id, chunk_index)
                    )
                    """
                )

                connection.execute(
                    """
                    CREATE INDEX IF NOT EXISTS idx_document_chunks_context
                    ON document_chunks(context_id, chunk_index)
                    """
                )

                connection.execute(
                    """
                    CREATE TABLE IF NOT EXISTS search_sources (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,

                        source_kind TEXT NOT NULL
                            CHECK (source_kind IN ('web', 'document')),

                        document_id INTEGER
                            REFERENCES document_records(id)
                            ON DELETE CASCADE,

                        browser_source_id INTEGER
                            REFERENCES browser_source_records(id)
                            ON DELETE CASCADE,

                        context_id INTEGER
                            REFERENCES activity_records(id)
                            ON DELETE CASCADE,

                        captured_at TEXT NOT NULL,

                        content_truncated INTEGER NOT NULL DEFAULT 0
                            CHECK (content_truncated IN (0, 1)),

                        metadata_json TEXT NOT NULL DEFAULT '{}',

                        CHECK (
                            (
                                source_kind = 'document'
                                AND document_id IS NOT NULL
                                AND browser_source_id IS NULL
                            )
                            OR
                            (
                                source_kind = 'web'
                                AND browser_source_id IS NOT NULL
                                AND document_id IS NULL
                            )
                        ),

                        UNIQUE(document_id),
                        UNIQUE(browser_source_id)
                    )
                    """
                )

                connection.execute(
                    """
                    CREATE INDEX IF NOT EXISTS idx_search_sources_context
                    ON search_sources(context_id, captured_at DESC)
                    """
                )

                connection.execute(
                    """
                    CREATE INDEX IF NOT EXISTS idx_search_sources_kind
                    ON search_sources(source_kind, captured_at DESC)
                    """
                )

                chunk_columns = {row["name"] for row in connection.execute("PRAGMA table_info(search_chunks)")}
                if chunk_columns and "search_source_id" not in chunk_columns:
                    if "record_id" not in chunk_columns:
                        raise ValueError("Unknown search_chunks schema")
                    connection.execute("ALTER TABLE search_chunks RENAME TO legacy_search_chunks_v1")
                connection.execute(
                    """
                    CREATE TABLE IF NOT EXISTS search_chunks (
                        id TEXT PRIMARY KEY,

                        search_source_id INTEGER NOT NULL
                            REFERENCES search_sources(id)
                            ON DELETE CASCADE,

                        chunk_index INTEGER NOT NULL
                            CHECK (chunk_index >= 0),

                        text TEXT NOT NULL,

                        semantic_data_id TEXT,

                        UNIQUE(search_source_id, chunk_index)
                    )
                    """
                )

                connection.execute(
                    """
                    CREATE INDEX IF NOT EXISTS idx_search_chunks_source
                    ON search_chunks(search_source_id, chunk_index)
                    """
                )
                connection.execute(
                    """
                    CREATE TABLE IF NOT EXISTS semantic_embeddings (
                        semantic_data_id TEXT PRIMARY KEY,

                        chunk_id TEXT NOT NULL UNIQUE
                            REFERENCES search_chunks(id)
                            ON DELETE CASCADE,

                        model_name TEXT NOT NULL,

                        dimension INTEGER NOT NULL
                            CHECK (dimension > 0),

                        vector_json TEXT NOT NULL
                    )
                    """
                )
                connection.execute(
                    """
                    CREATE INDEX IF NOT EXISTS idx_semantic_embeddings_model
                    ON semantic_embeddings(model_name, dimension)
                    """
                )
                conflict = connection.execute(
                    "SELECT 1 FROM record_browser_sources l JOIN search_sources ss ON ss.browser_source_id=l.source_id "
                    "WHERE ss.context_id IS NOT NULL AND ss.context_id!=l.record_id LIMIT 1").fetchone()
                if conflict:
                    raise ValueError("Conflicting persisted browser links")
                connection.execute("INSERT OR IGNORE INTO record_browser_sources SELECT context_id,browser_source_id "
                    "FROM search_sources WHERE context_id IS NOT NULL AND browser_source_id IS NOT NULL")
                for name, table, columns, predicate in (
                    ("web_index_stale", "browser_content_records", "content_text,captured_at,truncated", "browser_source_id=NEW.browser_source_id"),
                    ("document_index_stale", "document_records", "extracted_text,file_path,captured_at,context_id", "document_id=NEW.id"),
                    ("privacy_index_stale", "privacy_settings", "payload", "1=1"),
                ):
                    connection.execute(f"CREATE TRIGGER IF NOT EXISTS {name} AFTER UPDATE OF {columns} "
                        f"ON {table} BEGIN DELETE FROM search_sources WHERE {predicate}; END")
        finally:
            connection.close()

    def load_privacy_settings(self) -> StoredPrivacySettings | None:
        """저장 행 없음과 잘못된 저장 값을 구분하여 복원 실패를 호출자에게 알린다."""
        connection = self._connect()
        try:
            row = connection.execute(
                "SELECT payload FROM privacy_settings WHERE singleton = 1"
            ).fetchone()
            return StoredPrivacySettings.model_validate_json(row["payload"]) if row else None
        finally:
            connection.close()

    def restore_recorded_files(
        self, policy: PrivacyPolicy, resolve: Callable[[str, str, PrivacyPolicy], str | None],
    ) -> None:
        """저장된 제목의 경로만 검증하고, 수동 편집 이력이 없는 빈 원본에 한해 복원한다."""
        if policy.collection_paused:
            return
        connection = self._connect()
        try:
            rows = connection.execute(r"""
                SELECT id, application, process_name, window_title FROM activity_records
                WHERE original_file_path IS NULL AND original_revision = 0
                    AND (instr(window_title, ':\') > 0 OR instr(window_title, ':/') > 0)
            """).fetchall()
            # 여러 번 방문한 동일 프로젝트는 경로 존재 여부를 한 번만 확인한다.
            paths = {}
            updates = []
            for row in rows:
                if policy.is_blocked(row["application"], row["process_name"]):
                    continue
                key = (row["process_name"], row["window_title"])
                if key not in paths:
                    paths[key] = resolve(*key, policy)
                if paths[key]:
                    updates.append((paths[key], row["id"]))
            if updates:
                with connection:
                    connection.executemany("""
                        UPDATE activity_records SET original_file_path = ?
                        WHERE id = ? AND original_file_path IS NULL AND original_revision = 0
                    """, updates)
        finally:
            connection.close()

    def fill_original_file(self, record_id: int, path: str) -> bool:
        """늦게 확인된 경로는 빈 작업에만 채워 수동 수정과 경쟁하지 않는다."""
        connection = self._connect()
        try:
            with connection:
                return connection.execute(
                    "UPDATE activity_records SET original_file_path=? WHERE id=? AND original_file_path IS NULL",
                    (path, record_id),
                ).rowcount == 1
        finally:
            connection.close()

    def capture_revision(self, record_id, path):
        """최초 수동 연결의 빈 경로까지 포함해 갱신을 시작한 원본의 세대 번호를 준다."""
        connection = self._connect()
        try:
            row = connection.execute("SELECT original_revision FROM activity_records "
                                     "WHERE id=? AND original_file_path IS ?", (record_id, path)).fetchone()
            return row[0] if row else None
        finally:
            connection.close()

    def document_refresh_status(self, record_id: int) -> dict:
        """정상 응답의 기존 계약은 유지하고, 갱신 실패 때만 추가 상태를 제공한다."""
        connection = self._connect()
        try:
            row = connection.execute("SELECT last_success_at FROM document_refresh_failures WHERE record_id=?",
                                     (record_id,)).fetchone()
            return {"document_refresh_failed": True, "document_last_success_at": row[0]} if row else {}
        finally:
            connection.close()

    def refresh_document(self, record_id, path, revision, text, captured_at, *, manual_failure=False):
        """같은 세대의 원본만 갱신한다. 실패 시 검색 조각과 벡터도 외래 키로 함께 지운다."""
        connection = self._connect()
        try:
            with connection:
                connection.execute("BEGIN IMMEDIATE")
                current = connection.execute(
                    "SELECT 1 FROM activity_records WHERE id=? AND original_file_path=? AND original_revision=?",
                    (record_id, path, revision),
                ).fetchone()
                if not current:
                    return []
                rows = connection.execute(
                    "SELECT id, extracted_text, stored_file_path, captured_at FROM document_records "
                    "WHERE context_id=? AND original_file_path=? ORDER BY id DESC", (record_id, path),
                ).fetchall()
                copies = [r["stored_file_path"] for r in rows if r["stored_file_path"]
                          and PureWindowsPath(r["stored_file_path"]) != PureWindowsPath(path)]
                if text is None:
                    # 재시도 실패가 반복되더라도 마지막으로 성공한 시각은 잃지 않는다.
                    connection.execute("""
                        INSERT INTO document_refresh_failures(record_id, last_success_at) VALUES(?,?)
                        ON CONFLICT(record_id) DO UPDATE
                        SET last_success_at=COALESCE(excluded.last_success_at, last_success_at)
                    """, (record_id, rows[0]["captured_at"] if rows else None))
                    if manual_failure:
                        # 재선택 전 시작한 자동 추출이 무효화한 본문을 뒤늦게 되살리지 못하게 한다.
                        connection.execute("UPDATE activity_records SET original_revision=original_revision+1 "
                                           "WHERE id=?", (record_id,))
                else:
                    connection.execute("DELETE FROM document_refresh_failures WHERE record_id=?", (record_id,))
                if len(rows) == 1 and rows[0]["extracted_text"] == text:
                    return []
                connection.executemany("DELETE FROM document_records WHERE id=?", [(row["id"],) for row in rows])
                if text is None:
                    return copies
                source = PureWindowsPath(path)
                cursor = connection.execute(
                    "INSERT INTO document_records(context_id,file_path,original_file_path,file_name,file_type,"
                    "extracted_text,captured_at) VALUES(?,?,?,?,?,?,?)",
                    (record_id, path, path, source.name, source.suffix.lower(), text, captured_at),
                )
                connection.execute("INSERT INTO record_document_sources VALUES(?,?)", (record_id, cursor.lastrowid))
                return copies
        finally:
            connection.close()

    def replace_original(self, record_id, previous, path, text=None, captured_at=None, *, revision=None):
        """원본 포인터·본문 교체와 이전 근거 삭제를 한 번에 커밋한다."""
        connection = self._connect()
        try:
            with connection:
                cursor = connection.execute(
                    "UPDATE activity_records SET original_file_path=?, original_revision=original_revision+1 "
                    "WHERE id=? AND original_file_path IS ? AND (? IS NULL OR original_revision=?)",
                    (path, record_id, previous, revision, revision),
                )
                if not cursor.rowcount:
                    raise ValueError("Original changed")
                connection.execute("DELETE FROM document_refresh_failures WHERE record_id=?", (record_id,))
                old = connection.execute(
                    "SELECT id, original_file_path, stored_file_path FROM document_records WHERE context_id=? "
                    "AND original_file_path IS NOT NULL ORDER BY id", (record_id,),
                ).fetchall()
                originals = {PureWindowsPath(p) for p in (previous, path) if p}
                obsolete = [r for r in old if PureWindowsPath(r["original_file_path"]) in originals]
                # 과거 경로만 바꾸던 버전에서 유일한 본문이 옛 경로를 가진 경우도 교체한다.
                if previous and len(old) == 1 and not obsolete:
                    obsolete = old
                connection.executemany("DELETE FROM document_records WHERE id=?", [(r["id"],) for r in obsolete])
                document_id = None
                if text is not None:
                    source = PureWindowsPath(path)
                    cursor = connection.execute(
                        "INSERT INTO document_records(context_id,file_path,original_file_path,file_name,"
                        "file_type,extracted_text,captured_at) VALUES(?,?,?,?,?,?,?)",
                        (record_id, path, path, source.name, source.suffix.lower(), text, captured_at),
                    )
                    document_id = cursor.lastrowid
                    connection.execute("INSERT INTO record_document_sources VALUES(?,?)", (record_id, document_id))
                copies = [r["stored_file_path"] for r in obsolete if r["stored_file_path"]
                          and PureWindowsPath(r["stored_file_path"]) != PureWindowsPath(path)]
                return document_id, copies
        finally:
            connection.close()

    def unique_document_activity(self, path: str, suffix: str) -> int | None:
        """허용된 문서 뷰어가 전체 경로를 표시한 기록이 한 개일 때만 연결한다."""
        viewers = (("winword.exe", "Word") if suffix == ".docx" else
                   ("acrord32.exe", "Adobe Acrobat Reader"))
        connection = self._connect()
        try:
            rows = connection.execute(
                "SELECT id FROM activity_records WHERE process_name = ? COLLATE NOCASE "
                "AND window_title COLLATE NOCASE IN (?, ?) LIMIT 2",
                (viewers[0], path, f"{path} - {viewers[1]}")).fetchall()
            return rows[0]["id"] if len(rows) == 1 else None
        finally:
            connection.close()

    def get_document_record(self, source_id: int) -> DocumentRecord | None:
        """최근 목록 제한과 무관하게 실제 문서 한 개를 읽는다."""
        connection = self._connect()
        try:
            row = connection.execute("SELECT * FROM document_records WHERE id=?", (source_id,)).fetchone()
        finally:
            connection.close()
        return DocumentRecord(**{name: row[name] for name in DocumentRecord.__dataclass_fields__}) if row else None

    def browser_content_truncated(self, source_id: int) -> bool:
        """수집 단계에서 전달된 잘림 상태를 검색·본문 조회까지 유지한다."""
        connection = self._connect()
        try:
            row = connection.execute("SELECT truncated FROM browser_content_records WHERE browser_source_id=?",
                                     (source_id,)).fetchone()
            return bool(row[0]) if row else False
        finally:
            connection.close()

    def pending_index_materials(self, model_name: str) -> list[tuple[str, int, int | None]]:
        """존재하는 원본 중 검색 출처나 모델 벡터가 빠진 항목의 ID만 조회한다."""
        connection = self._connect()
        try:
            result = []
            for kind, source_table, id_column in (
                ("web", "browser_source_records", "browser_source_id"),
                ("document", "document_records", "document_id"),
            ):
                if kind == "web":
                    relation = ("JOIN browser_content_records body ON body.browser_source_id=r.id "
                                "LEFT JOIN record_browser_sources link ON link.source_id=r.id")
                    context = "COALESCE(link.record_id,ss.context_id)"
                    condition = "1=1"
                else:
                    relation, context, condition = "", "r.context_id", "r.context_id IS NOT NULL"
                rows = connection.execute(
                    f"SELECT r.id,{context} AS context_id,COUNT(c.id) AS total,COUNT(e.chunk_id) AS vectors "
                    f"FROM {source_table} r {relation} "
                    f"LEFT JOIN search_sources ss ON ss.{id_column}=r.id "
                    "LEFT JOIN search_chunks c ON c.search_source_id=ss.id "
                    "LEFT JOIN semantic_embeddings e ON e.chunk_id=c.id AND e.model_name=? "
                    f"WHERE {condition} GROUP BY r.id HAVING total=0 OR total!=vectors",
                    (model_name,),
                ).fetchall()
                result.extend((kind, row["id"], row["context_id"]) for row in rows)
            return result
        finally:
            connection.close()

    def has_indexed_body(self, model_name: str) -> bool:
        """질문에 사용할 모델로 색인한 본문이 하나라도 있는지 확인한다."""
        connection = self._connect()
        try:
            return connection.execute(
                "SELECT 1 FROM semantic_embeddings WHERE model_name = ? AND dimension = 384 LIMIT 1",
                (model_name,),
            ).fetchone() is not None
        finally:
            connection.close()

    def get_answer_passages(self, chunk_ids: list[str]) -> dict[str, DocumentChunk]:
        """답변 후보의 본문, 작업 연결, 출처를 한 시점에 읽어 생성 전후를 비교한다."""
        if not chunk_ids:
            return {}
        # 긴 모델 호출 동안 쓰기를 막지 않고, 각 검증은 하나의 SELECT로 처리한다.
        marks = ",".join("?" for _ in chunk_ids)
        connection = self._connect()
        try:
            rows = connection.execute(
                "SELECT c.id,c.text,c.chunk_index,c.semantic_data_id,ss.context_id,ss.metadata_json, "
                "CASE WHEN d.original_file_path IS NULL THEN d.file_name END AS upload_name "
                "FROM search_chunks c JOIN search_sources ss ON c.search_source_id=ss.id "
                "LEFT JOIN document_records d ON d.id=ss.document_id "
                f"WHERE c.id IN ({marks})", chunk_ids,
            ).fetchall()
        finally:
            connection.close()
        passages = {}
        for row in rows:
            try:
                raw = json.loads(row["metadata_json"])
                if not isinstance(raw, dict):
                    continue
                browser = BrowserPage(**raw["browser"]) if raw.get("browser") else None
                document = LocalDocument(**raw["document"]) if raw.get("document") else None
                metadata = SourceMetadata(**{**raw, "browser": browser, "document": document})
            except (ValueError, TypeError):
                # 손상된 출처는 누락된 근거와 마찬가지로 답변에 사용할 수 없다.
                continue
            passages[row["id"]] = DocumentChunk(
                id=row["id"], context_id=str(row["context_id"]) if row["context_id"] is not None else None,
                chunk_index=row["chunk_index"], text=row["text"], source=metadata,
                semantic_data_id=row["semantic_data_id"], citation_title=row["upload_name"],
            )
        return passages

    def get_chunk_provenance(self, chunk_id: str):
        """근거가 가진 실제 작업 연결과 확보 당시 메타데이터를 함께 반환한다."""
        passage = self.get_answer_passages([chunk_id]).get(chunk_id)
        return (passage.context_id, passage.source) if passage else None

    def update_privacy_settings(
        self, changes: dict, defaults: StoredPrivacySettings,
    ) -> StoredPrivacySettings:
        """최신 저장 상태에 요청 필드만 원자적으로 적용하고 커밋된 전체 설정을 반환한다."""
        connection = self._connect()
        try:
            with connection:
                # 읽기 전에 쓰기 잠금을 잡아 다른 필드의 동시 갱신을 덮어쓰지 않는다.
                connection.execute("BEGIN IMMEDIATE")
                row = connection.execute(
                    "SELECT payload FROM privacy_settings WHERE singleton = 1"
                ).fetchone()
                current = (StoredPrivacySettings.model_validate_json(row["payload"])
                           if row else defaults)
                updated = StoredPrivacySettings.model_validate({**current.model_dump(), **changes})
                connection.execute(
                    "INSERT INTO privacy_settings(singleton, payload) VALUES (1, ?) "
                    "ON CONFLICT(singleton) DO UPDATE SET payload = excluded.payload",
                    (updated.model_dump_json(),),
                )
            return updated
        finally:
            connection.close()

    def save_search_source_and_chunks(
        self,
        source_kind: str,
        captured_at: str,
        chunks: list[str],
        document_id: int | None = None,
        browser_source_id: int | None = None,
        context_id: int | None = None,
        content_truncated: bool = False,
        metadata: dict[str, object] | None = None,
    ) -> tuple[int, list[str]]:
        """Save a common search source and its chunks atomically."""

        if source_kind not in {"web", "document"}:
            raise ValueError("source_kind must be 'web' or 'document'")

        if not captured_at.strip():
            raise ValueError("captured_at must not be empty")

        if source_kind == "document":
            if document_id is None or browser_source_id is not None:
                raise ValueError(
                    "document source requires only document_id"
                )

        if source_kind == "web":
            if browser_source_id is None or document_id is not None:
                raise ValueError(
                    "web source requires only browser_source_id"
                )

        for value, name in (
            (document_id, "document_id"),
            (browser_source_id, "browser_source_id"),
            (context_id, "context_id"),
        ):
            if value is not None:
                if isinstance(value, bool) or not isinstance(value, int):
                    raise TypeError(f"{name} must be an integer")
                if value < 1:
                    raise ValueError(f"{name} must be positive")

        if not isinstance(chunks, list):
            raise TypeError("chunks must be a list")

        for chunk in chunks:
            if not isinstance(chunk, str):
                raise TypeError("every chunk must be a string")

            if not chunk.strip():
                raise ValueError("chunks must not contain empty text")

            if len(chunk) > MAX_CHUNK_TEXT_LENGTH:
                raise ValueError(
                    f"chunk text must not exceed "
                    f"{MAX_CHUNK_TEXT_LENGTH} characters"
                )

        if not isinstance(content_truncated, bool):
            raise TypeError("content_truncated must be a boolean")

        metadata_json = json.dumps(
            metadata or {},
            ensure_ascii=False,
        )

        connection = self._connect()

        try:
            with connection:
                cursor = connection.execute(
                    """
                    INSERT INTO search_sources (
                        source_kind,
                        document_id,
                        browser_source_id,
                        context_id,
                        captured_at,
                        content_truncated,
                        metadata_json
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        source_kind,
                        document_id,
                        browser_source_id,
                        context_id,
                        captured_at,
                        int(content_truncated),
                        metadata_json,
                    ),
                )

                search_source_id = int(cursor.lastrowid)
                chunk_ids = []

                for chunk_index, chunk_text in enumerate(chunks):
                    chunk_id = str(uuid.uuid4())

                    connection.execute(
                        """
                        INSERT INTO search_chunks (
                            id,
                            search_source_id,
                            chunk_index,
                            text,
                            semantic_data_id
                        )
                        VALUES (?, ?, ?, ?, NULL)
                        """,
                        (
                            chunk_id,
                            search_source_id,
                            chunk_index,
                            chunk_text,
                        ),
                    )

                    chunk_ids.append(chunk_id)

                return search_source_id, chunk_ids

        finally:
            connection.close()

    @staticmethod
    def _session_timestamp(value: str) -> datetime | None:
        """Parse an ISO timestamp for session grouping.

        Historical records without an explicit timezone are interpreted as UTC,
        matching the timestamp convention used by ActivityTracker.
        """
        if not isinstance(value, str) or not value.strip():
            return None
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)

    def save_record(
        self,
        window: ActiveWindow,
        started_at: str,
        ended_at: str,
        active_duration_ms: int,
    ) -> int:
        """Save one completed activity and return its database ID."""
        if active_duration_ms < 0:
            raise ValueError("active_duration_ms must be non-negative")

        connection = self._connect()
        try:
            with connection:
                cursor = connection.execute(
                    """
                    INSERT INTO activity_records (
                        application,
                        process_name,
                        process_id,
                        window_title,
                        started_at,
                        ended_at,
                        active_duration_ms,
                        original_file_path
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        window.application,
                        window.process_name,
                        window.process_id,
                        window.window_title,
                        started_at,
                        ended_at,
                        active_duration_ms,
                        window.original_file_path,
                    ),
                )
                return int(cursor.lastrowid)
        finally:
            connection.close()

    def history_page(self, before: int | None, limit: int = 200):
        """새 작업이 생겨도 페이지가 밀리지 않도록 저장 ID를 기준으로 과거 기록을 조회한다."""
        connection = self._connect()
        try:
            rows = connection.execute(
                "SELECT id, application, process_name, process_id, window_title, started_at, "
                "ended_at, active_duration_ms, original_file_path FROM activity_records "
                "WHERE id<=? ORDER BY id DESC LIMIT ?", ((before - 1) if before else 2**63-1, limit + 1),
            ).fetchall()
            data = {"records": [dict(r) for r in rows[:limit]],
                    "before": rows[limit - 1]["id"] if len(rows) > limit else None}
            # 목록을 다시 열어도 잠긴 사본의 잔여 건수를 볼 수 있다. 파일명은 반환하지 않는다.
            pending = connection.execute("SELECT COUNT(*) FROM pending_copy_deletions").fetchone()[0]
            if pending:
                data["pending_copy_count"] = pending
            return data
        finally:
            connection.close()

    def get_recent_sessions(self, limit: int = 50, offset: int = 0) -> list[dict[str, object]]:
        """Return recent work sessions with their activity counts."""
        if isinstance(limit, bool) or not isinstance(limit, int):
            raise TypeError("limit must be an integer")
        if not 1 <= limit <= 200:
            raise ValueError("limit must be between 1 and 200")

        if type(offset) is not int or offset < 0:
            raise ValueError("Invalid session offset")
        connection = self._connect()
        try:
            rows = connection.execute(
                """
                SELECT
                    s.id,
                    s.started_at,
                    s.ended_at,
                    COUNT(a.id) AS activity_count
                FROM sessions AS s
                LEFT JOIN activity_records AS a ON a.session_id = s.id
                GROUP BY s.id, s.started_at, s.ended_at
                HAVING COUNT(a.id) > 0
                ORDER BY s.started_at DESC, s.id DESC
                LIMIT ? OFFSET ?
                """,
                (limit, offset),
            ).fetchall()
        finally:
            connection.close()

        return [
            {
                "id": int(row["id"]),
                "started_at": str(row["started_at"]),
                "ended_at": str(row["ended_at"]),
                "activity_count": int(row["activity_count"]),
            }
            for row in rows
        ]

    def get_session(self, session_id: int) -> dict[str, object] | None:
        """Return one session summary, or None when it does not exist."""
        if isinstance(session_id, bool) or not isinstance(session_id, int):
            raise TypeError("session_id must be an integer")
        if session_id < 1:
            raise ValueError("session_id must be positive")

        connection = self._connect()
        try:
            row = connection.execute(
                """
                SELECT
                    s.id,
                    s.started_at,
                    s.ended_at,
                    COUNT(a.id) AS activity_count
                FROM sessions AS s
                LEFT JOIN activity_records AS a ON a.session_id = s.id
                WHERE s.id = ?
                GROUP BY s.id, s.started_at, s.ended_at
                """,
                (session_id,),
            ).fetchone()
        finally:
            connection.close()

        if row is None or int(row["activity_count"]) == 0:
            return None
        return {
            "id": int(row["id"]),
            "started_at": str(row["started_at"]),
            "ended_at": str(row["ended_at"]),
            "activity_count": int(row["activity_count"]),
        }

    def get_session_records(
        self,
        session_id: int,
        limit: int = 200,
        offset: int = 0,
    ) -> list[ActivityRecord]:
        """Return a page of activity records belonging to one session."""
        if isinstance(session_id, bool) or not isinstance(session_id, int):
            raise TypeError("session_id must be an integer")
        if session_id < 1:
            raise ValueError("session_id must be positive")
        if isinstance(limit, bool) or not isinstance(limit, int):
            raise TypeError("limit must be an integer")
        if not 1 <= limit <= 200:
            raise ValueError("limit must be between 1 and 200")
        if isinstance(offset, bool) or not isinstance(offset, int):
            raise TypeError("offset must be an integer")
        if offset < 0:
            raise ValueError("offset must be non-negative")

        connection = self._connect()
        try:
            rows = connection.execute(
                """
                SELECT
                    id,
                    application,
                    process_name,
                    process_id,
                    window_title,
                    started_at,
                    ended_at,
                    active_duration_ms, original_file_path
                FROM activity_records
                WHERE session_id = ?
                ORDER BY started_at ASC, id ASC
                LIMIT ? OFFSET ?
                """,
                (session_id, limit, offset),
            ).fetchall()
        finally:
            connection.close()

        return [
            ActivityRecord(
                id=row["id"],
                application=row["application"],
                process_name=row["process_name"],
                process_id=row["process_id"],
                window_title=row["window_title"],
                started_at=row["started_at"],
                ended_at=row["ended_at"],
                active_duration_ms=row["active_duration_ms"],
                original_file_path=row["original_file_path"],
            )
            for row in rows
        ]

    def primary_materials(self, record_ids: list[int], privacy_policy) -> dict[int, PrimaryMaterial]:
        """작업 생성 때 보존한 원본과 실제 웹 연결로만 첫 자료를 정한다. 본문·색인은 조회하지 않는다."""
        if not record_ids:
            return {}
        parameters = ",".join("?" for _ in record_ids)
        connection = self._connect()
        try:
            # 브라우저에서 확인된 방문 URL, 작업의 현재 원본 경로, 그 밖의 명시적 웹 연결 순이다.
            # 같은 작업에 웹 출처가 추가돼도 최초 허용 출처의 저장 ID는 바뀌지 않는다.
            rows = connection.execute(
                f"""
                WITH owners AS (
                    SELECT id, application, process_name, original_file_path FROM activity_records
                    WHERE id IN ({parameters})
                )
                SELECT a.id, a.application, a.process_name, a.original_file_path AS value,
                       NULL AS browser, 1 AS priority, 0 AS source_id
                FROM owners a WHERE a.original_file_path IS NOT NULL
                UNION ALL
                SELECT a.id, a.application, a.process_name, b.url, b.browser,
                       CASE WHEN (lower(a.process_name) = 'chrome.exe' AND b.browser = 'chrome')
                              OR (lower(a.process_name) = 'msedge.exe' AND b.browser = 'edge')
                            THEN 0 ELSE 2 END, b.id
                FROM owners a JOIN record_browser_sources l ON l.record_id = a.id
                JOIN browser_source_records b ON b.id = l.source_id
                ORDER BY id, priority, source_id
                """, record_ids,
            )
            result = {}
            for row in rows:
                record_id, value = row["id"], row["value"]
                if record_id in result or privacy_policy.is_blocked(row["application"], row["process_name"]):
                    continue
                if row["browser"] is None:
                    path = privacy_policy.visible_original_path(value)
                    if path:
                        result[record_id] = PrimaryMaterial("file", path)
                else:
                    url = privacy_policy.visible_browser_url(row["browser"], value)
                    if url:
                        result[record_id] = PrimaryMaterial("web", url)
            return result
        finally:
            connection.close()

    def get_session_materials(self, session_id):
        """기존 버전이 저장한 세션 ID의 자료만 조회한다."""
        return self._materials(session_id, archived_session=True)

    def get_record_materials(self, record_id):
        """현재 화면은 작업 ID 하나의 자료를 조회한다."""
        return self._materials(record_id, archived_session=False)

    def _materials(self, key, *, archived_session):
        """시간 간격과 무관하게 해당 작업 ID에 실제 연결된 웹·문서 출처를 반환한다."""
        field = "a.session_id" if archived_session else "a.id"
        connection = self._connect()
        try:
            document_rows = connection.execute(
                f"""
                SELECT DISTINCT d.id, d.file_name, d.file_type, d.file_path, d.original_file_path,
                    d.captured_at, d.context_id
                FROM document_records AS d
                JOIN activity_records AS a ON a.id = d.context_id
                WHERE {field} = ?
                ORDER BY d.captured_at DESC, d.id DESC
                """,
                (key,),
            ).fetchall()

            # 같은 시각에 수집됐다는 이유로 다른 세션의 웹 출처를 연결하지 않는다.
            browser_rows = connection.execute(
                "SELECT DISTINCT b.id,b.browser,b.url,b.page_title,b.captured_at,link.record_id AS context_id,"
                "b.url_reduced, CASE WHEN c.id IS NULL THEN 0 ELSE 1 END AS has_content "
                "FROM browser_source_records b "
                "JOIN record_browser_sources link ON link.source_id=b.id "
                "JOIN activity_records a ON a.id=link.record_id "
                "LEFT JOIN browser_content_records c ON c.browser_source_id=b.id "
                f"WHERE {field}=? ORDER BY b.captured_at DESC,b.id DESC", (key,),
            ).fetchall()
        finally:
            connection.close()

        return {
            "documents": [
                {
                    "id": int(row["id"]),
                    "file_name": str(row["file_name"]),
                    "file_type": str(row["file_type"]),
                    "file_path": str(row["file_path"]),
                    "original_file_path": row["original_file_path"],
                    "captured_at": str(row["captured_at"]),
                    "context_id": int(row["context_id"]) if row["context_id"] is not None else None,
                }
                for row in document_rows
            ],
            "web_pages": [
                {
                    "id": int(row["id"]),
                    "browser": str(row["browser"]),
                    "url": str(row["url"]),
                    "page_title": str(row["page_title"]),
                    "captured_at": str(row["captured_at"]),
                    "has_content": bool(row["has_content"]),
                    **({"url_reduced": True} if row["url_reduced"] else {}),
                    "context_id": int(row["context_id"]),
                }
                for row in browser_rows
            ],
        }

    def get_document_file_path(self, document_id: int) -> str | None:
        """Return the stored copy path for a document record."""
        self._validate_record_id(document_id, "document_id")
        connection = self._connect()
        try:
            row = connection.execute(
                "SELECT stored_file_path AS file_path FROM document_records WHERE id = ?",
                (document_id,),
            ).fetchone()
        finally:
            connection.close()
        return row["file_path"] if row is not None else None

    def get_activity_document_paths(self, activity_id: int) -> list[str]:
        """Return document-copy paths linked to an activity record."""
        self._validate_record_id(activity_id, "activity_id")
        connection = self._connect()
        try:
            rows = connection.execute(
                "SELECT stored_file_path AS file_path FROM document_records WHERE context_id = ? AND stored_file_path IS NOT NULL",
                (activity_id,),
            ).fetchall()
        finally:
            connection.close()
        return [str(row["file_path"]) for row in rows]

    def get_all_document_file_paths(self) -> list[str]:
        """Return paths of application-stored document copies."""
        connection = self._connect()
        try:
            rows = connection.execute(
                "SELECT stored_file_path AS file_path FROM document_records WHERE stored_file_path IS NOT NULL"
            ).fetchall()
        finally:
            connection.close()
        return [str(row["file_path"]) for row in rows]

    def get_recent_records(self, limit: int = 50) -> list[ActivityRecord]:
        """실제 마지막 활성 순간과 문자열 ID로 정렬한 뒤 요청한 개수만 반환한다."""
        if not 1 <= limit <= 200:
            raise ValueError("limit must be between 1 and 200")

        connection = self._connect()
        try:
            # julianday의 부동소수점 변환은 서로 다른 마이크로초를 동률로 만들 수 있다.
            # SQLite에서 정밀한 키로 정렬해야 LIMIT 밖으로 빠진 기록을 Client가 잃지 않는다.
            connection.create_function("activity_time_key", 1, _activity_time_key, deterministic=True)
            rows = connection.execute(
                """
                SELECT
                    id,
                    application,
                    process_name,
                    process_id,
                    window_title,
                    started_at,
                    ended_at,
                    active_duration_ms, original_file_path
                FROM activity_records
                ORDER BY activity_time_key(ended_at) DESC, CAST(id AS TEXT) ASC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        finally:
            connection.close()

        return [
            ActivityRecord(
                id=row["id"],
                application=row["application"],
                process_name=row["process_name"],
                process_id=row["process_id"],
                window_title=row["window_title"],
                started_at=row["started_at"],
                ended_at=row["ended_at"],
                active_duration_ms=row["active_duration_ms"],
                original_file_path=row["original_file_path"],
            )
            for row in rows
        ]

    def update_record(self, record_id: int, ended_at: str, active_duration_ms: int) -> None:
        """수집 중 저장 ID를 유지하며 마지막 관측 시각과 경과 시간만 갱신한다."""
        if active_duration_ms < 0:
            raise ValueError("Invalid duration")
        connection = self._connect()
        try:
            with connection:
                cursor = connection.execute(
                    "UPDATE activity_records SET ended_at = ?, active_duration_ms = ? WHERE id = ?",
                    (ended_at, active_duration_ms, record_id),
                )
                if cursor.rowcount != 1:
                    raise ValueError("Activity record not found")
        finally:
            connection.close()

    def _linked_source(self, kind: str, record_id: int, source_id: int | None = None):
        """작업 연결을 먼저 제한하고, 선택한 출처 또는 가장 최근 출처 한 건을 조회한다."""
        table, model = {"browser": ("browser_source_records", BrowserSourceRecord),
                        "document": ("document_records", DocumentRecord)}[kind]
        connection = self._connect()
        try:
            selected = "" if source_id is None else "AND link.source_id = :source_id "
            row = connection.execute(
                f"SELECT source.* FROM {table} AS source JOIN record_{kind}_sources AS link "
                f"ON link.source_id = source.id WHERE link.record_id = :record_id {selected}"
                "ORDER BY source.id DESC LIMIT 1", {"record_id": record_id, "source_id": source_id},
            ).fetchone()
        finally:
            connection.close()
        if row is None:
            return None
        fields = {name: row[name] for name in model.__dataclass_fields__}
        if kind == "document" and fields["original_file_path"]:
            fields["file_path"] = fields["original_file_path"]
        return model(**fields)

    def get_record_browser(self, record_id: int, source_id: int | None = None) -> BrowserSourceRecord | None:
        """선택한 웹 자료가 해당 작업 소유일 때만 반환하고, ID 생략 시 최신 자료를 제공한다."""
        return self._linked_source("browser", record_id, source_id)

    def get_record_document(self, record_id: int) -> DocumentRecord | None:
        """명시적으로 연결한 문서 중 최신 항목을 반환한다. 이전 연결도 DB에 보존한다."""
        return self._linked_source("document", record_id)

    def source_record_id(self, kind: str, source_id: int) -> int | None:
        """출처가 속한 작업을 확인하여 늦은 본문이 다른 작업에 저장되지 않게 한다."""
        if kind not in ("browser", "document"):
            raise ValueError("Invalid source kind")
        connection = self._connect()
        try:
            row = connection.execute(f"SELECT record_id FROM record_{kind}_sources WHERE source_id = ?",
                                     (source_id,)).fetchone()
        finally:
            connection.close()
        return row[0] if row else None

    def get_record(self, record_id: int) -> ActivityRecord | None:
        """목록 제한과 무관하게 실제 저장 ID 하나를 조회한다. 외부 값을 SQL에 보간하지 않는다."""
        if type(record_id) is not int:
            raise TypeError("record_id must be an integer")
        if record_id < 1:
            raise ValueError("record_id must be positive")
        connection = self._connect()
        try:
            row = connection.execute(
                "SELECT * FROM activity_records WHERE id = ?", (record_id,),
            ).fetchone()
        finally:
            connection.close()
        return ActivityRecord(**{name: row[name] for name in ActivityRecord.__dataclass_fields__}) if row else None

    def get_record_clipboard(
        self, record: ActivityRecord, limit: int, cursor: int | None = None,
    ) -> list[ClipboardRecord]:
        """선택한 작업 안에서 복사 시각 내림차순·동시각 문자열 ID 오름차순으로 이어 읽는다."""
        connection = self._connect()
        try:
            connection.create_function("activity_time_key", 1, _activity_time_key, deterministic=True)
            # 두 페이지 사이에 새 복사가 추가돼도 이미 본 이벤트를 기준으로 계속한다.
            # 다른 작업의 커서와 삭제된 커서는 같은 작업 안의 anchor를 찾지 못한다.
            after_cursor = "" if cursor is None else """
                JOIN copies AS anchor ON anchor.id = :cursor
                WHERE entry.copy_time < anchor.copy_time OR
                      (entry.copy_time = anchor.copy_time AND entry.sort_id > anchor.sort_id)
            """
            rows = connection.execute(f"""
                WITH copies AS (
                    SELECT *, COALESCE(activity_time_key(captured_at), '') AS copy_time,
                              CAST(id AS TEXT) AS sort_id
                    FROM clipboard_records WHERE activity_record_id = :record_id
                )
                SELECT entry.id, entry.application, entry.activity_started_at, entry.captured_at, entry.content
                FROM copies AS entry {after_cursor}
                ORDER BY entry.copy_time DESC, entry.sort_id ASC LIMIT :limit
            """, {"record_id": record.id, "cursor": cursor, "limit": limit}).fetchall()
        finally:
            connection.close()
        return [ClipboardRecord(**dict(row)) for row in rows]

    def save_clipboard_record(
        self,
        application: str,
        activity_started_at: str,
        captured_at: str,
        content: str,
        activity_record_id: int | None = None,
    ) -> int:
        """복사 이벤트와 작업 ID를 같은 행에 쓴다. 구형 호출은 정확히 하나인 과거 키만 연결한다."""
        if not content.strip():
            raise ValueError("content must not be empty")

        connection = self._connect()
        try:
            with connection:
                cursor = connection.execute(
                    """
                    INSERT INTO clipboard_records (
                        activity_record_id,
                        application,
                        activity_started_at,
                        captured_at,
                        content
                    )
                    VALUES (COALESCE(:record_id, (
                        SELECT MIN(id) FROM activity_records
                        WHERE application = :application AND started_at = :started_at HAVING COUNT(*) = 1
                    )), :application, :started_at, :captured_at, :content)
                    """,
                    {"record_id": activity_record_id, "application": application, "started_at": activity_started_at,
                     "captured_at": captured_at, "content": content},
                )
                return int(cursor.lastrowid)
        finally:
            connection.close()

    def get_recent_clipboard_records(
        self,
        limit: int = 50,
    ) -> list[ClipboardRecord]:
        """Return recent clipboard records, newest first."""
        if not 1 <= limit <= 200:
            raise ValueError("limit must be between 1 and 200")

        connection = self._connect()
        try:
            rows = connection.execute(
                """
                SELECT
                    id,
                    application,
                    activity_started_at,
                    captured_at,
                    content
                FROM clipboard_records
                ORDER BY captured_at DESC, id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        finally:
            connection.close()

        return [
            ClipboardRecord(
                id=row["id"],
                application=row["application"],
                activity_started_at=row["activity_started_at"],
                captured_at=row["captured_at"],
                content=row["content"],
            )
            for row in rows
        ]

    def save_browser_source_record(
        self,
        browser: str,
        url: str,
        page_title: str,
        captured_at: str,
        activity_record_id: int | None = None,
        *,
        url_reduced: bool = False,
    ) -> int:
        """브라우저 출처를 저장하고 명시한 작업 연결도 같은 트랜잭션에서 확정한다."""
        if not browser.strip():
            raise ValueError("browser must not be empty")
        if not url.strip():
            raise ValueError("url must not be empty")
        if not page_title.strip():
            raise ValueError("page_title must not be empty")
        if not captured_at.strip():
            raise ValueError("captured_at must not be empty")

        connection = self._connect()
        try:
            with connection:
                cursor = connection.execute(
                    """
                    INSERT INTO browser_source_records (
                        browser,
                        url,
                        page_title,
                        captured_at,
                        url_reduced
                    )
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (browser, url, page_title, captured_at, int(url_reduced)),
                )
                source_id = int(cursor.lastrowid)
                if activity_record_id is not None:
                    connection.execute("INSERT INTO record_browser_sources VALUES (?, ?)",
                                       (activity_record_id, source_id))
                return source_id
        finally:
            connection.close()

    @staticmethod
    def _prior_browser_source(connection: sqlite3.Connection, target: sqlite3.Row,
                              policy: PrivacyPolicy) -> sqlite3.Row | None:
        """같은 브라우저에서 하루 이내에 직접 확인했던 출처가 한 주소로 일치해야 한다."""
        browser = {"chrome.exe": "chrome", "msedge.exe": "edge"}.get(target["process_name"].casefold())
        if not browser or target["process_id"] <= 0:
            return None
        rows = connection.execute("""
            SELECT s.id, s.url, s.url_reduced, s.page_title, s.captured_at, s.browser, a.application
            FROM activity_records a JOIN record_browser_sources l ON l.record_id = a.id
            JOIN browser_source_records s ON s.id = l.source_id
            WHERE a.id < :id AND a.process_id = :process_id AND a.process_name = :process_name COLLATE NOCASE
                AND a.window_title = :window_title AND s.recovered_from_id IS NULL
                AND julianday(a.started_at) BETWEEN julianday(:started_at) - 1 AND julianday(:started_at)
                AND julianday(s.captured_at) BETWEEN julianday(:started_at) - 1 AND julianday(:started_at)
            ORDER BY julianday(s.captured_at) DESC, a.id DESC, s.id DESC
        """, dict(target))
        latest = None
        for page in rows:
            # 차단된 주소나 서로 다른 탭이 섞인 후보에서 남은 주소 하나를 임의 선택하지 않는다.
            if (page["url_reduced"] or page["browser"] != browser or not page["page_title"].strip()
                    or page["page_title"] not in target["window_title"] or policy.contains_sensitive_data(page["page_title"])
                    or policy.is_blocked(page["application"], target["process_name"])
                    or (latest and latest["url"] != page["url"])):
                return None
            if latest is None:
                latest = page
        if latest is None:
            return None
        url = latest["url"]
        if (policy.visible_browser_url(browser, url) != url or policy.contains_sensitive_data(unquote(url))
                or is_legacy_article_viewer(url)):
            return None
        return latest

    def browser_recovery(self, record_id: int, policy: PrivacyPolicy,
                         confirmation: dict | None = None) -> dict | None:
        """후보만 조회하거나, 쓰기 잠금 안에서 다시 확인한 이전 자료를 독립된 출처로 복사한다."""
        connection = self._connect()
        try:
            with connection:
                connection.execute("BEGIN IMMEDIATE" if confirmation is not None else "BEGIN")
                target = connection.execute("""
                    SELECT id, application, process_name, process_id, window_title, started_at, original_file_path
                    FROM activity_records WHERE id = ?
                """, (record_id,)).fetchone()
                if target is None:
                    raise LookupError("Missing activity record")
                # 이전 기록에는 확장의 시크릿 탭 여부가 없으므로 제목에 표시가 남아 있으면 제외한다.
                title = target["window_title"].casefold()
                private_markers = ("[redacted]", "incognito", "inprivate", "시크릿 모드", "시크릿 창")
                if (policy.collection_paused or policy.is_blocked(target["application"], target["process_name"])
                        or any(marker in title for marker in private_markers) or policy.contains_sensitive_data(title)
                        or target["original_file_path"]):
                    return None
                linked = connection.execute("""
                    SELECT s.recovered_from_id, s.url, s.browser, c.id IS NOT NULL AS has_content
                    FROM record_browser_sources l JOIN browser_source_records s ON s.id = l.source_id
                    LEFT JOIN browser_content_records c ON c.browser_source_id = s.id
                    WHERE l.record_id = ? ORDER BY s.id DESC LIMIT 1
                """, (record_id,)).fetchone()
                if linked:
                    # 첫 성공 응답이 유실돼 같은 요청을 보내더라도 자동 연결과 기존 본문은 건드리지 않는다.
                    if (confirmation and linked["recovered_from_id"] == confirmation["source_id"]
                            and linked["url"] == confirmation["url"]
                            and bool(linked["has_content"]) == confirmation["has_content"]
                            and policy.visible_browser_url(linked["browser"], linked["url"]) == linked["url"]):
                        return confirmation
                    return None
                # 구형 데이터베이스의 문서 연결과 검색 출처만 남아 있는 작업도 보존한다.
                if connection.execute("""
                    SELECT 1 FROM record_document_sources WHERE record_id = :id
                    UNION ALL SELECT 1 FROM search_sources WHERE context_id = :id LIMIT 1
                """, {"id": record_id}).fetchone():
                    return None
                page = self._prior_browser_source(connection, target, policy)
                if page is None:
                    return None
                body = connection.execute("""
                    SELECT content_text, captured_at, truncated FROM browser_content_records
                    WHERE browser_source_id = ? AND julianday(captured_at) BETWEEN julianday(?) AND julianday(?)
                """, (page["id"], page["captured_at"], target["started_at"])).fetchone()
                has_content = bool(body and body["content_text"].strip()
                                   and not policy.contains_sensitive_data(body["content_text"]))
                candidate = {"source_id": page["id"], "url": page["url"], "has_content": has_content}
                if confirmation is None:
                    return candidate
                if confirmation != candidate:
                    return None
                new_id = connection.execute("""
                    INSERT INTO browser_source_records(browser, url, page_title, captured_at, recovered_from_id)
                    VALUES (?, ?, ?, ?, ?)
                """, (page["browser"], page["url"], page["page_title"], page["captured_at"], page["id"])).lastrowid
                connection.execute("INSERT INTO record_browser_sources VALUES (?, ?)", (record_id, new_id))
                if has_content:
                    # 확보 시각은 이전 캡처를 유지하고 다음 검색 때 새 작업 ID로 본문을 색인한다.
                    connection.execute("""
                        INSERT INTO browser_content_records(browser_source_id, content_text, captured_at, truncated)
                        VALUES (?, ?, ?, ?)
                    """, (new_id, body["content_text"], body["captured_at"], body["truncated"]))
                return candidate
        finally:
            connection.close()

    def restore_browser_url(self, record_id: int, source_id: int, expected_url: str,
                            corrected_url: str, *, active_title: str | None = None,
                            captured_at: str | None = None) -> bool:
        """본문 없는 출처의 이전 주소를 확인하고 같은 작업·출처에 기사의 위치를 복원한다."""
        connection = self._connect()
        try:
            with connection:
                # 활성 탭 재확인은 사용자가 출처를 지정하지 않으므로 작업 내 유일한 같은 제목만 허용한다.
                updated = connection.execute("""
                    UPDATE browser_source_records SET url=:url, url_reduced=0, captured_at=COALESCE(:captured_at, captured_at)
                    WHERE id=:source_id AND url=:previous
                        AND EXISTS (SELECT 1 FROM record_browser_sources
                                    WHERE source_id=:source_id AND record_id=:record_id)
                        AND (:title IS NULL OR (url_reduced=0 AND page_title=:title AND NOT EXISTS (
                            SELECT 1 FROM record_browser_sources WHERE source_id<>:source_id AND record_id=:record_id)))
                        AND NOT EXISTS (SELECT 1 FROM browser_content_records WHERE browser_source_id=:source_id)
                        AND NOT EXISTS (SELECT 1 FROM search_sources WHERE browser_source_id=:source_id)
                """, {"url": corrected_url, "captured_at": captured_at, "source_id": source_id,
                      "previous": expected_url, "title": active_title, "record_id": record_id})
                if updated.rowcount == 1 or active_title is not None:
                    return updated.rowcount == 1
                # 먼저 성공한 수동 요청의 재전송은 새로 생긴 본문이나 수집 시각을 건드리지 않는다.
                return connection.execute("""
                    SELECT 1 FROM record_browser_sources l JOIN browser_source_records b ON b.id=l.source_id
                    WHERE l.record_id=? AND l.source_id=? AND b.url=?
                """, (record_id, source_id, corrected_url)).fetchone() is not None
        finally:
            connection.close()

    def get_browser_source_record(
        self,
        browser_source_id: int,
    ) -> BrowserSourceRecord | None:
        """Return one browser source record by its ID."""
        if isinstance(browser_source_id, bool) or not isinstance(
            browser_source_id, int
        ):
            raise TypeError("browser_source_id must be an integer")
        if browser_source_id < 1:
            raise ValueError("browser_source_id must be positive")

        connection = self._connect()
        try:
            row = connection.execute(
                """
                SELECT id, browser, url, page_title, captured_at
                FROM browser_source_records
                WHERE id = ?
                """,
                (browser_source_id,),
            ).fetchone()
        finally:
            connection.close()

        if row is None:
            return None

        return BrowserSourceRecord(
            id=row["id"],
            browser=row["browser"],
            url=row["url"],
            page_title=row["page_title"],
            captured_at=row["captured_at"],
        )

    def get_recent_browser_source_records(
        self,
        limit: int = 50,
    ) -> list[BrowserSourceRecord]:
        """Return recent browser page records, newest first."""
        if not 1 <= limit <= 200:
            raise ValueError("limit must be between 1 and 200")

        connection = self._connect()
        try:
            rows = connection.execute(
                """
                SELECT id, browser, url, page_title, captured_at
                FROM browser_source_records
                ORDER BY captured_at DESC, id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        finally:
            connection.close()

        return [
            BrowserSourceRecord(
                id=row["id"],
                browser=row["browser"],
                url=row["url"],
                page_title=row["page_title"],
                captured_at=row["captured_at"],
            )
            for row in rows
        ]

    def save_browser_content_record(
        self,
        browser_source_id: int,
        content_text: str,
        captured_at: str,
        truncated: bool = False,
    ) -> int:
        """Save text content associated with an existing browser source."""
        if browser_source_id < 1:
            raise ValueError("browser_source_id must be positive")
        if not content_text.strip():
            raise ValueError("content_text must not be empty")
        if not captured_at.strip():
            raise ValueError("captured_at must not be empty")

        connection = self._connect()
        try:
            with connection:
                connection.execute(
                    """
                    INSERT INTO browser_content_records (
                        browser_source_id,
                        content_text,
                        captured_at, truncated
                    )
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(browser_source_id) DO UPDATE SET
                        content_text = excluded.content_text, captured_at = excluded.captured_at, truncated = excluded.truncated
                    """,
                    (browser_source_id, content_text, captured_at, int(truncated)),
                )
                return connection.execute(
                    "SELECT id FROM browser_content_records WHERE browser_source_id = ?",
                    (browser_source_id,),
                ).fetchone()[0]
        finally:
            connection.close()

    def unchanged_browser_capture(self, source_id: int, record_id: int | None,
                                  text: str, truncated: bool) -> dict | None:
        """같은 출처·본문·잘림 상태에 유효한 색인이 있으면 캡처 시각과 청크를 유지한다."""
        connection = self._connect()
        try:
            row = connection.execute("""
                SELECT body.id, body.browser_source_id, body.captured_at, source.id AS search_source_id
                FROM browser_content_records body JOIN search_sources source
                    ON source.browser_source_id=body.browser_source_id
                WHERE body.browser_source_id=? AND source.context_id IS ? AND body.content_text=?
                    AND body.truncated=? AND EXISTS (
                        SELECT 1 FROM search_chunks chunk WHERE chunk.search_source_id=source.id
                    )
            """, (source_id, record_id, text, int(truncated))).fetchone()
            return dict(row) if row is not None else None
        finally:
            connection.close()

    def get_browser_content_record(
        self,
        browser_source_id: int,
    ) -> BrowserContentRecord | None:
        """Return content associated with one browser source, if present."""
        if browser_source_id < 1:
            raise ValueError("browser_source_id must be positive")

        connection = self._connect()
        try:
            row = connection.execute(
                """
                SELECT id, browser_source_id, content_text, captured_at
                FROM browser_content_records
                WHERE browser_source_id = ?
                """,
                (browser_source_id,),
            ).fetchone()
        finally:
            connection.close()

        if row is None:
            return None

        return BrowserContentRecord(
            id=row["id"],
            browser_source_id=row["browser_source_id"],
            content_text=row["content_text"],
            captured_at=row["captured_at"],
        )

    def save_document_record(
        self,
        file_path: str | Path,
        extracted_text: str,
        captured_at: str,
        activity_record_id: int | None = None,
        file_name: str | None = None,
        context_id: int | None = None,
        stored_file_path: str | None = None,
        original_file_path: str | None = None,
    ) -> int:
        """기존 명시적 링크와 새 context_id를 같은 실제 작업으로 원자적으로 저장한다."""
        if context_id is not None and activity_record_id is not None and context_id != activity_record_id:
            raise ValueError("Conflicting document context IDs")
        context_id = context_id if context_id is not None else activity_record_id
        if context_id is not None and (type(context_id) is not int or context_id < 1):
            raise ValueError("Invalid document context ID")
        activity_record_id = context_id
        windows_path = PureWindowsPath(file_path)
        path = windows_path if windows_path.is_absolute() else Path(file_path)
        stored_file_name = file_name if file_name is not None else path.name

        if not str(file_path).strip():
            raise ValueError("file_path must not be empty")
        if not stored_file_name.strip():
            raise ValueError("file_name must not be empty")
        if not extracted_text.strip():
            raise ValueError("extracted_text must not be empty")
        if not captured_at.strip():
            raise ValueError("captured_at must not be empty")

        connection = self._connect()
        try:
            with connection:
                cursor = connection.execute(
                    """
                    INSERT INTO document_records (
                        context_id,
                        file_path,
                        file_name,
                        file_type,
                        extracted_text,
                        captured_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        context_id,
                        str(file_path),
                        stored_file_name,
                        path.suffix.lower(),
                        extracted_text,
                        captured_at,
                    ),
                )
                source_id = int(cursor.lastrowid)
                connection.execute("UPDATE document_records SET stored_file_path=?, original_file_path=? WHERE id=?",
                                   (stored_file_path, original_file_path, source_id))
                if activity_record_id is not None:
                    if original_file_path:
                        connection.execute("UPDATE activity_records SET original_file_path=? WHERE id=? "
                                           "AND original_file_path IS NULL", (original_file_path, activity_record_id))
                        # 같은 원본을 다시 업로드한 경우에만 실패 표시를 해제한다.
                        connection.execute("DELETE FROM document_refresh_failures WHERE record_id=? "
                                           "AND EXISTS (SELECT 1 FROM activity_records WHERE id=? "
                                           "AND original_file_path=?)",
                                           (activity_record_id, activity_record_id, original_file_path))
                    connection.execute("INSERT INTO record_document_sources VALUES (?, ?)",
                                       (activity_record_id, source_id))
                return source_id
        finally:
            connection.close()

    def get_recent_document_records(
        self,
        limit: int = 50,
    ) -> list[DocumentRecord]:
        """Return recently saved documents."""
        if not 1 <= limit <= 200:
            raise ValueError("limit must be between 1 and 200")

        connection = self._connect()
        try:
            rows = connection.execute(
                """
                SELECT
                    id,
                    context_id,
                    file_path, original_file_path,
                    file_name,
                    file_type,
                    extracted_text,
                    captured_at
                FROM document_records
                ORDER BY captured_at DESC, id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        finally:
            connection.close()

        return [
            DocumentRecord(
                id=row["id"],
                context_id=row["context_id"],
                file_path=row["file_path"], original_file_path=row["original_file_path"],
                file_name=row["file_name"],
                file_type=row["file_type"],
                extracted_text=row["extracted_text"],
                captured_at=row["captured_at"],
            )
            for row in rows
        ]

    def save_document_chunks(
        self,
        document_id: int,
        chunks: list[str],
    ) -> list[str]:
        """Save text chunks linked to an existing document and activity."""
        if isinstance(document_id, bool) or not isinstance(document_id, int):
            raise TypeError("document_id must be an integer")

        if document_id < 1:
            raise ValueError("document_id must be positive")

        if not isinstance(chunks, list):
            raise TypeError("chunks must be a list")

        for chunk in chunks:
            if not isinstance(chunk, str):
                raise TypeError("every chunk must be a string")

            if not chunk.strip():
                raise ValueError("chunks must not contain empty text")

            if len(chunk) > MAX_CHUNK_TEXT_LENGTH:
                raise ValueError(
                    f"chunk text must not exceed "
                    f"{MAX_CHUNK_TEXT_LENGTH} characters"
                )

        connection = self._connect()

        try:
            with connection:
                document = connection.execute(
                    """
                    SELECT id, context_id
                    FROM document_records
                    WHERE id = ?
                    """,
                    (document_id,),
                ).fetchone()

                if document is None:
                    raise ValueError("document does not exist")

                context_id = document["context_id"]

                if context_id is None:
                    raise ValueError(
                        "document must be linked to an activity record"
                    )

                connection.execute(
                    """
                    DELETE FROM document_chunks
                    WHERE document_id = ?
                    """,
                    (document_id,),
                )

                chunk_ids = []

                for chunk_index, chunk_text in enumerate(chunks):
                    chunk_id = str(uuid.uuid4())

                    connection.execute(
                        """
                        INSERT INTO document_chunks (
                            id,
                            document_id,
                            context_id,
                            chunk_index,
                            text,
                            semantic_data_id
                        )
                        VALUES (?, ?, ?, ?, ?, NULL)
                        """,
                        (
                            chunk_id,
                            document_id,
                            context_id,
                            chunk_index,
                            chunk_text,
                        ),
                    )

                    chunk_ids.append(chunk_id)

                return chunk_ids

        finally:
            connection.close()

    def get_document_chunks(
        self,
        document_id: int,
    ) -> list[dict]:
        """Return document chunks in their original order."""
        if isinstance(document_id, bool) or not isinstance(document_id, int):
            raise TypeError("document_id must be an integer")

        if document_id < 1:
            raise ValueError("document_id must be positive")

        connection = self._connect()

        try:
            rows = connection.execute(
                """
                SELECT
                    id,
                    document_id,
                    context_id,
                    chunk_index,
                    text,
                    semantic_data_id
                FROM document_chunks
                WHERE document_id = ?
                ORDER BY chunk_index ASC
                """,
                (document_id,),
            ).fetchall()

            return [dict(row) for row in rows]

        finally:
            connection.close()

    def save_search_source_from_models(
        self,
        context_id: int | None,
        source_metadata: SourceMetadata,
        chunks: list[DocumentChunk],
        document_id: int | None = None,
        browser_source_id: int | None = None,
        embeddings: list[list[float]] | None = None,
        model_name: str = "intfloat/multilingual-e5-small",
    ) -> int:
        """Save a search source and its chunks atomically.

        Document sources must reference an activity record. Browser sources may
        be indexed without an activity record because browser collection is
        independent of active-window tracking. Re-indexing replaces the
        previous chunks and their embeddings in the same transaction.
        """
        if context_id is not None:
            if isinstance(context_id, bool) or not isinstance(context_id, int):
                raise TypeError("context_id must be an integer or None")
            if context_id < 1:
                raise ValueError("context_id must be positive")

        if not isinstance(source_metadata, SourceMetadata):
            raise TypeError("source_metadata must be SourceMetadata")
        if not isinstance(chunks, list):
            raise TypeError("chunks must be a list")

        if source_metadata.kind == "document":
            if context_id is None:
                raise ValueError("document source requires context_id")
            if document_id is None or browser_source_id is not None:
                raise ValueError("document source requires document_id only")
            if (
                source_metadata.document is None
                or source_metadata.browser is not None
            ):
                raise ValueError("invalid document source metadata")
            source_id_column = "document_id"
            source_record_id = document_id
        elif source_metadata.kind == "web":
            if browser_source_id is None or document_id is not None:
                raise ValueError("web source requires browser_source_id only")
            if (
                source_metadata.browser is None
                or source_metadata.document is not None
            ):
                raise ValueError("invalid web source metadata")
            source_id_column = "browser_source_id"
            source_record_id = browser_source_id
        else:
            raise ValueError("unsupported search source kind")

        if isinstance(source_record_id, bool) or not isinstance(
            source_record_id, int
        ):
            raise TypeError("source record ID must be an integer")
        if source_record_id < 1:
            raise ValueError("source record ID must be positive")

        expected_context_id = str(context_id) if context_id is not None else None
        seen_ids: set[str] = set()
        seen_indexes: set[int] = set()

        for chunk in chunks:
            if not isinstance(chunk, DocumentChunk):
                raise TypeError("each chunk must be DocumentChunk")
            if chunk.context_id != expected_context_id:
                raise ValueError("chunk belongs to another activity")
            if chunk.source != source_metadata:
                raise ValueError("chunk source metadata does not match")
            if not isinstance(chunk.id, str) or not chunk.id.strip():
                raise ValueError("chunk ID must not be empty")
            if chunk.id in seen_ids:
                raise ValueError("duplicate chunk ID")
            seen_ids.add(chunk.id)
            if (
                isinstance(chunk.chunk_index, bool)
                or not isinstance(chunk.chunk_index, int)
                or chunk.chunk_index < 0
            ):
                raise ValueError("invalid chunk index")
            if chunk.chunk_index in seen_indexes:
                raise ValueError("duplicate chunk index")
            seen_indexes.add(chunk.chunk_index)
            if (
                not isinstance(chunk.text, str)
                or not chunk.text.strip()
                or len(chunk.text) > MAX_CHUNK_TEXT_LENGTH
            ):
                raise ValueError("invalid chunk text")
            if chunk.semantic_data_id is not None and (
                not isinstance(chunk.semantic_data_id, str)
                or not chunk.semantic_data_id.strip()
            ):
                raise ValueError("invalid semantic_data_id")

        if embeddings is not None:
            if not isinstance(embeddings, list):
                raise TypeError("embeddings must be a list")
            if len(embeddings) != len(chunks):
                raise ValueError("embedding count must match chunk count")
            if not isinstance(model_name, str) or not model_name.strip():
                raise ValueError("model_name must not be empty")
            for vector in embeddings:
                if not isinstance(vector, list):
                    raise TypeError("each embedding must be a list")
                if len(vector) != 384:
                    raise ValueError("embedding dimension must be 384")
                for value in vector:
                    if isinstance(value, bool) or not isinstance(
                        value, (int, float)
                    ):
                        raise TypeError("embedding values must be numeric")
                    if not math.isfinite(value):
                        raise ValueError("embedding values must be finite")

        metadata_json = json.dumps(asdict(source_metadata), ensure_ascii=False)
        connection = self._connect()
        try:
            with connection:
                if context_id is not None:
                    activity = connection.execute(
                        "SELECT id FROM activity_records WHERE id = ?",
                        (context_id,),
                    ).fetchone()
                    if activity is None:
                        raise ValueError("activity record does not exist")

                if source_metadata.kind == "document":
                    source_record = connection.execute(
                        """
                        SELECT id, context_id
                        FROM document_records
                        WHERE id = ?
                        """,
                        (source_record_id,),
                    ).fetchone()
                    if source_record is None:
                        raise ValueError("document record does not exist")
                    if source_record["context_id"] != context_id:
                        raise ValueError("document belongs to another activity")
                else:
                    source_record = connection.execute(
                        """
                        SELECT id, browser, url, page_title
                        FROM browser_source_records
                        WHERE id = ?
                        """,
                        (source_record_id,),
                    ).fetchone()
                    if source_record is None:
                        raise ValueError("browser source record does not exist")
                    browser = source_metadata.browser
                    assert browser is not None
                    if (
                        source_record["browser"] != browser.browser
                        or source_record["url"] != browser.url
                        or source_record["page_title"] != browser.page_title
                    ):
                        raise ValueError("browser source metadata does not match")

                existing = connection.execute(
                    f"SELECT id FROM search_sources WHERE {source_id_column} = ?",
                    (source_record_id,),
                ).fetchone()

                if existing is None:
                    cursor = connection.execute(
                        """
                        INSERT INTO search_sources (
                            source_kind, document_id, browser_source_id,
                            context_id, captured_at, content_truncated,
                            metadata_json
                        )
                        VALUES (?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            source_metadata.kind,
                            document_id,
                            browser_source_id,
                            context_id,
                            source_metadata.captured_at,
                            int(source_metadata.content_truncated),
                            metadata_json,
                        ),
                    )
                    search_source_id = int(cursor.lastrowid)
                else:
                    search_source_id = int(existing["id"])
                    connection.execute(
                        """
                        UPDATE search_sources
                        SET context_id = ?, captured_at = ?,
                            content_truncated = ?, metadata_json = ?
                        WHERE id = ?
                        """,
                        (
                            context_id,
                            source_metadata.captured_at,
                            int(source_metadata.content_truncated),
                            metadata_json,
                            search_source_id,
                        ),
                    )
                    connection.execute(
                        "DELETE FROM search_chunks WHERE search_source_id = ?",
                        (search_source_id,),
                    )

                for index, chunk in enumerate(chunks):
                    semantic_data_id = chunk.semantic_data_id
                    vector = None
                    if embeddings is not None:
                        semantic_data_id = str(uuid.uuid4())
                        vector = [float(value) for value in embeddings[index]]

                    connection.execute(
                        """
                        INSERT INTO search_chunks (
                            id, search_source_id, chunk_index, text,
                            semantic_data_id
                        )
                        VALUES (?, ?, ?, ?, ?)
                        """,
                        (
                            chunk.id,
                            search_source_id,
                            chunk.chunk_index,
                            chunk.text,
                            semantic_data_id,
                        ),
                    )
                    if vector is not None:
                        connection.execute(
                            """
                            INSERT INTO semantic_embeddings (
                                semantic_data_id, chunk_id, model_name,
                                dimension, vector_json
                            )
                            VALUES (?, ?, ?, ?, ?)
                            """,
                            (
                                semantic_data_id,
                                chunk.id,
                                model_name,
                                len(vector),
                                json.dumps(vector),
                            ),
                        )

                return search_source_id
        finally:
            connection.close()


    @staticmethod
    def _search_instant(value: str) -> datetime:
        """Parse an ISO-8601 timestamp as an aware UTC instant."""
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except (TypeError, ValueError) as exc:
            raise ValueError("invalid ISO-8601 timestamp") from exc
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            raise ValueError("timestamp must include a timezone")
        return parsed.astimezone(timezone.utc)

    def search_records(
        self,
        *,
        keyword: str = "",
        process_name: str = "",
        source_type: str = "all",
        active_from: str | None = None,
        active_before: str | None = None,
        sort: str = "recent",
        limit: int = 20,
        privacy_policy=None,
    ) -> tuple[list[ContextRecord], bool]:
        """작업에 연결된 출처를 한 행으로 표시하고 독립 웹 자료는 출처 ID로 검색한다."""
        if source_type not in {"all", "web", "document", "pdf", "docx"}:
            raise ValueError("unsupported source_type")
        if sort not in {"recent", "oldest"}:
            raise ValueError("unsupported sort")
        if (
            isinstance(limit, bool)
            or not isinstance(limit, int)
            or not 1 <= limit <= 20
        ):
            raise ValueError("limit must be between 1 and 20")

        lower = self._search_instant(active_from) if active_from is not None else None
        upper = (
            self._search_instant(active_before)
            if active_before is not None
            else None
        )
        if lower is not None and upper is not None and lower >= upper:
            raise ValueError("active_from must be earlier than active_before")

        normalized_keyword = keyword.casefold()
        normalized_process = process_name.casefold()
        connection = self._connect()
        results: list[tuple[ContextRecord, datetime]] = []
        matched_ids: set[str] = set()
        try:
            # 링크가 있는 출처는 실제 작업의 후보로만 조회한다. 링크 없는 웹 자료는
            # 별도 ID로 남겨 같은 제목·주소의 다른 방문과 섞이지 않게 한다.
            rows = connection.execute(
                """
                WITH candidates(record_id, source_id) AS (
                    SELECT record_id, source_id FROM record_browser_sources
                    UNION ALL
                    -- 웹 주소를 차단해도 별도로 연결한 파일은 검색할 수 있다.
                    SELECT a.id, NULL FROM activity_records a
                    WHERE :include_activity AND (
                        a.original_file_path IS NOT NULL
                        OR EXISTS (SELECT 1 FROM record_document_sources d WHERE d.record_id = a.id)
                        OR NOT EXISTS (SELECT 1 FROM record_browser_sources b WHERE b.record_id = a.id)
                    )
                    UNION ALL
                    SELECT NULL, b.id FROM browser_source_records b
                    WHERE :include_standalone AND NOT EXISTS (
                        SELECT 1 FROM record_browser_sources link WHERE link.source_id = b.id
                    )
                )
                SELECT c.record_id, c.source_id, a.application, a.process_name, a.window_title,
                       a.started_at, a.ended_at, a.active_duration_ms, a.original_file_path,
                       COALESCE(d.original_file_path, d.file_path) AS file_path, d.file_type,
                       b.browser, b.url, b.page_title, b.captured_at, s.metadata_json
                FROM candidates c
                LEFT JOIN activity_records a ON a.id = c.record_id
                LEFT JOIN document_records d ON d.id = (
                    SELECT d2.id FROM record_document_sources link
                    JOIN document_records d2 ON d2.id = link.source_id
                    WHERE link.record_id = c.record_id ORDER BY d2.captured_at DESC, d2.id DESC LIMIT 1
                )
                LEFT JOIN browser_source_records b ON b.id = c.source_id
                LEFT JOIN search_sources s ON c.record_id IS NULL AND s.browser_source_id = b.id
                ORDER BY c.source_id DESC
                """,
                {"include_activity": source_type != "web", "include_standalone": source_type in {"all", "web"}},
            )
            for row in rows:
                standalone = row["record_id"] is None
                record_id = f"web-{row['source_id']}" if standalone else str(row["record_id"])
                if record_id in matched_ids:
                    continue

                application, process = row["application"], row["process_name"]
                title = row["window_title"]
                page = None
                if row["source_id"] is not None:
                    browser = row["browser"]
                    url = row["url"]
                    if (browser not in {"chrome", "edge"} or not isinstance(url, str)
                            or not url.lower().startswith(("http://", "https://"))):
                        continue
                    browser_app, browser_process = (
                        ("Google Chrome", "chrome.exe") if browser == "chrome"
                        else ("Microsoft Edge", "msedge.exe")
                    )
                    page_title = row["page_title"]
                    if privacy_policy:
                        url = privacy_policy.visible_browser_url(browser, url)
                        if url is None:
                            continue
                        page_title = privacy_policy.sanitize_title(page_title)
                    page = BrowserPage(browser, page_title, url)
                    if standalone:
                        application, process = browser_app, browser_process
                        title = _standalone_window_title(row["metadata_json"], page_title)
                if source_type == "web" and page is None:
                    continue
                if privacy_policy:
                    if privacy_policy.is_blocked(application, process):
                        continue
                    title = privacy_policy.sanitize_title(title)
                if normalized_process and process.casefold() != normalized_process:
                    continue
                if normalized_keyword not in title.casefold() and (
                    page is None or normalized_keyword not in page.page_title.casefold()
                ):
                    continue

                file_type = (row["file_type"] or "").lower().lstrip(".")
                document = (LocalDocument(row["file_path"], file_type)
                            if file_type in {"pdf", "docx"} and row["file_path"] else None)
                if source_type in {"document", "pdf", "docx"} and (
                    document is None or source_type not in {"document", file_type}
                ):
                    continue
                last_active = row["captured_at"] if standalone else row["ended_at"]
                instant = self._search_instant(last_active)
                if (lower is not None and instant < lower) or (upper is not None and instant >= upper):
                    continue

                # 같은 작업에 제목이 여러 번 수집되면 조건에 맞는 가장 최근 출처를 표시한다.
                # 기간·정렬·조회 개수는 출처 수집 시각이 아닌 작업의 마지막 활성 시각 기준이다.
                matched_ids.add(record_id)
                record = ContextRecord(
                    id=record_id, application=application, process_name=process, window_title=title,
                    started_at=row["captured_at"] if standalone else row["started_at"],
                    last_active_at=last_active, active_duration_ms=row["active_duration_ms"] or 0,
                    foreground_count=1, browser=page, document=document,
                    primary_material=PrimaryMaterial("web", page.url) if standalone and page else None,
                    original_file_path=(privacy_policy.visible_original_path(row["original_file_path"])
                                        if privacy_policy else row["original_file_path"]),
                )
                results.append((record, instant))
        finally:
            connection.close()

        # Stable tie-break: ID ascending even when timestamps are equal.
        results.sort(key=lambda item: item[0].id)
        results.sort(
            key=lambda item: item[1],
            reverse=(sort == "recent"),
        )
        has_more = len(results) > limit
        return [record for record, _ in results[:limit]], has_more

    def get_search_chunks(
        self,
        search_source_id: int,
    ) -> list[dict]:
        """Return search chunks in their original order."""
        if (
            isinstance(search_source_id, bool)
            or not isinstance(search_source_id, int)
        ):
            raise TypeError("search_source_id must be an integer")

        if search_source_id < 1:
            raise ValueError("search_source_id must be positive")

        connection = self._connect()

        try:
            rows = connection.execute(
                """
                SELECT
                    id,
                    search_source_id,
                    chunk_index,
                    text,
                    semantic_data_id
                FROM search_chunks
                WHERE search_source_id = ?
                ORDER BY chunk_index ASC
                """,
                (search_source_id,),
            ).fetchall()

            return [dict(row) for row in rows]

        finally:
            connection.close()

    def save_semantic_embedding(
        self,
        chunk_id: str,
        vector: list[float],
        model_name: str = "intfloat/multilingual-e5-small",
    ) -> str:
        """Save an embedding vector for an existing search chunk."""

        if not isinstance(chunk_id, str) or not chunk_id.strip():
            raise ValueError("chunk_id must not be empty")

        if not isinstance(model_name, str) or not model_name.strip():
            raise ValueError("model_name must not be empty")

        if not isinstance(vector, list):
            raise TypeError("vector must be a list")

        if len(vector) != 384:
            raise ValueError("embedding dimension must be 384")

        values = []

        for value in vector:
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise TypeError("embedding values must be numeric")

            if not math.isfinite(value):
                raise ValueError("embedding values must be finite")

            values.append(float(value))

        semantic_data_id = str(uuid.uuid4())
        vector_json = json.dumps(values)

        connection = self._connect()

        try:
            with connection:
                chunk = connection.execute(
                    "SELECT id FROM search_chunks WHERE id = ?",
                    (chunk_id,),
                ).fetchone()

                if chunk is None:
                    raise ValueError("search chunk does not exist")

                existing = connection.execute(
                    """
                    SELECT semantic_data_id
                    FROM semantic_embeddings
                    WHERE chunk_id = ?
                    """,
                    (chunk_id,),
                ).fetchone()

                if existing is not None:
                    semantic_data_id = existing["semantic_data_id"]

                    connection.execute(
                        """
                        UPDATE semantic_embeddings
                        SET
                            model_name = ?,
                            dimension = ?,
                            vector_json = ?
                        WHERE chunk_id = ?
                        """,
                        (
                            model_name,
                            len(values),
                            vector_json,
                            chunk_id,
                        ),
                    )
                else:
                    connection.execute(
                        """
                        INSERT INTO semantic_embeddings (
                            semantic_data_id,
                            chunk_id,
                            model_name,
                            dimension,
                            vector_json
                        )
                        VALUES (?, ?, ?, ?, ?)
                        """,
                        (
                            semantic_data_id,
                            chunk_id,
                            model_name,
                            len(values),
                            vector_json,
                        ),
                    )

                connection.execute(
                    """
                    UPDATE search_chunks
                    SET semantic_data_id = ?
                    WHERE id = ?
                    """,
                    (semantic_data_id, chunk_id),
                )

            return semantic_data_id

        finally:
            connection.close()


    def search_semantic_chunks(
        self,
        query_vector: list[float],
        *,
        model_name: str = "intfloat/multilingual-e5-small",
        process_name: str = "",
        source_type: str = "all",
        active_from: str | None = None,
        active_before: str | None = None,
        sort: str = "relevance",
        limit: int = 20,
        privacy_policy=None,
        answer_terms: frozenset[str] | None = None,
    ) -> tuple[list[dict], bool]:
        """필터를 통과한 조각을 정렬하고 AI 요청만 중복을 제외한 뒤 개수 제한을 적용한다."""
        if not isinstance(query_vector, list) or len(query_vector) != 384:
            raise ValueError("query_vector must contain 384 values")
        query_values = []
        for value in query_vector:
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise TypeError("query vector values must be numeric")
            if not math.isfinite(value):
                raise ValueError("query vector values must be finite")
            query_values.append(float(value))
        if source_type not in {"all", "web", "document", "pdf", "docx"}:
            raise ValueError("unsupported source_type")
        if sort not in {"relevance", "recent"}:
            raise ValueError("unsupported sort")
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 20:
            raise ValueError("limit must be between 1 and 20")
        normalized_process = process_name.strip().casefold()
        lower = self._search_instant(active_from) if active_from is not None else None
        upper = self._search_instant(active_before) if active_before is not None else None
        if lower is not None and upper is not None and lower >= upper:
            raise ValueError("active_from must be earlier than active_before")

        connection = self._connect()
        ranked: list[tuple[dict, float, datetime, str]] = []
        try:
            rows = connection.execute(
                """
                SELECT
                    c.id AS chunk_id,
                    c.chunk_index,
                    c.text AS chunk_text,
                    ss.source_kind,
                    ss.context_id,
                    ss.document_id,
                    ss.browser_source_id,
                    ss.captured_at AS source_captured_at,
                    ss.content_truncated,
                    ss.metadata_json,
                    e.model_name,
                    e.dimension,
                    e.vector_json,
                    a.active_duration_ms
                FROM search_chunks AS c
                JOIN search_sources AS ss ON ss.id = c.search_source_id
                JOIN semantic_embeddings AS e ON e.chunk_id = c.id
                LEFT JOIN activity_records AS a ON a.id = ss.context_id
                WHERE e.model_name = ? AND e.dimension = 384
                """,
                (model_name,),
            ).fetchall()

            for row in rows:
                try:
                    metadata = json.loads(row["metadata_json"] or "{}")
                    vector = json.loads(row["vector_json"])
                    if not isinstance(metadata, dict) or not isinstance(vector, list):
                        continue
                    if len(vector) != 384:
                        continue
                    vector_values = [float(value) for value in vector]
                    if not all(math.isfinite(value) for value in vector_values):
                        continue
                    query_norm = math.sqrt(sum(value * value for value in query_values))
                    vector_norm = math.sqrt(sum(value * value for value in vector_values))
                    if query_norm == 0 or vector_norm == 0:
                        continue
                    score = sum(
                        query_values[index] * vector_values[index]
                        for index in range(384)
                    ) / (query_norm * vector_norm)
                    if not math.isfinite(score) or score < MIN_SEMANTIC_SIMILARITY:
                        continue
                    kind = row["source_kind"]
                    if source_type == "web" and kind != "web":
                        continue
                    if source_type in {"document", "pdf", "docx"} and kind != "document":
                        continue

                    document_data = metadata.get("document")
                    browser_data = metadata.get("browser")
                    if kind == "document":
                        if not isinstance(document_data, dict) or browser_data is not None:
                            continue
                        file_type = str(document_data.get("file_type", "")).lower().lstrip(".")
                        if file_type not in {"pdf", "docx"}:
                            continue
                        if source_type in {"pdf", "docx"} and file_type != source_type:
                            continue
                        document = LocalDocument(
                            file_path=str(document_data.get("file_path", "")),
                            file_type=file_type,
                        )
                        browser = None
                    elif kind == "web":
                        if not isinstance(browser_data, dict) or document_data is not None:
                            continue
                        browser_name = browser_data.get("browser")
                        url = browser_data.get("url")
                        page_title = browser_data.get("page_title")
                        if browser_name not in {"chrome", "edge"}:
                            continue
                        if not isinstance(url, str) or not url.lower().startswith(("http://", "https://")):
                            continue
                        if privacy_policy is not None and privacy_policy.is_blocked_url(url):
                            continue
                        if not isinstance(page_title, str):
                            continue
                        browser = BrowserPage(
                            browser=browser_name,
                            page_title=page_title,
                            url=url,
                        )
                        document = None
                    else:
                        continue

                    application = str(metadata.get("application", ""))
                    process = str(metadata.get("process_name", ""))
                    title = str(metadata.get("window_title", ""))
                    if not application or not process:
                        continue
                    if privacy_policy is not None:
                        if privacy_policy.is_blocked(application, process):
                            continue
                        if privacy_policy.contains_sensitive_data(row["chunk_text"]):
                            continue
                        title = privacy_policy.sanitize_title(title)
                        if browser is not None:
                            try:
                                safe_url = privacy_policy.sanitize_browser_url(browser.url)
                            except ValueError:
                                continue
                            browser = BrowserPage(
                                browser=browser.browser,
                                page_title=privacy_policy.sanitize_title(browser.page_title),
                                url=safe_url,
                            )
                    if normalized_process and process.casefold() != normalized_process:
                        continue

                    started_at = str(metadata.get("started_at") or row["source_captured_at"])
                    last_active_at = str(metadata.get("last_active_at") or row["source_captured_at"])
                    instant = self._search_instant(last_active_at)
                    if lower is not None and instant < lower:
                        continue
                    if upper is not None and instant >= upper:
                        continue
                    context_id = row["context_id"]
                    record_id = (
                        f"web-{row['browser_source_id']}"
                        if kind == "web"
                        else str(context_id)
                    )
                    if kind == "document" and context_id is None:
                        continue
                    record = ContextRecord(
                        id=record_id,
                        application=application,
                        process_name=process,
                        window_title=title,
                        started_at=started_at,
                        last_active_at=last_active_at,
                        active_duration_ms=int(row["active_duration_ms"] or 0),
                        foreground_count=1,
                        browser=browser,
                        document=document,
                    )
                    hit = {
                        "chunk_id": row["chunk_id"],
                        "chunk_index": int(row["chunk_index"]),
                        "preview": str(row["chunk_text"])[:SEMANTIC_PREVIEW_LENGTH],
                        "similarity": max(-1.0, min(1.0, score)),
                        "record": record,
                        "content_truncated": bool(row["content_truncated"]),
                        "context_id": str(context_id) if context_id is not None else None,
                        "source": SourceMetadata(
                            kind, application, process, title, started_at, last_active_at,
                            row["source_captured_at"], bool(row["content_truncated"]), browser, document,
                            metadata.get("original_file_path"),
                        ),
                    }
                    # AI 질문에서만 근소한 유사도 차이를 본문 일치로 보완한다. 반환 점수는 그대로 둔다.
                    if answer_terms:
                        text = row["chunk_text"].casefold()
                        score += min(3, sum(term in text for term in answer_terms)) * 0.01
                    ranked.append((hit, score, instant, row["chunk_text"]))
                except (KeyError, TypeError, ValueError, json.JSONDecodeError):
                    # A malformed legacy snapshot must not break other search hits.
                    continue
        finally:
            connection.close()

        if sort == "recent":
            ranked.sort(key=lambda item: item[0]["chunk_id"])
            ranked.sort(key=lambda item: item[2], reverse=True)
        else:
            ranked.sort(key=lambda item: item[0]["chunk_id"])
            ranked.sort(key=lambda item: item[1], reverse=True)
        if answer_terms is None:
            # 일반 본문 검색에는 같은 페이지의 방문별 작업과 연결 정보를 모두 유지한다.
            return [item[0] for item in ranked[:limit]], len(ranked) > limit

        # 600자 미리보기 뒤에만 차이가 있어도 별도 근거다. 원문은 밖으로 반환하지 않는다.
        seen: set[tuple[str, str]] = set()
        hits: list[dict] = []
        for hit, _, _, text in ranked:
            key = answer_passage_key(hit["record"], text)
            if key in seen:
                continue
            if len(hits) == limit:
                return hits, True
            seen.add(key)
            hits.append(hit)
        return hits, False

    def get_search_chunk_text(self, chunk_id: str) -> str | None:
        """기존 본문 조회는 같은 근거에서 텍스트만 반환한다."""
        passage = self.get_answer_passage(chunk_id)
        return passage[0] if passage is not None else None

    def get_answer_passage(self, chunk_id: str) -> tuple[str, str | None] | None:
        """근거 본문과 원본 경로 없이 업로드한 문서의 실제 제출 파일명을 함께 읽는다."""
        if not isinstance(chunk_id, str) or not chunk_id.strip():
            raise ValueError("chunk_id must not be empty")

        if len(chunk_id) > 128:
            raise ValueError("chunk_id is too long")

        connection = self._connect()

        try:
            row = connection.execute(
                """
                SELECT c.text, CASE WHEN d.original_file_path IS NULL THEN d.file_name END AS upload_name
                FROM search_chunks AS c
                JOIN search_sources AS s
                    ON s.id = c.search_source_id
                LEFT JOIN document_records AS d ON d.id = s.document_id
                WHERE c.id = ?
                """,
                (chunk_id,),
            ).fetchone()

            if row is None:
                return None

            return str(row["text"]), row["upload_name"]

        finally:
            connection.close()

    def get_semantic_embedding(
        self,
        chunk_id: str,
    ) -> dict | None:
        """Return the stored embedding for a search chunk."""

        if not isinstance(chunk_id, str) or not chunk_id.strip():
            raise ValueError("chunk_id must not be empty")

        connection = self._connect()

        try:
            row = connection.execute(
                """
                SELECT
                    semantic_data_id,
                    chunk_id,
                    model_name,
                    dimension,
                    vector_json
                FROM semantic_embeddings
                WHERE chunk_id = ?
                """,
                (chunk_id,),
            ).fetchone()

            if row is None:
                return None

            result = dict(row)
            result["vector"] = json.loads(result.pop("vector_json"))

            return result

        finally:
            connection.close()
