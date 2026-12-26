"""파일 바꿔치기. 윈도우에서 백신·동기화 프로그램이 잠깐 파일을 잡고 있으면 기다렸다 다시 한다."""
from __future__ import annotations

import os
import time

WAITS = (0.1, 0.3, 1, 2, 4, 8)


def replace(src, dst) -> None:
    for wait in WAITS:
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            time.sleep(wait)
    os.replace(src, dst)
