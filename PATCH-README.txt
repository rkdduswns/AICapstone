ContextTrace 기능 수정 패치

1. 이 ZIP을 AICapstone 프로젝트 루트(C:\Users\rkdgo\AICapstone)에 압축 해제하고 같은 경로의 파일을 덮어씁니다.
2. Chrome 확장 프로그램과 Native Messaging 설정은 변경하지 않습니다.
3. 클립보드 기록은 개인정보 보호 탭에서 사용자가 직접 켜야 합니다. 기본 꺼짐은 개인정보 보호를 위한 의도된 동작입니다.
4. Windows 소스 환경의 첫 자동 준비:
   powershell -NoProfile -ExecutionPolicy Bypass -File .\tools\setup_windows.ps1
   이미 Python 가상환경이 있으면 재사용합니다. Ollama와 qwen2.5:3b, E5 모델을 준비하고 Client를 실행합니다.
5. Ollama만 필요한 EXE 배포본에서는:
   powershell -NoProfile -ExecutionPolicy Bypass -File .\setup_ollama_windows.ps1
6. 웹 출처 필터가 비어 있으면:
   .\.venv\Scripts\python.exe .\tools\diagnose_web_records.py
   이 도구는 URL·제목·본문 없이 테이블별 개수만 출력합니다.
7. 검사:
   .\.venv\Scripts\python.exe -m ruff check src tests
   .\.venv\Scripts\python.exe -m pytest -q tests\backend\test_client_integration.py tests\backend\test_privacy_persistence.py tests\backend\test_search_api.py tests\backend\test_semantic_search_api.py tests\backend\test_browser_indexing_api.py tests\backend\test_ollama_answer_generator.py tests\backend\test_search_indexer.py tests\backend\test_rag_service.py
   .\.venv\Scripts\python.exe -m pytest -q

Ollama 설치 및 모델 다운로드에는 인터넷 연결과 디스크 공간이 필요합니다.
