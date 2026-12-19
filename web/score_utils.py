"""綜合風險分數與排名：純函式，不依賴 Flask，方便單獨測試。

計分規則（自訂、非官方，僅供排序參考）：
- 各欄位等級 第一級=1 … 第五級=5。
- 淹水取淹水各欄位的最高等級；坡地取坡地各欄位的最高等級。
- 兩者都有資料時各占 50%；只有其中一類有資料時以該類計算。
- 分數 = (加權等級 − 1) ÷ 4 × 100，範圍 0–100；沒有任何等級資料（如查詢失敗）則不計分。
"""

LEVEL_NUM = {'第一級': 1, '第二級': 2, '第三級': 3, '第四級': 4, '第五級': 5}
FLOOD_COLS = ['淹水風險', '淹水危害度', '淹水脆弱度', '淹水危害脆弱度', '淹水暴露度']
LAND_COLS = ['坡地危害度', '坡地危害脆弱度']
SCORE_COL = '綜合風險分數'
RANK_COL = '綜合風險排名'
NOTE = '綜合分數為自訂加權（淹水、坡地各 50%，各取最高等級換算 0–100），非官方指標，僅供排序參考。'


def _max_level(row, cols):
    levels = [LEVEL_NUM.get((row.get(c) or '').strip(), 0) for c in cols]
    if not (row.get(cols[0]) or '').strip() and cols is FLOOD_COLS:
        levels.append(LEVEL_NUM.get((row.get('風險等級') or '').strip(), 0))
    return max(levels)


def risk_score(row):
    """回傳 0–100 的整數分數；沒有可用等級時回傳 None。"""
    flood, land = _max_level(row, FLOOD_COLS), _max_level(row, LAND_COLS)
    parts = [v for v in (flood, land) if v]
    if not parts:
        return None
    return round((sum(parts) / len(parts) - 1) / 4 * 100)


def score_rows(rows):
    """回傳與 rows 同順序的 [(分數或 None, 排名或 None)]；同分同名次，無分數者無名次。"""
    scores = [risk_score(r) for r in rows]
    valid = sorted((s for s in scores if s is not None), reverse=True)
    out = []
    for s in scores:
        out.append((s, valid.index(s) + 1 if s is not None else None))
    return out


def add_score_columns(rows):
    """回傳加上分數與排名欄位的新列（不修改原資料），供 CSV 匯出。"""
    return [dict(r, **{SCORE_COL: '' if s is None else s, RANK_COL: '' if k is None else k})
            for r, (s, k) in zip(rows, score_rows(rows))]
