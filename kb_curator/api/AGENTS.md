# API 模块 — FastAPI 路由层

## 文件

| 文件 | 说明 |
|------|------|
| `deps.py` | FastAPI 依赖注入 + JWT Token 认证（`get_current_user`, `UserDep`, `SessionDep`） |
| `routes/system.py` | `/health` + `/ready` |
| `routes/auth.py` | `/auth/token` (JWT 签发) |
| `routes/knowledge_bases.py` | `/knowledge-bases` (知识库管理 CRUD) |
| `routes/entries.py` | `/knowledge-bases/{kb_id}/entries` + `/search` + `/count` |
| `routes/sources.py` | `/knowledge-bases/{kb_id}/sources` + `/poll` |
| `routes/events.py` | `/knowledge-bases/{kb_id}/events` |
| `routes/conflicts.py` | `/knowledge-bases/{kb_id}/conflicts` |
| `routes/reviews.py` | `/knowledge-bases/{kb_id}/reviews` + `/decisions` |
| `routes/quality.py` | `/knowledge-bases/{kb_id}/quality` |
| `routes/knowledge_graph.py` | `/knowledge-bases/{kb_id}/graph` (实体/关系/统计) |
| `routes/agent.py` | `/agent` (Agent 触发/恢复/状态) |

## API 路由

- `/system` — 健康检查
- `/auth` — Token 认证 (JWT 签发)
- `/knowledge-bases` — 知识库管理 (list/create/get/delete)
- `/knowledge-bases/{kb_id}/entries` — 知识条目 CRUD + 语义搜索
- `/knowledge-bases/{kb_id}/sources` — 数据源管理 CRUD + 手动轮询
- `/knowledge-bases/{kb_id}/events` — 变更事件
- `/knowledge-bases/{kb_id}/conflicts` — 冲突管理
- `/knowledge-bases/{kb_id}/reviews` — 审核任务 CRUD + 决策提交
- `/knowledge-bases/{kb_id}/quality` — 质量巡检
- `/knowledge-bases/{kb_id}/graph` — 知识图谱查询 (实体/关系/统计)
- `/knowledge-bases/{kb_id}/tasks` — 后台处理队列、任务详情、计数和重试
- `/agent` — Agent 触发/恢复

## sources.py 特殊逻辑

- `POST /knowledge-bases/{kb_id}/sources` — 已启用的源和首次扫描任务同一事务提交，由后台执行器调用 `poll_data_source(create_entries=True)`
- `POST /knowledge-bases/{kb_id}/sources/poll` — 手动轮询所有 enabled 数据源

## 认证

- `deps.py`: `get_current_user` 依赖，支持 JWT Bearer Token 验证
- `UserDep` 类型注解，`auth.enabled=False` 时自动跳过认证
- `SessionDep` = `Annotated[AsyncSession, Depends(get_session)]`

## 版本与运营接口

以下路径均以 `/api/v1/knowledge-bases/{kb_id}` 开头。

- `GET /entries` 支持 `keyword`、`source_id`、`processing`、`updated_from` 和 `updated_to`。时间范围左闭右开，使用 UTC。`POST /entries/batch` 接受 `ids` 和 `action`，最多 200 条，可取 `activate`、`archive` 或 `process`。
- `GET /entries/{id}/versions` 仅返回历史目录。`GET /entries/{id}/versions/{version}` 读取快照。`POST /entries/{id}/versions/{version}/restore` 必须提供查询参数 `expected_version`。`PATCH /entries/{id}` 可在请求体传入同名字段。
- `POST /entries/{id}/proposals` 接受 `expected_version` 与 `content`。`GET /reviews/{id}/context` 提供审核前后的正文。过期修订写回返回 409。
- `GET /trends?days=7` 支持 1 至 90 天。`POST /feedback` 以知识库和消息 ID 去重。`GET /graph/explore` 查询子图，`POST /graph/entities/{entity_id}/merge?duplicate_id=...` 合并重复实体。
