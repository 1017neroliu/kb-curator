import { useState } from 'react';
import { Alert, Button, Card, Drawer, Empty, Progress, Space, Table, Tag, Typography } from 'antd';
import { DatabaseOutlined, FileTextOutlined, ReloadOutlined, RedoOutlined } from '@ant-design/icons';
import dayjs from 'dayjs';
import { useCurrentKbId } from '../hooks/useKnowledgeBases';
import { usePagination } from '../hooks/usePagination';
import {
  useCounts,
  useTaskDetail,
  useSubmitTask,
  useTasks,
  type ProcessingTask,
  type TaskStatus,
} from '../hooks/useTasks';
import './Tasks.css';

const states = {
  running: ['运行中', 'processing'],
  queued: ['排队中', 'default'],
  failed: ['失败', 'error'],
  partial: ['部分失败', 'warning'],
  completed: ['已完成', 'success'],
} as const;
const statuses = Object.keys(states) as TaskStatus[];
const format = (value: string | null) =>
  value ? dayjs(`${value}Z`).format('YYYY-MM-DD HH:mm:ss') : '—';

function TaskProgress({ task }: { task: ProcessingTask }) {
  if (!task.total)
    return (
      <Typography.Text type="secondary">
        {task.status === 'running' ? '正在检查文档' : task.status === 'queued' ? '等待执行' : '—'}
      </Typography.Text>
    );
  const failed = task.status === 'failed' || task.status === 'partial';
  return (
    <div className="job-progress">
      <Progress
        size="small"
        showInfo={false}
        percent={Math.round((100 * task.done) / task.total)}
        status={failed ? 'exception' : task.status === 'running' ? 'active' : undefined}
      />
      <span>
        {task.done} / {task.total}
      </span>
    </div>
  );
}

export default function Tasks() {
  const kbId = useCurrentKbId();
  const [status, setStatus] = useState<TaskStatus>();
  const [selected, setSelected] = useState<ProcessingTask>();
  const page = usePagination();
  const summary = useCounts(kbId);
  const counts = summary.data ?? {};
  const query = useTasks(kbId, { ...page.params, status }, !!(counts.running || counts.queued));
  const submit = useSubmitTask(kbId);
  const rows = query.data?.items ?? [];
  const detail = useTaskDetail(kbId, selected).data;
  const changeFilter = (next?: TaskStatus) => {
    page.reset();
    setStatus(next);
    setSelected(undefined);
  };
  if (!kbId)
    return (
      <Card>
        <Empty description="请先选择知识库" />
      </Card>
    );
  const retry = (task: ProcessingTask) =>
    ['failed', 'partial'].includes(task.status) && (
      <Button
        size="small"
        icon={<RedoOutlined />}
        loading={
          submit.isPending && submit.variables?.kind === 'retry' && submit.variables.id === task.id
        }
        onClick={() =>
          submit.mutate({ kind: 'retry', id: task.id }, { onSuccess: () => changeFilter() })
        }
      >
        重试
      </Button>
    );
  return (
    <section className="jobs">
      <div className="jobs-header">
        <div>
          <h1>任务中心</h1>
          <Typography.Text type="secondary">{kbId} · 数据源同步与知识条目处理</Typography.Text>
        </div>
        <Button
          icon={<ReloadOutlined />}
          loading={query.isFetching}
          onClick={() => {
            summary.refetch();
            query.refetch();
          }}
        >
          刷新
        </Button>
      </div>
      <Card styles={{ body: { padding: 0 } }}>
        <div className="jobs-filter" role="group" aria-label="按任务状态筛选">
          {([undefined, ...statuses] as (TaskStatus | undefined)[]).map((key) => (
            <button key={key ?? 'all'} aria-pressed={status === key} onClick={() => changeFilter(key)}>
              {key ? states[key][0] : '全部'}{' '}
              <strong>
                {key ? (counts[key] ?? 0) : statuses.reduce((sum, k) => sum + (counts[k] ?? 0), 0)}
              </strong>
            </button>
          ))}
        </div>
        {query.isError && <Alert type="error" showIcon message="任务加载失败，请刷新重试" />}
        <Table<ProcessingTask>
          rowKey="id"
          loading={query.isLoading}
          dataSource={rows}
          scroll={{ x: 920 }}
          locale={{
            emptyText: (
              <Empty
                description={
                  status ? '该状态下暂无任务' : '暂无任务，可在数据源页同步文档，或在知识条目页发起处理'
                }
              />
            ),
          }}
          pagination={page.props(query.data?.total)}
          columns={[
            {
              title: '处理对象',
              width: 230,
              render: (_, task) => (
                <Space>
                  {task.kind === 'source' ? <DatabaseOutlined /> : <FileTextOutlined />}
                  <div>
                    <button className="job-title" onClick={() => setSelected(task)}>
                      {task.title}
                    </button>
                    <div className="job-kind">
                      {task.kind === 'source' ? '数据源同步' : '知识抽取'}
                      {task.retry_of && ' · 重试'}
                    </div>
                  </div>
                </Space>
              ),
            },
            {
              title: '状态',
              width: 104,
              render: (_, t) => <Tag color={states[t.status][1]}>{states[t.status][0]}</Tag>,
            },
            { title: '处理进度', width: 160, render: (_, task) => <TaskProgress task={task} /> },
            {
              title: '结果',
              render: (_, t) => (
                <div>
                  {t.summary || (t.errors.length ? t.errors[0] : '—')}
                  {!!t.errors.length && (
                    <div>
                      <Typography.Text type="danger">{t.errors.length} 项异常</Typography.Text>
                    </div>
                  )}
                </div>
              ),
            },
            { title: '提交时间', dataIndex: 'created_at', width: 178, render: format },
            {
              title: '操作',
              width: 150,
              render: (_, task) => (
                <Space>
                  <Button type="link" size="small" onClick={() => setSelected(task)}>
                    详情
                  </Button>
                  {retry(task)}
                </Space>
              ),
            },
          ]}
        />
      </Card>
      <Drawer title="任务详情" open={!!detail} onClose={() => setSelected(undefined)}>
        {detail && (
          <Space orientation="vertical" size="middle" style={{ width: '100%' }}>
            <Typography.Title level={4}>{detail.title}</Typography.Title>
            <Tag color={states[detail.status][1]}>{states[detail.status][0]}</Tag>
            <TaskProgress task={detail} />
            {detail.summary}
            {detail.errors.map((error, i) => (
              <Alert key={i} type="warning" showIcon message={error} />
            ))}
            <div>提交时间 {format(detail.created_at)}</div>
            <div>开始时间 {format(detail.started_at)}</div>
            <div>结束时间 {format(detail.finished_at)}</div>
            <Typography.Text copyable={{ text: detail.id }}>任务 ID {detail.id}</Typography.Text>
            {detail.retry_of && <Typography.Text>原任务 {detail.retry_of}</Typography.Text>}
            {retry(detail)}
          </Space>
        )}
      </Drawer>
    </section>
  );
}
