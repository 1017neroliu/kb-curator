# Frontend 模块 — React 管理面板

## 技术栈

React 19 + TypeScript + Vite 8 + Ant Design 6 + TanStack Query + React Router 7

## 目录结构

```
src/
├── main.tsx               # 入口 (QueryClient + BrowserRouter)
├── App.tsx                # 路由配置 (10 个页面)
├── api/
│   ├── client.ts          # axios 实例 + JWT 拦截器 (401 自动跳转登录)
│   └── types.ts           # TypeScript 类型定义 (对应后端 Pydantic 模型)
├── hooks/
│   ├── useEntries.ts      # 知识条目 CRUD + 语义搜索
│   ├── useSources.ts      # 数据源 CRUD + 轮询
│   ├── useReviews.ts      # 审核任务 + 决策提交
│   ├── useEvents.ts       # 变更事件查询
│   ├── useQuality.ts      # 质量报告 + 触发巡检
│   ├── useKnowledgeBases.ts # 知识库管理 CRUD
│   └── useGraph.ts        # 知识图谱实体/关系/统计
├── layouts/
│   └── MainLayout.tsx     # 侧边栏导航 + 顶栏知识库选择器
├── pages/
│   ├── Dashboard.tsx      # 仪表盘 (统计卡片 + 质量评分 + 事件时间线)
│   ├── Entries.tsx        # 知识条目列表 + 语义搜索 + 新建 (操作列: 主按钮 + 下拉菜单)
│   ├── EntryDetail.tsx    # 条目详情 (Descriptions)
│   ├── Reviews.tsx        # 审核任务列表 + 决策表单 Modal
│   ├── Events.tsx         # 变更事件时间线 (按类型过滤)
│   ├── Sources.tsx        # 数据源管理 CRUD (启用/禁用切换 + 轮询按钮)
│   ├── Graph.tsx          # 图谱探索与实体管理
│   ├── Tasks.tsx          # 后台任务中心
│   ├── QA.tsx             # 本地多会话和反馈
│   └── Quality.tsx        # 质量报告列表 + 触发巡检 + 报告详情 (分页)
└── components/
    ├── SearchBar.tsx      # 语义搜索栏
    ├── DecisionForm.tsx   # 根据审核上下文显示决策与合并操作
    ├── EventTimeline.tsx  # 事件时间线
    └── QualityScore.tsx   # 质量评分仪表盘
```

## 设计约定

- 状态管理：TanStack Query 管理所有服务端状态，自动缓存和刷新
- API 客户端：axios 封装，自动附加 JWT token
- 代码分割：仪表盘直接加载，其余页面按路由懒加载
- Docker：Multi-stage build (node:20-alpine → nginx:alpine)，nginx 反向代理 API

## 管理交互

- `Versions` 按需读取快照，和 `DecisionForm` 共用 `Compare`。差异计算超时或内容差异过大时并排显示完整正文。
- `Trends` 使用 UTC 日期，`useQuality` 负责将巡检分数转为百分制。`Explore` 控制子图查询、邻居展开和合并确认。
- 会话按 `curator.chat.{kbId}` 保存在当前浏览器。知识库切换时 `Outlet` 重新挂载，隔离会话与筛选状态。
