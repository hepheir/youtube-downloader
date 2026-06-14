# YouTube Downloader

Django, HTMX polling, SQLite, yt-dlp, ffmpeg 기반의 개인용 YouTube MP3/MP4 다운로더입니다.

<img width="2552" height="2108" alt="image" src="https://github.com/user-attachments/assets/5bc9e330-092c-45ff-b2a7-3e0f2fd8c084" />


## 실행

```bash
docker compose up --build
```

브라우저에서 `http://localhost`으로 접속합니다.

개발 중 파일 변경을 컨테이너에 자동 반영하려면 다음처럼 실행합니다.

```bash
docker compose up --watch
```

## 기능

- URL 분석 후 MP4 사용 가능 해상도 표시
- MP3 음질 선택: 128, 192, 320 kbps
- MP4 화질 선택: 영상별 해상도 또는 최고화질
- YouTube Live MP4 녹화: 현재부터, 시작 대기, 처음부터, 몇 분 전부터 녹화
- 진행 중인 라이브 녹화 중간 저장
- HTMX polling으로 작업 진행률 표시
- 다운로드 파일 영구 보관, 다운로드, 삭제
