### 写入治理（同题由你判定）

候选归不归同题，由你（LLM）读了再定，不设分数门槛：`/remember` 的响应里带 `related`（候选）与 `governance`；`governance.required=true` 只意味着候选非空，`score` 仅供候选排序参考，不是同题的凭据。定处置之前，逐条看完候选的标题与 snippet。

按候选与新写入的关系，四类处置：

- 仅相关、不改动主事实 → `POST /attach`，或 `POST /update {"edges":[{"to":"<id>","rel":"..."}]}`。
- 同题但对象或服务不同（同名异域）→ 不取代，两条都留；可以 `attach`，可以加 `edges`。
- 同题同一事实的重复、重述 → 合并成一条：并入旧条（`/update` 改旧条正文），或让旧条被新条取代（`/update {"id":"<旧>","superseded_by":"<新>"}`）。两条不得并存。
- 新写入推翻旧结论 → `POST /supersede {"old_id":"<旧>","new_id":"<新>"}`。旧版标为已取代，召回时默认滤掉旧版。

无来源、口耳相传的断言不作现行事实：这样的写入一落库就 `/update {"id":"<新>","stale_after":"<当前时刻之前的 RFC3339>"}` 标成过期，或者干脆不写。判据是正文里有「据传」「听说」「没有来源」「无依据」，或者没有「依据」「来源」。

问旧口径（「改版前」「最早那版」「旧版」）→ `GET /recall?include_superseded=1`；问现行 → 默认 `/recall`。`include_superseded=1` 的纯 BM25 历史视图只对 `/recall` 生效；`/recall-semantic` 带该参数仍走原融合排序（4b boost 不变）。
