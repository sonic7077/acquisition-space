import { useEffect, useState, type ReactNode } from "react";

const PAGE_SIZES = [20, 50, 100];
const DEFAULT_PAGE_SIZE = PAGE_SIZES[0];

export function usePagination<T>(items: readonly T[], resetKey = "") {
  const [pageSize, setPageSize] = useState(DEFAULT_PAGE_SIZE);
  const [position, setPosition] = useState({ resetKey, page: 1 });
  const pageCount = Math.max(1, Math.ceil(items.length / pageSize));
  const page = position.resetKey === resetKey ? Math.min(position.page, pageCount) : 1;
  const offset = (page - 1) * pageSize;

  useEffect(() => {
    if (position.resetKey !== resetKey || position.page !== page) {
      setPosition({ resetKey, page });
    }
  }, [position, resetKey, page]);

  function goTo(next: number) {
    setPosition({ resetKey, page: Math.max(1, Math.min(next, pageCount)) });
  }

  return {
    items: items.slice(offset, offset + pageSize),
    total: items.length,
    offset,
    page,
    pageSize,
    pageCount,
    goTo,
    resize(size: number) {
      if (!PAGE_SIZES.includes(size)) return;
      setPageSize(size);
      goTo(1);
    },
  };
}

type PaginationState = Pick<ReturnType<typeof usePagination>,
  "total" | "offset" | "page" | "pageSize" | "pageCount" | "goTo" | "resize">;

export function Pagination({ label, state, compact = false }: {
  label: string;
  state: PaginationState;
  compact?: boolean;
}) {
  const { total, offset, page, pageSize, pageCount, goTo, resize } = state;
  if (total === 0 || (compact && total <= DEFAULT_PAGE_SIZE && pageSize === DEFAULT_PAGE_SIZE)) return null;
  return (
    <nav className="list-pagination" aria-label={`${label}分页`}>
      <span className="muted" aria-live="polite">第 {offset + 1}–{Math.min(offset + pageSize, total)} 条，共 {total} 条</span>
      <label>
        每页
        <select aria-label="每页条数" value={pageSize} onChange={event => resize(Number(event.target.value))}>
          {PAGE_SIZES.map(size => <option key={size} value={size}>{size} 条</option>)}
        </select>
      </label>
      <div className="list-pagination-buttons">
        <button type="button" disabled={page === 1} onClick={() => goTo(page - 1)}>上一页</button>
        <span aria-live="polite">第 {page} / {pageCount} 页</span>
        <button type="button" disabled={page === pageCount} onClick={() => goTo(page + 1)}>下一页</button>
      </div>
    </nav>
  );
}

export function PaginatedList<T>({ items, label, resetKey, compact, children }: {
  items: readonly T[];
  label: string;
  resetKey?: string;
  compact?: boolean;
  children: (items: T[], offset: number) => ReactNode;
}) {
  const state = usePagination(items, resetKey);
  return <>
    {children(state.items, state.offset)}
    <Pagination label={label} state={state} compact={compact} />
  </>;
}
