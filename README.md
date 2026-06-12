# YouTube Downloader

Django, HTMX polling, SQLite, yt-dlp, ffmpeg 기반의 개인용 YouTube MP3/MP4 다운로더입니다.

## 실행

```bash
docker compose up --build
```

브라우저에서 `http://localhost:8000`으로 접속합니다.

## 기능

- URL 분석 후 MP4 사용 가능 해상도 표시
- MP3 음질 선택: 128, 192, 320 kbps
- MP4 화질 선택: 영상별 해상도 또는 최고화질
- HTMX polling으로 작업 진행률 표시
- 다운로드 파일 영구 보관, 다운로드, 삭제

## 로컬 개발

```bash
python3 -m venv .venv
. .venv/bin/activate
pip install -r requirements-dev.txt
python manage.py migrate
DJANGO_DEBUG=1 python manage.py runserver
```

`ffmpeg`가 시스템에 설치되어 있어야 실제 변환과 병합이 동작합니다.

