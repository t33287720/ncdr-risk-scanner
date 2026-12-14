# coding: utf-8
"""分析進度欄位用的純函式（不依賴網路，方便單元測試）。"""

WRITE_EVERY = 5  # 每查完幾個地點寫一次 job 檔，降低 I/O


def build_progress(done, total, elapsed):
    """回傳 {done, total, eta}；eta 為預估剩餘秒數，尚無法估算時為 None。"""
    eta = None
    if done > 0 and total > done and elapsed > 0:
        eta = int(round(elapsed / done * (total - done)))
    elif total and done >= total:
        eta = 0
    return {'done': done, 'total': total, 'eta': eta}


def should_write(done, total, every=WRITE_EVERY):
    """每 every 個、或最後一個時寫入進度。"""
    return done > 0 and (done % every == 0 or done == total)
