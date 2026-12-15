import Compare from './Compare';
import api from '../api/client';
import { useQuery } from '@tanstack/react-query';
import { useState } from 'react';
import { Space, Form, Select, Input, Button, message } from 'antd';
import { useSubmitDecision } from '../hooks/useReviews';
import type { DecisionType } from '../api/types';

interface DecisionFormProps {
  kbId: string;
  taskId: string;
  onSuccess?: () => void;
}

const decisionOptions: { label: string; value: DecisionType }[] = [
  { label: '采纳新内容', value: 'accept_new' },
  { label: '保留旧内容', value: 'keep_old' },
  { label: '合并内容', value: 'merge' },
  { label: '忽略', value: 'ignore' },
  { label: '删除', value: 'delete' },
  { label: '归档', value: 'archive' },
];

export default function DecisionForm({ kbId, taskId, onSuccess }: DecisionFormProps) {
  const { data: ctx, isError } = useQuery({
    queryKey: ['reviewContext', kbId, taskId],
    queryFn: async () =>
      (
        await api.get<{ kind: string; old: string; new: string; summary: string; entry_id?: string }>(
          `/knowledge-bases/${kbId}/reviews/${taskId}/context`,
        )
      ).data,
  });
  const write = ctx?.kind === 'candidate' || !!ctx?.entry_id;
  const [form] = Form.useForm();
  const [decidedBy, setDecidedBy] = useState('admin');
  const submitDecision = useSubmitDecision(kbId, taskId);

  const handleSubmit = async (values: {
    decision_type: DecisionType;
    rationale: string;
    merge_content?: string;
  }) => {
    try {
      await submitDecision.mutateAsync({
        body: {
          decision_type: values.decision_type,
          rationale: values.rationale,
          merge_content: values.merge_content,
        },
        decidedBy,
      });
      message.success('决策已提交');
      form.resetFields();
      onSuccess?.();
    } catch {
      message.error('提交失败，请检查原文是否已变化或任务是否已处理');
    }
  };

  const selectedType = Form.useWatch('decision_type', form);

  return (
    <Form form={form} layout="vertical" onFinish={handleSubmit}>
      {ctx?.new && (
        <>
          <strong>{ctx.summary}</strong>
          <Compare before={ctx.old} after={ctx.new} />
        </>
      )}
      <p>{isError ? '读取审核上下文失败' : write ? '采纳或合并会直接写入知识库' : '仅记录审核结论'}</p>
      <Form.Item label="决策人" required>
        <Input value={decidedBy} onChange={(e) => setDecidedBy(e.target.value)} />
      </Form.Item>
      <Form.Item name="decision_type" label="决策类型" rules={[{ required: true }]}>
        <Select
          options={decisionOptions.filter((o) =>
            write
              ? o.value !== 'delete' && (o.value !== 'archive' || !!ctx?.entry_id)
              : ['ignore', 'keep_old'].includes(o.value),
          )}
          placeholder="选择决策类型"
        />
      </Form.Item>
      <Form.Item name="rationale" label="理由" rules={[{ required: true }]}>
        <Input.TextArea rows={3} placeholder="请输入决策理由" />
      </Form.Item>
      {selectedType === 'merge' && (
        <>
          <Space>
            {[ctx?.old, ctx?.new, [ctx?.old, ctx?.new].join('\n')].map((text, i) => (
              <Button key={i} disabled={!text} onClick={() => form.setFieldValue('merge_content', text)}>
                {['使用原文', '使用修订稿', '拼接两份'][i]}
              </Button>
            ))}
          </Space>
          <Form.Item
            name="merge_content"
            label="合并内容"
            rules={[{ required: true, whitespace: true }]}
          >
            <Input.TextArea rows={4} placeholder="请输入合并后的内容" />
          </Form.Item>
        </>
      )}
      <Form.Item>
        <Button
          type="primary"
          htmlType="submit"
          disabled={!ctx || !decidedBy.trim()}
          loading={submitDecision.isPending}
        >
          提交决策
        </Button>
      </Form.Item>
    </Form>
  );
}
