# Phase 6 暗手参考包（仅离线开发）

从 [已有审核记录](https://github.com/shentianzhen1/Huian-Mahjong/blob/8e14cc2fc726bf41d74ae43b348047c4d5127e67/dataset/tiles_runtime_v0_2/labels.jsonl)
原样取出五条 development_prototype_only 标注及对应牌面 PNG。未重新标注、未用模型推断。
sha256 是原录像摘要，asset_sha256 是裁图摘要。三个录像片段按
[原对局登记](../2026-10-01/concealed_template_match_lineage.development.json)
只算一场 reviewed_match_2026_09_19_eight_hand，不能互测。

| 统计口径 | 结果 |
| --- | --- |
| 参考包自身 | 二万、六万、北、三筒、八筒各 1 张；有两个参考对局的牌种为 0 |
| 与原库按牌种取并集（仅盘点） | 暗手 27 → 30 种，新增二万、六万、北；全区域 33 → 34 种 |
| 原 117 张主评估 | 不加入任何参考或查询，不重算准确率 |
| 原 22 张不可评分项 | 新覆盖 0；六万缺摸牌区、北缺金牌区，不能用暗手替代 |

二万仍缺第二场已批准且有对应像素的暗手图。
[9 月 26 日两条标注](../2026-10-08/reviewed_tile_intake_staging_20260926_m2.jsonl)
来自同帧，缺匹配哈希的 PNG；另一个分辨率的试验包未获模板批准，不能换图套用标注。
10 月 3 日是[该对照的评估对局](../2026-10-08/m2_20260926_cross_match_template_ab_v0_1.json)，不反用。
公开牌、金皮专用图和原评估集均未进入参考包。

本目录独立于运行库及自动加载的 labels_reviewed_additions。后续使用须先按原录像
SHA 查原对局（含不同编码和分段），排除同局或独立性未确认的查询；尤其
[旧来源登记](../2026-10-13/development_asset_intake_v0_1.json) 中的 UNKNOWN 不能当作独立证据。
不是盲测或晋级证据，safe_for_hint=false，safe_for_executor=false。

在仓库根目录复核：`python -B -m unittest discover -s tests -p test_phase6_hand_support.py`。
