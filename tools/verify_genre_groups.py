# 可复跑的 A1 验证命令：一次跑完覆盖率 + 接口形状断言
# 用法：.venv\Scripts\python.exe tools\verify_genre_groups.py
import json
import sys

sys.path.insert(0, '.')
from fastapi.testclient import TestClient
import app as hub
from core.genre_groups import GROUPS, FALLBACK, classify

c = TestClient(hub.app)
d = c.get('/api/facets').json()
g, gg = d['genres'], d['genre_groups']

# 1) 旧字段形状不变
assert len(g) == 268 and all(set(x) == {'name', 'count'} for x in g)
# 2) 分组全覆盖且无重复
flat = [i['name'] for b in gg for i in b['items']]
assert len(flat) == len(set(flat)) == len(g)
assert set(flat) == {x['name'] for x in g}
# 3) 组内 total 自洽
assert all(b['total'] == sum(i['count'] for i in b['items']) for b in gg)
# 4) 未归类必须为空（规则表应覆盖现有全部标签）
unclassified = [x['name'] for x in g if classify(x['name']) == FALLBACK]
assert not unclassified, f'未归类: {unclassified}'

print(f"PASS 旧字段 genres: {len(g)} 项，形状 {{name,count}} 未变")
print(f"PASS 分组覆盖: {len(gg)} 组 / {len(flat)} 标签，无重复无遗漏")
print(f"PASS 未归类标签: {len(unclassified)} 个")
print()
print(f"{'组名':<10}{'标签数':>6}{'条数合计':>10}")
for b in gg:
    print(f"{b['group']:<10}{len(b['items']):>6}{b['total']:>10}")
