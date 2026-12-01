# 咖啡机急修履约召回的模块与故障回归

- 领域：AI/ML - 搜索与推荐
- 连锁门店急修调度员根据列明机型、插接件和停机时长的急修工单生成绕过禁派组合的可到店抢修清单。

## 功能模块

| 模块 | 操作 | 入口 | 核心文件 | 测试 |
| --- | --- | --- | --- | --- |
| M1 repair_releases | 增量登记、发布、回滚并记录当前激活代际 | `POST /releases` | `src/brewrescue/repair_releases/contracts.py`  `src/brewrescue/repair_releases/service.py` | `tests/test_repair_releases.py` |
| M2 parts_recall | 标题、标记、分面独立召回，按有并列处理的 RRF 合并 | `POST /recall-repair` | `src/brewrescue/parts_recall/contracts.py` `src/brewrescue/parts_recall/rank_fusion.py` `src/brewrescue/parts_recall/service.py` | `tests/test_parts_recall.py` |
| M3 technician_load | 每个来源仅取最新有效观测，由中位数和 MAD 统计预计负载 | `POST /recall-repair` | `src/brewrescue/technician_load/contracts.py` `src/brewrescue/technician_load/load_estimator.py` `src/brewrescue/technician_load/service.py` | `tests/test_technician_load.py` |
| M4 dispatch_window | 半开预约窗口校验时长、当地禁派时段及履约兼容性 | `POST /recall-repair` | `src/brewrescue/dispatch_window/contracts.py` `src/brewrescue/dispatch_window/time_grid.py` `src/brewrescue/dispatch_window/service.py` | `tests/test_dispatch_window.py` |
| M5 repair_mix | 按相关性、覆盖和截止时点重排，候选上限按品类约束 | `POST /recall-repair` | `src/brewrescue/repair_mix/contracts.py` `src/brewrescue/repair_mix/mix.py` `src/brewrescue/repair_mix/service.py` | `tests/test_repair_mix.py` |
| M6 visit_register | 记录决定与后续结果，按窗口查阅去重后的观测 | `GET /activity` | `src/brewrescue/visit_register/contracts.py`  `src/brewrescue/visit_register/service.py` | `tests/test_visit_register.py` |
| M7 connector_routes | 搜索备件和转接件的最短可用路径，并合并到店时限 | `POST /recall-repair` | `src/brewrescue/connector_routes/contracts.py` `src/brewrescue/connector_routes/connector_routes_rules.py` | `tests/test_connector_routes.py` |

## 边界回归

| 编号 | 故障 | 处理位置 | 测试 |
| --- | --- | --- | --- |
| TRAP-23 | 闭区间会重复纳入已经到期的记录 | `src/brewrescue/dispatch_window/service.py` | `tests/test_dispatch_window.py::TestVisibility::test_explicit_end_is_exclusive` |
| TRAP-26 | 陈旧激活代际覆盖新变动 | `src/brewrescue/repair_releases/service.py` | `tests/test_repair_releases.py::TestCatalog::test_adjacent_versions_compare_epoch` |
| TRAP-41 | 进程重启不能丢失已发布代际 | `src/brewrescue/repair_releases/service.py` | `tests/test_repair_releases.py::TestCatalog::test_commit_and_restart` |
| TRAP-42 | 未来报告与同一来源的旧报告不能拉低当班时长 | `src/brewrescue/technician_load/service.py` | `tests/test_technician_load.py::TestSignal::test_load_uses_point_in_time_reports` |
| TRAP-43 | 空查询无候选也有确定结果 | `src/brewrescue/parts_recall/service.py` | `tests/test_parts_recall.py::TestRetrieval::test_empty_request_distinct_from_dirty_row` |
| TRAP-50 | 通道量纲变更不应改变融合排名 | `src/brewrescue/parts_recall/service.py` | `tests/test_parts_recall.py::TestRetrieval::test_fusion_scale_invariance` |
| TRAP-53 | 加入其他候选不改变已存在候选的信号 | `src/brewrescue/technician_load/service.py` | `tests/test_technician_load.py::TestSignal::test_candidate_invariance_in_mixed_batch` |
| TRAP-54 | 修改字典后下游不复用上一份索引 | `src/brewrescue/parts_recall/service.py` | `tests/test_parts_recall.py::TestRetrieval::test_upstream_dictionary_replacement` |

发布安装同一个版本的索引、信号、限制与排序策略。服务以一次读取获得内容和实时限制，每张回执记录使用的版本与激活代际。
