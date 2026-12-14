import { useEffect, useRef } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { App } from 'antd';
import { isAxiosError } from 'axios';
import apiClient from '../api/client';
import { invalidateEntries } from './useEntries';
import { readPage } from './usePagination';

export type TaskStatus = 'queued' | 'running' | 'completed' | 'partial' | 'failed';
export interface ProcessingTask {
  id: string;
  kind: 'source' | 'entry';
  title: string;
  target_id: string;
  status: TaskStatus;
  done: number;
  total: number;
  summary: string;
  errors: string[];
  retry_of: string | null;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
}

type Counts = Partial<Record<TaskStatus, number>>;
type Action =
  | { kind: 'source' | 'entry'; target_id: string }
  | { kind: 'retry'; id: string }
  | { kind: 'all' };
const base = (kbId: string) => `/knowledge-bases/${kbId}/tasks`;
const active = (data?: Counts) => (data?.running ?? 0) + (data?.queued ?? 0);

export function useCounts(kbId: string, watch = false) {
  return useQuery({
    queryKey: ['taskSummary', kbId],
    queryFn: async () => (await apiClient.get<Counts>(`${base(kbId)}/summary`)).data,
    enabled: !!kbId,
    refetchInterval: watch ? (q) => (active(q.state.data) ? 2000 : 30000) : false,
  });
}

export function useTaskSummary(kbId: string) {
  const client = useQueryClient();
  const previous = useRef<{ kbId: string; counts: Counts } | null>(null);
  const query = useCounts(kbId, true);
  useEffect(() => {
    if (!query.data) return;
    const last = previous.current;
    previous.current = { kbId, counts: query.data };
    if (last?.kbId !== kbId) return;
    if (last.counts !== query.data) client.invalidateQueries({ queryKey: ['tasks', kbId] });
    if (
      last.counts.completed !== query.data.completed ||
      last.counts.failed !== query.data.failed ||
      last.counts.partial !== query.data.partial
    ) {
      invalidateEntries(client, kbId);
      for (const key of ['events', 'sources']) client.invalidateQueries({ queryKey: [key, kbId] });
    }
  }, [client, kbId, query.data]);
  return { ...query, active: active(query.data) };
}

export function useTasks(
  kbId: string,
  params: { status?: TaskStatus; limit: number; offset: number },
  busy: boolean,
) {
  return useQuery({
    queryKey: ['tasks', kbId, params],
    queryFn: async () => readPage(await apiClient.get<ProcessingTask[]>(base(kbId), { params })),
    enabled: !!kbId,
    staleTime: 0,
    refetchInterval: busy ? 2000 : 30000,
  });
}

export function useTaskDetail(kbId: string, selected?: ProcessingTask) {
  return useQuery({
    queryKey: ['taskDetail', kbId, selected?.id],
    queryFn: async () => (await apiClient.get<ProcessingTask>(`${base(kbId)}/${selected?.id}`)).data,
    enabled: !!kbId && !!selected,
    placeholderData: selected,
    staleTime: 0,
    refetchInterval: (q) => (['running', 'queued'].includes(q.state.data?.status ?? '') ? 2000 : false),
  });
}

export function useSubmitTask(kbId: string) {
  const client = useQueryClient();
  const { message } = App.useApp();
  return useMutation({
    mutationFn: async (action: Action) => {
      if (action.kind === 'all')
        return (await apiClient.post<ProcessingTask[]>(`${base(kbId)}/sources`)).data;
      const url = action.kind === 'retry' ? `${base(kbId)}/${action.id}/retry` : base(kbId);
      return [
        (await apiClient.post<ProcessingTask>(url, action.kind === 'retry' ? undefined : action)).data,
      ];
    },
    onSuccess: (tasks) => {
      if (!tasks.length) {
        message.info('没有已启用的数据源');
        return;
      }
      message.success(`已安排 ${tasks.length} 个任务，可在任务中心查看进度`);
      for (const key of ['tasks', 'taskSummary', 'sources'])
        client.invalidateQueries({ queryKey: [key, kbId] });
    },
    onError: (error) => {
      const detail = isAxiosError(error) && error.response?.data?.detail;
      message.error(typeof detail === 'string' ? detail : '任务提交失败，请稍后重试');
    },
  });
}
