import { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { Card, Segmented, Tag, Empty, Tooltip, Alert } from 'antd';
import { Link } from 'react-router-dom';
import api from '../api/client';
import type { DataSourceRead } from '../api/types';
type Point = { date: string; created: number; changes: number; score: number | null };
type Data = {
  series: Point[];
  sources: Pick<DataSourceRead, 'id' | 'name' | 'enabled' | 'scan_status' | 'last_polled_at'>[];
  ratings: { helpful?: number; incorrect?: number };
};
const status = {
  failed: '失败',
  partial: '部分失败',
  completed: '正常',
  pending: '待扫描',
  scanning: '同步中',
};
export default function Trends({ kb }: { kb: string }) {
  const [days, set] = useState(7);
  const { data, isError, isLoading } = useQuery({
    queryKey: ['trends', kb, days],
    queryFn: async () =>
      (await api.get<Data>(`/knowledge-bases/${kb}/trends`, { params: { days } })).data,
    refetchInterval: 30000,
  });
  const rows = data?.series ?? [],
    max = Math.max(1, ...rows.flatMap((x) => [x.created, x.changes]));
  const sources = data?.sources ?? [];
  const failed = (s: (typeof sources)[number]) =>
    s.enabled && ['failed', 'partial'].includes(s.scan_status);
  if (isError) return <Alert type="error" title="趋势加载失败" />;
  return (
    <div className="trends">
      <Card
        loading={isLoading}
        title="知识动态"
        extra={
          <Segmented
            value={days}
            onChange={set}
            options={[7, 30, 90].map((value) => ({ value, label: `${value} 天` }))}
          />
        }
      >
        <div className="legend">
          <span>新增条目 {rows.reduce((a, r) => a + r.created, 0)}</span>
          <span>变更事件 {rows.reduce((a, r) => a + r.changes, 0)}</span>
          <span>平均质量分 / 100</span>
        </div>
        <div className="bars">
          {rows.map((r) => (
            <Tooltip
              key={r.date}
              title={`${r.date} · 新增 ${r.created} · 变更 ${r.changes} · 质量 ${r.score ?? '未巡检'}`}
            >
              <div>
                <i style={{ height: `${(r.created / max) * 100}%` }} />
                <i style={{ height: `${(r.changes / max) * 100}%` }} />
                {r.score !== null && <b style={{ bottom: `${r.score}%` }} />}
              </div>
            </Tooltip>
          ))}
        </div>
        <div className="axis">
          <span>{rows[0]?.date}</span>UTC · 问答有用 {data?.ratings.helpful ?? 0} / 纠错{' '}
          {data?.ratings.incorrect ?? 0}
          <span>{rows.at(-1)?.date}</span>
        </div>
      </Card>
      <Card
        loading={isLoading}
        title={`数据源健康度 · ${sources.filter(failed).length} 个异常`}
        extra={<Link to="/sources">管理来源</Link>}
      >
        <div className="health">
          {!sources.length && <Empty description="暂无数据源" />}
          {[...sources]
            .sort((a, b) => Number(failed(b)) - Number(failed(a)))
            .map((s) => (
              <div key={s.id}>
                <span>
                  {s.name}
                  <small>{s.last_polled_at?.slice(0, 16).replace('T', ' ') ?? '尚未同步'} UTC</small>
                </span>
                <Tag
                  color={
                    !s.enabled
                      ? 'default'
                      : failed(s)
                        ? 'red'
                        : s.scan_status === 'completed'
                          ? 'green'
                          : 'blue'
                  }
                >
                  {s.enabled ? status[s.scan_status] : '停用'}
                </Tag>
              </div>
            ))}
        </div>
      </Card>
    </div>
  );
}
