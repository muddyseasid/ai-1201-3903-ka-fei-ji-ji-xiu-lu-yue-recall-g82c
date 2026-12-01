> 本地环境准备见 [RUNNING.md](RUNNING.md)。当前执行环境不提供 Docker，不要先尝试 `docker compose`。

# 咖啡机急修履约召回

连锁门店急修调度员在处理列明机型、插接件和停机时长的急修工单时，需要获得绕过禁派组合的可到店抢修清单。本服务包含样本登记、变更发布、查询裁决和运行回执，适合在本地进行班次重放。

## 运行演示

使用 Python 3.11。从项目根目录运行以下命令。

```sh
export PYTHONPATH=src
python3 -m brewrescue demo
python3 -m brewrescue demo --degraded
python3 -m unittest
```

第二条演示发布迟到修订、隔离坏行和撤回旧条目，输出前后决定、采用的版本和退化原因。演示使用临时目录。若环境已预置 pytest，可再运行 `pytest -q`。日常操作可用 `publish`、`hold`、`rollback`、`outcome` 和 `recall-repair` 子命令，参数接受 JSON 文件或标准输入。

## HTTP

```sh
docker compose up -d --build
curl -fsS http://127.0.0.1:18202/healthz
curl -fsS -H 'Content-Type: application/json' --data-binary @sample_data/register.json http://127.0.0.1:18202/releases
curl -fsS -H 'Content-Type: application/json' --data-binary @sample_data/request.json http://127.0.0.1:18202/recall-repair
```

`GET /routes` 列出入口。发布目录使用 WAL 模式的 SQLite，回执使用带锁的原子 JSON，容器将状态写入专用数据卷；宿主机端口仅监听本机。HTTP 面向受信任的运营调用方，角色声明由受信任的调用方提供，服务部署在受保护的本地网络中。调用方需先核验用户身份再传入相应角色。`GET /activity` 可查看代际和当天最近的决定编号。

## 连续清单与改判

普通召回只回一批。选择策略 `selection.pageable=true` 且请求带 `"pageable": true` 与 `request_id` 时，首页冻结整张有序合格名单并返回第一页与 HMAC 游标；后续页在同一请求体上带 `cursor` 续取，不重排、无重无漏。分组上限跨页累计，停办/撤资质/负载变化在续页改判撤下并说明替换去向，名额撤下后才释放；更急候选仅在剩余时限命中且有空位时由系统裁决前插。游标与页账持久化在状态目录，进程重启后仍可续页。

```sh
curl -fsS -H 'Content-Type: application/json' --data-binary @sample_data/paged_request.json http://127.0.0.1:18202/recall-repair
```

返回的 `paging` 块含 `bound`（工单/代际/每页条数）、`next_cursor`、`withdrawn`、`promotions`、`deferred`、`capped` 与 `group_spending`；契约细节见 [接口契约](docs/SPEC.md) 的「连续清单与改判」。

- [接口契约](docs/SPEC.md)
- [模块与故障回归](docs/DEPTH.md)
