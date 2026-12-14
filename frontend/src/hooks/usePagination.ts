import { useState } from 'react';
import type { AxiosResponse } from 'axios';

export function readPage<T>({ data, headers }: AxiosResponse<T[]>) {
  return { items: data, total: Number(headers['x-total-count'] ?? data.length) };
}

export function usePagination(initialSize = 20) {
  const [current, setCurrent] = useState(1);
  const [pageSize, setPageSize] = useState(initialSize);
  const reset = () => setCurrent(1);
  return {
    params: { limit: pageSize, offset: (current - 1) * pageSize },
    reset,
    props: (total = 0) => ({
      current, pageSize, total,
      showSizeChanger: true,
      showTotal: (count: number) => `共 ${count} 条`,
      onChange: (page: number, size: number) => {
        setCurrent(size === pageSize ? page : 1);
        setPageSize(size);
      },
    }),
  };
}
