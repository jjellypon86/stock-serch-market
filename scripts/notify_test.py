"""텔레그램 알림 연결 테스트 — 시크릿 설정이 맞는지 한 줄만 보내 본다. 결과(성공/실패)만 출력하고 내용·토큰은 출력하지 않는다."""

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from notify import send_telegram


def main() -> None:
    if not os.environ.get("TELEGRAM_BOT_TOKEN") or not os.environ.get("TELEGRAM_CHAT_ID"):
        print("[notify_test] TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID 시크릿이 설정되지 않았습니다.")
        sys.exit(1)
    ok = send_telegram("알림 테스트: 이 메시지가 보이면 텔레그램 알림이 정상입니다. (K-Quant Tracker)")
    print(f"[notify_test] 전송 {'성공' if ok else '실패'}")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
