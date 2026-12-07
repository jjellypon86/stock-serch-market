"""
텔레그램 알림 — 사용자에게만 가는 비공개 채널이므로 후보 종목명을 보낼 수 있다.

- 환경변수 TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID(GitHub Actions 시크릿)로 동작하고, 없으면 조용히 건너뛴다.
  알림 실패가 배치 자체를 실패시키지 않도록 예외를 삼키고 결과만 bool로 반환한다.
- 공개 저장소의 Actions 로그에 남지 않도록 메시지 본문·토큰·예외 메시지는 절대 출력하지 않는다(예외는 종류만).
"""

from __future__ import annotations

import os
import time

import requests

_MAX_LEN = 4000  # 텔레그램 한 메시지 최대 4096자 — 여유를 두고 분할


def _split(text: str) -> list[str]:
    chunks: list[str] = []
    current = ""
    for line in text.split("\n"):
        while len(line) > _MAX_LEN:  # 한 줄이 너무 길면 강제 분할
            if current:
                chunks.append(current)
                current = ""
            chunks.append(line[:_MAX_LEN])
            line = line[_MAX_LEN:]
        if len(current) + len(line) + 1 > _MAX_LEN:
            chunks.append(current)
            current = line
        else:
            current = f"{current}\n{line}" if current else line
    if current:
        chunks.append(current)
    return chunks


def send_telegram(text: str, as_html: bool = False, silent: bool = False) -> bool:
    """
    텔레그램으로 전송. 설정이 없거나 실패하면 False (배치를 중단시키지 않음).
    as_html: <b>·<a> 서식 사용(태그는 한 줄 안에서 닫아야 분할해도 깨지지 않음), silent: 알림음 없이 전송
    """
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat_id or not text.strip():
        return False
    for chunk in _split(text):
        data = {"chat_id": chat_id, "text": chunk, "disable_web_page_preview": "true"}
        if as_html:
            data["parse_mode"] = "HTML"
        if silent:
            data["disable_notification"] = "true"
        try:
            time.sleep(1.1)  # 같은 대화방에는 초당 1건 정도가 한도
            resp = requests.post(f"https://api.telegram.org/bot{token}/sendMessage", data=data, timeout=15)
            if resp.status_code == 429:  # 한도 초과 시 안내된 시간만큼 기다린 뒤 한 번 더
                time.sleep(int(resp.json().get("parameters", {}).get("retry_after", 5)) + 1)
                resp = requests.post(f"https://api.telegram.org/bot{token}/sendMessage", data=data, timeout=15)
        except Exception as e:  # 예외 메시지에 토큰이 든 URL이 들어갈 수 있어 종류만 출력
            print(f"[notify] 전송 실패: {type(e).__name__}")
            return False
        if not resp.ok:
            print(f"[notify] 텔레그램 응답 오류: HTTP {resp.status_code}")
            return False
    return True
