"""사용자 URL·제목·본문을 출력하지 않고 브라우저 수집 단계별 행 개수만 진단한다."""

import argparse
import sqlite3
from pathlib import Path


def table_exists(connection: sqlite3.Connection, name: str) -> bool:
    row = connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
    ).fetchone()
    return row is not None


def count(connection: sqlite3.Connection, query: str) -> int:
    return int(connection.execute(query).fetchone()[0])


def main() -> int:
    parser = argparse.ArgumentParser(description="웹 출처 수집 상태를 개인정보 없이 진단합니다.")
    parser.add_argument(
        "--db-path",
        type=Path,
        default=Path.home() / ".contexttrace" / "activity.db",
        help="ContextTrace SQLite DB 경로",
    )
    args = parser.parse_args()
    path = args.db_path.expanduser()
    if not path.is_file():
        print("DB 파일을 찾지 못했습니다.")
        return 2

    uri = f"{path.resolve().as_uri()}?mode=ro"
    try:
        connection = sqlite3.connect(uri, uri=True)
        connection.row_factory = sqlite3.Row
        with connection:
            print("웹 수집 진단 (개인정보 본문·URL·제목은 출력하지 않음)")
            browser_activity_query = (
                "SELECT COUNT(*) FROM activity_records "
                "WHERE lower(process_name) IN ('chrome.exe','msedge.exe')"
            )
            browser_activity = count(connection, browser_activity_query)
            print(f"브라우저 작업 기록: {browser_activity}")
            for table, label in (
                ("browser_source_records", "웹 주소/제목 메타데이터"),
                ("browser_content_records", "웹 본문"),
                ("record_browser_sources", "작업과 웹 출처 연결"),
                ("search_sources", "검색 원본"),
                ("search_chunks", "검색 청크"),
                ("semantic_embeddings", "의미 검색 벡터"),
            ):
                table_count = (
                    count(connection, f"SELECT COUNT(*) FROM {table}")
                    if table_exists(connection, table)
                    else 0
                )
                print(f"{label}: {table_count}")
            if table_exists(connection, "search_sources"):
                web_sources = count(
                    connection,
                    "SELECT COUNT(*) FROM search_sources WHERE source_kind='web'",
                )
                print(f"웹 검색 원본: {web_sources}")
                if table_exists(connection, "search_chunks"):
                    web_chunks = count(connection, """
                        SELECT COUNT(*) FROM search_chunks c
                        JOIN search_sources s ON s.id=c.search_source_id
                        WHERE s.source_kind='web'
                    """)
                    print(f"웹 검색 청크: {web_chunks}")
                if table_exists(connection, "semantic_embeddings"):
                    web_vectors = count(connection, """
                        SELECT COUNT(*) FROM semantic_embeddings e
                        JOIN search_chunks c ON c.id=e.chunk_id
                        JOIN search_sources s ON s.id=c.search_source_id
                        WHERE s.source_kind='web'
                    """)
                    print(f"웹 의미 검색 벡터: {web_vectors}")
        connection.close()
    except (OSError, sqlite3.Error) as error:
        print(f"DB를 읽지 못했습니다: {type(error).__name__}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
