import { diffChars } from 'diff';
import { useMemo } from 'react';
export default function Compare({
  before,
  after,
  left = '原文',
  right = '修订稿',
}: {
  before: string;
  after: string;
  left?: string;
  right?: string;
}) {
  const parts = useMemo(
    () => diffChars(before, after, { maxEditLength: 2000, timeout: 75 }),
    [before, after],
  );
  return (
    <div className="compare">
      {[left, right].map((label, i) => (
        <section key={i}>
          <b>{label}</b>
          <article>
            {parts
              ? parts.map((p, k) =>
                  p.added ? (
                    i ? (
                      <ins key={k}>{p.value}</ins>
                    ) : null
                  ) : p.removed ? (
                    !i ? (
                      <del key={k}>{p.value}</del>
                    ) : null
                  ) : (
                    p.value
                  ),
                )
              : i
                ? after
                : before}
          </article>
        </section>
      ))}
      {!parts && <small>差异较大，已展示完整原文与修订稿。</small>}
    </div>
  );
}
