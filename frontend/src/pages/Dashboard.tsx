import Trends from '../components/Trends';
import { Row, Col, Card, Statistic, Spin, Alert, Empty } from 'antd';
import {
  FileTextOutlined,
  CheckCircleOutlined,
  InboxOutlined,
  WarningOutlined,
} from '@ant-design/icons';
import { useKnowledgeBase, useCurrentKbId } from '../hooks/useKnowledgeBases';
import { useQualityReports } from '../hooks/useQuality';
import { useEvents } from '../hooks/useEvents';
import QualityScore from '../components/QualityScore';
import EventTimeline from '../components/EventTimeline';

export default function Dashboard() {
  const kbId = useCurrentKbId();
  const { data: kbOverview, isLoading: kbLoading, error: kbError } = useKnowledgeBase(kbId);
  const { data: reportPage } = useQualityReports(kbId, { limit: 1 });
  const { data: eventPage } = useEvents(kbId, { limit: 10 });
  const events = eventPage?.items;
  const latestReport = reportPage?.items[0];

  if (!kbId) {
    return <Empty description="请先在顶部选择一个知识库" style={{ marginTop: 100 }} />;
  }

  if (kbLoading) return <Spin size="large" style={{ display: 'block', margin: '100px auto' }} />;
  if (kbError) return <Alert type="error" message="加载知识库信息失败" />;

  return (
    <div>
      <Row gutter={[16, 16]}>
        <Col xs={12} lg={6}>
          <Card>
            <Statistic
              title="总条目数"
              value={kbOverview?.total_entries ?? 0}
              prefix={<FileTextOutlined />}
            />
          </Card>
        </Col>
        <Col xs={12} lg={6}>
          <Card>
            <Statistic
              title="活跃条目"
              value={kbOverview?.active_entries ?? 0}
              prefix={<CheckCircleOutlined />}
              valueStyle={{ color: '#52c41a' }}
            />
          </Card>
        </Col>
        <Col xs={12} lg={6}>
          <Card>
            <Statistic
              title="已归档"
              value={kbOverview?.archived_entries ?? 0}
              prefix={<InboxOutlined />}
              valueStyle={{ color: '#999' }}
            />
          </Card>
        </Col>
        <Col xs={12} lg={6}>
          <Card>
            <Statistic
              title="待审核"
              value={kbOverview?.pending_reviews ?? 0}
              prefix={<WarningOutlined />}
              valueStyle={{ color: '#faad14' }}
            />
          </Card>
        </Col>
      </Row>
      <Trends kb={kbId} />

      <Row gutter={[16, 16]} style={{ marginTop: 16 }}>
        <Col xs={24} lg={8}>
          <Card title="质量评分">
            {latestReport ? (
              <QualityScore score={latestReport.score} />
            ) : (
              <Empty description="暂无质量报告" />
            )}
          </Card>
        </Col>
        <Col xs={24} lg={16}>
          <Card title="最近变更事件">
            {events && events.length > 0 ? (
              <EventTimeline events={events} />
            ) : (
              <Empty description="暂无变更事件" />
            )}
          </Card>
        </Col>
      </Row>
    </div>
  );
}
