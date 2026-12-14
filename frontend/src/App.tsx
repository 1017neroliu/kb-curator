import { lazy, Suspense } from 'react';
import { Routes, Route } from 'react-router-dom';
import { ConfigProvider, Spin, App as AntApp } from 'antd';
import zhCN from 'antd/locale/zh_CN';
import MainLayout from './layouts/MainLayout';
import Dashboard from './pages/Dashboard';

const Entries = lazy(() => import('./pages/Entries'));
const EntryDetail = lazy(() => import('./pages/EntryDetail'));
const Reviews = lazy(() => import('./pages/Reviews'));
const Events = lazy(() => import('./pages/Events'));
const Sources = lazy(() => import('./pages/Sources'));
const Quality = lazy(() => import('./pages/Quality'));
const Graph = lazy(() => import('./pages/Graph'));
const Tasks = lazy(() => import('./pages/Tasks'));
const QA = lazy(() => import('./pages/QA'));

export default function App() {
  return (
    <ConfigProvider locale={zhCN}>
      <AntApp>
        <Suspense fallback={<Spin fullscreen />}>
          <Routes>
            <Route element={<MainLayout />}>
              <Route path="/" element={<Dashboard />} />
              <Route path="/entries" element={<Entries />} />
              <Route path="/entries/:entryId" element={<EntryDetail />} />
              <Route path="/reviews" element={<Reviews />} />
              <Route path="/events" element={<Events />} />
              <Route path="/sources" element={<Sources />} />
              <Route path="/quality" element={<Quality />} />
              <Route path="/graph" element={<Graph />} />
              <Route path="/tasks" element={<Tasks />} />
              <Route path="/qa" element={<QA />} />
            </Route>
          </Routes>
        </Suspense>
      </AntApp>
    </ConfigProvider>
  );
}
