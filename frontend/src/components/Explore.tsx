import { useState } from 'react';
import { Alert, Button, Card, Empty, Input, Space, Switch, Segmented, App, Popconfirm } from 'antd';
import { Link } from 'react-router-dom';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import api from '../api/client';
import { invalidateEntries } from '../hooks/useEntries';
type Node = {
  id: string;
  name: string;
  type: string;
  entries: string[];
  distance: number;
  degree: number;
};
type Graph = {
  nodes: Node[];
  edges: { id: string; source: string; target: string; label: string }[];
  truncated: boolean;
};
export default function Explore({ kb }: { kb: string }) {
  const [keyword, search] = useState(''),
    [entity_type, type] = useState(''),
    [center, focus] = useState(''),
    [selected, pick] = useState(''),
    [depth, expand] = useState(1),
    [orphan, only] = useState(false),
    [zoom, scale] = useState(1);
  const params = { keyword, entity_type, orphan, depth, center },
    base = `/knowledge-bases/${kb}/graph`,
    client = useQueryClient(),
    { message } = App.useApp();
  const { data, isError, isLoading } = useQuery({
    queryKey: ['explore', kb, params],
    queryFn: async () => (await api.get<Graph>(base + '/explore', { params })).data,
  });
  const nodes = data?.nodes ?? [],
    active = nodes.find((n) => n.id === selected) ?? nodes[0];
  const merge = useMutation({
    mutationFn: (duplicate_id: string) =>
      api.post(`${base}/entities/${active.id}/merge`, null, { params: { duplicate_id } }),
    onSuccess: () => {
      focus('');
      invalidateEntries(client, kb);
      message.success('实体已合并');
    },
    onError: () => message.error('合并失败，请刷新后核对节点'),
  });
  const groups = center
    ? [0, 1, 2].map((i) => nodes.filter((n) => n.distance === i))
    : [nodes.slice(0, 1), nodes.slice(1, 15), nodes.slice(15)];
  const points = new Map(
    groups.flatMap((group, i) =>
      group.map((n, j) => {
        const angle = (j * 2 * Math.PI) / group.length;
        const radius = [0, Math.min(165, 75 + group.length * 5), 226][i];
        return [
          n.id,
          { ...n, x: 400 + radius * 1.5 * Math.cos(angle), y: 260 + radius * Math.sin(angle) },
        ] as const;
      }),
    ),
  );
  const links = data?.edges.filter((e) => e.source === active?.id || e.target === active?.id) ?? [];
  return (
    <Card
      title="关系探索"
      style={{ marginBottom: 20 }}
      extra={
        <Button
          onClick={() => {
            focus('');
            pick('');
            scale(1);
          }}
        >
          返回概览
        </Button>
      }
    >
      <Space wrap>
        <Input.Search
          allowClear
          placeholder="实体名称"
          onSearch={(v) => {
            focus('');
            search(v);
          }}
        />
        <Input.Search
          allowClear
          placeholder="实体类型"
          onSearch={(v) => {
            focus('');
            type(v);
          }}
        />
        <Switch
          checked={orphan}
          onChange={(v) => {
            focus('');
            only(v);
          }}
        />
        仅孤立节点
        <Segmented
          disabled={!center}
          value={depth}
          onChange={expand}
          options={[
            { label: '一跳', value: 1 },
            { label: '两跳', value: 2 },
          ]}
        />
        <Button onClick={() => scale(Math.max(1, zoom - 0.5))}>−</Button>
        <Button onClick={() => scale(Math.min(3, zoom + 0.5))}>＋</Button>
      </Space>
      {data?.truncated && <p>最多展示 60 个实体与 180 条关系，请缩小范围。</p>}
      {isError ? (
        <Alert type="error" title="无法读取图谱，请检查 Neo4j" />
      ) : !active ? (
        <Empty description={isLoading ? '正在加载' : '无匹配实体'} />
      ) : (
        <div className="network">
          <div>
            <svg viewBox="0 0 800 520" width={`${zoom * 100}%`}>
              {data?.edges.map((e, i) => {
                const a = points.get(e.source),
                  b = points.get(e.target);
                return (
                  a &&
                  b && (
                    <line
                      key={i}
                      x1={a.x}
                      y1={a.y}
                      x2={b.x}
                      y2={b.y}
                      stroke={links.includes(e) ? '#15998b' : '#cbd8e4'}
                      strokeWidth={links.includes(e) ? 2 : 1}
                    />
                  )
                );
              })}
              {[...points.values()].map((n) => (
                <g
                  key={n.id}
                  role="button"
                  tabIndex={0}
                  aria-label={n.name}
                  onKeyDown={(e) => {
                    if (e.key === 'Enter') pick(n.id);
                  }}
                  onClick={() => pick(n.id)}
                  transform={`translate(${n.x} ${n.y})`}
                >
                  <title>
                    {n.name} · {n.type}
                  </title>
                  <circle
                    r={n.id === active.id ? 15 : 9}
                    fill={n.id === active.id ? '#e17e34' : n.degree ? '#127d76' : '#8699ae'}
                  />
                  <text textAnchor="middle" y={29}>
                    {n.name.slice(0, 10)}
                  </text>
                </g>
              ))}
            </svg>
          </div>
          <aside>
            <h3>{active.name}</h3>
            {active.type} · {active.degree} 条关联
            <p>
              <Button
                onClick={() => {
                  focus(active.id);
                  only(false);
                }}
              >
                展开邻居
              </Button>
            </p>
            {active.entries.map((id) => (
              <p key={id}>
                <Link to={`/entries/${id}`}>来源条目 {id.slice(0, 8)}</Link>
              </p>
            ))}
            {links.map((l, i) => {
              const out = l.source === active.id,
                id = out ? l.target : l.source;
              return (
                <p key={i}>
                  <Button type="link" onClick={() => pick(id)}>
                    {out ? '→' : '←'} {l.label} · {points.get(id)?.name}
                  </Button>
                </p>
              );
            })}
            {nodes
              .filter((n) => n.id !== active.id && n.name === active.name && n.type === active.type)
              .map((n) => (
                <Popconfirm
                  key={n.id}
                  title="保留当前属性，转移来源和关系并删除重复节点？"
                  onConfirm={() => merge.mutate(n.id)}
                >
                  <Button danger loading={merge.isPending}>
                    合并同名节点 {n.id.slice(0, 8)}
                  </Button>
                </Popconfirm>
              ))}
          </aside>
        </div>
      )}
    </Card>
  );
}
