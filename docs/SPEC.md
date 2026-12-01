# 咖啡机急修履约召回接口契约

## 请求与状态

`at`、`starts`、`ends` 使用同一时钟的整数秒，区间包含开始、不包含结束。`region` 与 `roles` 由运营入口提供。`actor` 表示业务主体，`request_id` 是一次决定的幂等键，在同一个激活代际内必须绑定相同请求体。

`records[]` 是登记的完整修订，含 `key`、`revision`、`title`、`body`、有效区间、敏感角色、展示分组、标签、分面和业务属性。删除写入 `remove[]`，元素只需业务键和新修订号。发版、回滚和实时冻结均比较 `expected_epoch`。固定 `version` 标识内容版本，`epoch` 则在激活内容版本或实时冻结变化时前进。

## 决策

- 半开预约窗口校验时长、当地禁派时段及履约兼容性。
- 标题、标记、分面独立召回，按有并列处理的 RRF 合并。
- 每个来源仅取最新有效观测，由中位数和 MAD 统计预计负载。在线得分是候选相关性与信号权重之积。`signals.origins` 声明各信号来源及退化原因计数。
- 搜索备件和转接件的最短可用路径，并合并到店时限。通过的条目在 `operator_check` 证据中附带该场景的计算结果。
- 按相关性、覆盖和截止时点重排，候选上限按品类约束。候选分数必须有限，`selection_metrics` 来自当前可见集合及最终展示条目。

## 返回状态

- `ready` 返回可执行的条目，`no_match` 返回空列表和解释字段。
- 发布回执中的 `rejected` 标识未进入状态的坏行，歧义变更与陈旧输入分别返回 422 与 409。
- 不可见的条目由后台在召回前排除。实时冻结在回滚时继续生效。已提交的决定可以通过原来相同条件重试，当前登记代际变化后使用新状态重新求值。

## 连续清单与改判（分页）

召回默认只回一批；当选择策略 `selection.pageable=true` 且请求带 `pageable: true` 与 `request_id` 时，`/recall-repair` 改为交付**连续清单**。

- 首页把当次全链路召回的全部合格候选按规范序冻结成服务端页账，`paging.bound` 同时绑定工单 `request_id`、激活代际 `epoch`、内容 `version` 与每页条数 `page_size`（取 `limit` 与策略 `request_cap` 的较小值）。响应只返回第一页，并在 `paging.next_cursor` 给出不透明 HMAC 游标；名单本体保存在服务端，游标只携带定位信息，篡改即返回 400。
- 续页在同一请求体上附带 `cursor`。系统校验工单与每页条数一致、游标未乱序（冲突分别返回 409），随后**不重排**，只对冻结名单切片。激活代际前进（发布、回滚、实时冻结）不报错：冻结顺序保持不变，系统用当前快照对尚未交付的候选重新改判，并在 `paging.generation_drifted` 标注。
- 改判：停办、撤资质、实时冻结、负载或履约变化导致失效的候选进入 `paging.withdrawn`，给出原因与 `replacement` 去向——同组有排队候选时为 `PENDING_REPLACEMENT` 并列出候选，否则为 `NO_REPLACEMENT`。合格候选跨页无重无漏：已交付键记入 `delivered_keys` 不再出现，冻结名单与溢出队列覆盖全部合格候选。
- 分组上限 `group_cap` 跨页累计于 `paging.group_spending`，达到上限的候选转入溢出队列；只有同组已交付项被撤下、名额释放后，溢出候选才能补位。始终无法获得名额的候选在清单终结时进入 `paging.capped`，原因 `GROUP_CAP_EXHAUSTED_ACROSS_PAGES`。
- 急单前插由系统裁决：仅当溢出候选剩余时限（`ends-at`）不超过 `selection.urgent_horizon` 且确有撤下释放出的空位时才前插，条目带 `page_note=URGENT_ARRIVAL_COMMITMENT` 并计入 `paging.promotions`；不满足时限或空位的候选保留在队列并在 `paging.deferred` 说明，绝不挤掉本可赶上的队伍。
- 游标绑定的页账持久化在状态目录，进程重启后旧游标仍可继续。`paging.exhausted=true` 且 `next_cursor=null` 表示连续清单终结，撤下项不占用页、不会产生空页。未开启 `pageable` 的策略携带游标或分页请求一律返回 `PAGING_UNSUPPORTED`。

## 本地样本

`register.json` 初始化在班记录以及策略，`request.json` 重放列明机型、插接件和停机时长的急修工单，`late_changes.json` 同时携带修订、撤回和期限上下界颠倒的坏行。`hold.json` 适合交接时临时冻结备用项。
