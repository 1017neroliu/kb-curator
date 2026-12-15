import { useState } from 'react';
import { App, Button, Input, Modal, Space, Select, Popconfirm, Alert } from 'antd';
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import api from '../api/client';
import type { KnowledgeEntryRead } from '../api/types';
import { invalidateEntries } from '../hooks/useEntries';
import Compare from './Compare';
type Snapshot = Pick<KnowledgeEntryRead, 'title' | 'content' | 'version' | 'tags'> & {
  saved_at: string;
  replaced_by: string;
};
export default function Versions({ entry: e }: { entry: KnowledgeEntryRead }) {
  const [mode, open] = useState(''),
    [draft, set] = useState(e),
    [v, choose] = useState<number>();
  const { message } = App.useApp(),
    client = useQueryClient();
  const url = `/knowledge-bases/${e.kb_id}/entries/${e.id}`;
  const history = useQuery({
    queryKey: ['versions', e.kb_id, e.id, e.version],
    queryFn: async () =>
      (await api.get<Pick<Snapshot, 'version' | 'saved_at' | 'replaced_by'>[]>(url + '/versions')).data,
    enabled: mode === '历史版本',
  });
  const version = v ?? history.data?.[0]?.version;
  const detail = useQuery({
    queryKey: ['versions', e.kb_id, e.id, 'detail', version],
    queryFn: async () => (await api.get<Snapshot>(`${url}/versions/${version}`)).data,
    enabled: mode === '历史版本' && !!version,
  });
  const old = detail.data;
  const edit = mode === '编辑条目',
    proposal = mode === '提交修订';
  const save = useMutation({
    mutationFn: async () => {
      const { content, title, tags, version: expected_version } = draft;
      if (edit) await api.patch(url, { content, title, tags, expected_version });
      else if (proposal) await api.post(url + '/proposals', { content, expected_version });
      else
        await api.post(`${url}/versions/${old?.version}/restore`, null, {
          params: { expected_version },
        });
    },
    onSuccess: () => {
      invalidateEntries(client, e.kb_id);
      open('');
      message.success(proposal ? '已送至审核任务' : edit ? '条目已更新' : '已恢复并生成新版本');
    },
    onError: () => {
      message.error('保存失败，请检查内容或刷新版本后重试');
      invalidateEntries(client, e.kb_id);
    },
  });
  return (
    <Space wrap>
      {['编辑条目', '提交修订', '历史版本'].map((m) => (
        <Button
          key={m}
          onClick={() => {
            open(m);
            set(e);
            choose(undefined);
          }}
        >
          {m}
        </Button>
      ))}
      <Modal
        title={`${mode} · v${draft.version}`}
        width={940}
        open={!!mode}
        onCancel={() => open('')}
        footer={null}
      >
        {edit && (
          <>
            <p>标题</p>
            <Input value={draft.title} onChange={(x) => set({ ...draft, title: x.target.value })} />
            <p>标签</p>
            <Select
              mode="tags"
              style={{ width: '100%' }}
              value={draft.tags}
              onChange={(tags) => set({ ...draft, tags })}
            />
          </>
        )}
        {edit || proposal ? (
          <>
            <p>
              {proposal
                ? '提交后由审核人决定是否更新正文'
                : '正文变更会生成新版本，活跃条目将自动重新处理'}
            </p>
            <Input.TextArea
              rows={9}
              value={draft.content}
              onChange={(x) => set({ ...draft, content: x.target.value })}
            />
            {proposal && <Compare before={e.content} after={draft.content} />}
            <Button
              style={{ marginTop: 12 }}
              type="primary"
              disabled={
                !draft.title.trim() || !draft.content.trim() || (proposal && draft.content === e.content)
              }
              loading={save.isPending}
              onClick={() => save.mutate()}
            >
              {edit ? '保存修改' : '送交审核'}
            </Button>
          </>
        ) : old ? (
          <>
            <Select
              style={{ width: '100%' }}
              value={old.version}
              options={history.data?.map((x) => ({
                value: x.version,
                label: `v${x.version} · ${x.saved_at.slice(0, 16).replace('T', ' ')} UTC · ${x.replaced_by}`,
              }))}
              onChange={choose}
            />
            <Compare
              before={old.content}
              after={e.content}
              left={`v${old.version} · ${old.title} · ${old.tags.join(' / ')}`}
              right={`当前 · ${e.title} · ${e.tags.join(' / ')}`}
            />
            <Popconfirm title="恢复标题、标签和正文并生成新版本？" onConfirm={() => save.mutate()}>
              <Button disabled={old.content === e.content} loading={save.isPending}>
                恢复此版本
              </Button>
            </Popconfirm>
          </>
        ) : (
          <Alert
            type={history.isError || detail.isError ? 'error' : 'info'}
            title={
              history.isLoading || detail.isLoading
                ? '正在读取版本'
                : history.isError || detail.isError
                  ? '读取版本失败'
                  : '暂无历史快照，正文更新后将保存上一版'
            }
          />
        )}
      </Modal>
    </Space>
  );
}
