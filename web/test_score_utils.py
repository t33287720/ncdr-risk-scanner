from score_utils import risk_score, score_rows, add_score_columns

LOW = {'淹水風險': '第一級', '淹水危害度': '第一級', '坡地危害度': '第一級'}
HIGH = {'淹水風險': '第五級', '坡地危害度': '第五級'}
FAIL = {'淹水風險': '查詢失敗', '坡地危害度': ''}

assert risk_score(LOW) == 0
assert risk_score(HIGH) == 100
assert risk_score(FAIL) is None
assert risk_score({'淹水風險': '第五級'}) == 100          # 只有淹水
assert risk_score({'淹水風險': '第五級', '坡地危害度': '第一級'}) == 50
assert risk_score({'風險等級': '第三級'}) == 50           # 舊格式
rows = [LOW, FAIL, HIGH, dict(HIGH)]
assert score_rows(rows) == [(0, 3), (None, None), (100, 1), (100, 1)]
out = add_score_columns(rows)
assert out[1]['綜合風險分數'] == '' and out[2]['綜合風險排名'] == 1 and '綜合風險分數' not in LOW
print('ok')
