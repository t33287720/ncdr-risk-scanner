"""CSV 額外欄位（分類、負責人…）的輸出輔助：純函式，不依賴網路。"""

_FORMULA_START = ('=', '+', '-', '@', '\t', '\r')


def safe_cell(value):
    """避免輸出 CSV 被 Excel 當成公式執行：以 = + - @ 開頭的值前面加單引號。"""
    s = '' if value is None else str(value)
    return "'" + s if s.startswith(_FORMULA_START) else s


def extra_columns(results, reserved):
    """回傳 [(原欄位名, 輸出欄名)]：依出現順序收集各筆 extra 的欄位；與既有欄名重複時加「（自訂）」。"""
    cols, seen = [], set()
    for r in results:
        for key in (r.get('extra') or {}):
            if key in seen:
                continue
            seen.add(key)
            label = key + '（自訂）' if key in reserved else key
            cols.append((key, label))
    return cols
