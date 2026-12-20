import { useEffect, useMemo, useRef, useState } from 'react';
import { ChevronDown, ChevronRight, FolderOpen, Folder, FolderPlus, Image as ImageIcon, Pencil, Plus, Search, Trash2, Users, X } from 'lucide-react';
import type { Row } from '../api';

export type KnowledgeCategory = {
  id: string;
  name: string;
  children: KnowledgeCategory[];
};

export type CategoryInfo = {
  id: string;
  name: string;
  path: string;
  parent_id?: string | null;
  depth?: number;
  leaf: boolean;
  protected?: boolean;
  builtin?: boolean;
  deletable?: boolean;
  is_image_dir?: boolean;
  is_customer_dir?: boolean;
};

interface Props {
  tree: KnowledgeCategory[];
  categories: CategoryInfo[];
  rows: Row[];
  selected: string;
  onSelect: (id: string) => void;
  onAddDir?: (parentId: string | null) => void;
  onRenameDir?: (info: CategoryInfo) => void;
  onDeleteDir?: (info: CategoryInfo) => void;
}

export default function KnowledgeDirectories({
  tree,
  categories,
  rows,
  selected,
  onSelect,
  onAddDir,
  onRenameDir,
  onDeleteDir,
}: Props) {
  const byId = new Map(categories.map((item) => [item.id, item]));
  const [customerFilter, setCustomerFilter] = useState('');

  function count(id: string) {
    const path = byId.get(id)?.path;
    return rows.filter(
      (r) => r.category_path === path || (path && r.category_path?.startsWith(path + '/')),
    ).length;
  }

  function renderActions(info?: CategoryInfo) {
    if (!info || info.protected || (!onAddDir && !onRenameDir && !onDeleteDir)) return null;
    const canAddChild = Boolean(onAddDir) && (info.depth ?? 1) < 4;
    const canModifyCustom = info.deletable !== false && !info.builtin;
    const canRename = Boolean(onRenameDir) && canModifyCustom;
    const canDelete = Boolean(onDeleteDir) && canModifyCustom;
    if (!canAddChild && !canRename && !canDelete) return null;
    return (
      <span className="kb-dir-actions">
        {canAddChild && (
          <button
            type="button"
            className="kb-dir-icon-btn"
            aria-label={`在 ${info.name} 下新建子目录`}
            title="在此目录下新建子目录"
            onClick={(e) => {
              e.preventDefault();
              e.stopPropagation();
              onAddDir?.(info.id);
            }}
          >
            <Plus size={12} />
          </button>
        )}
        {canRename && (
          <button
            type="button"
            className="kb-dir-icon-btn"
            aria-label={`重命名目录 ${info.name}`}
            title="重命名自定义目录"
            onClick={(e) => {
              e.preventDefault();
              e.stopPropagation();
              onRenameDir?.(info);
            }}
          >
            <Pencil size={12} />
          </button>
        )}
        {canDelete && (
          <button
            type="button"
            className="kb-dir-icon-btn danger"
            aria-label={`删除目录 ${info.name}`}
            title="删除自定义目录"
            onClick={(e) => {
              e.preventDefault();
              e.stopPropagation();
              onDeleteDir?.(info);
            }}
          >
            <Trash2 size={12} />
          </button>
        )}
      </span>
    );
  }

  function render(nodes: KnowledgeCategory[]): any {
    return nodes.map((n) => {
      const info = byId.get(n.id);
      if (n.children.length) {
        const isCustomerRoot = n.id === 'customers';
        const shownChildren =
          isCustomerRoot && customerFilter.trim()
            ? n.children.filter((ch) => ch.name.toLowerCase().includes(customerFilter.trim().toLowerCase()))
            : n.children;
        return (
          <details key={n.id} className="kb-directory-branch" open={!isCustomerRoot || n.children.length <= 15 || selected === 'customers' || Boolean(byId.get(selected)?.is_customer_dir)}>
            <summary className={selected === n.id ? 'is-selected' : undefined}>
              <ChevronRight size={13} />
              <button
                type="button"
                className={selected === n.id ? 'active' : ''}
                onClick={(e) => {
                  e.preventDefault();
                  onSelect(n.id);
                }}
              >
                {info?.is_image_dir ? (
                  <ImageIcon size={15} />
                ) : info?.is_customer_dir ? (
                  <Users size={15} />
                ) : (
                  <FolderOpen size={15} />
                )}
                <span>{n.name}</span>
                <small>{count(n.id)}</small>
              </button>
              {renderActions(info)}
            </summary>
            <div className="kb-directory-children">
              {isCustomerRoot && n.children.length > 8 && (
                <div className="kb-customer-filter-box">
                  <Search size={12} />
                  <input
                    value={customerFilter}
                    onChange={(e) => setCustomerFilter(e.target.value)}
                    placeholder="按微信名称快速筛选客户…"
                  />
                </div>
              )}
              {render(shownChildren)}
            </div>
          </details>
        );
      }
      return (
        <div
          key={n.id}
          className={'kb-dir-leaf-row' + (selected === n.id ? ' is-selected' : '')}
        >
          <button
            type="button"
            className={'kb-directory-leaf ' + (selected === n.id ? 'active' : '')}
            aria-label={'目录 ' + (info?.path || n.name)}
            onClick={() => onSelect(n.id)}
          >
            {info?.is_image_dir ? (
              <ImageIcon size={14} />
            ) : info?.is_customer_dir ? (
              <Users size={14} />
            ) : (
              <Folder size={14} />
            )}
            <span>{n.name}</span>
            <small>{count(n.id)}</small>
          </button>
          {renderActions(info)}
        </div>
      );
    });
  }

  return (
    <nav className="kb-directory-tree" aria-label="知识库目录">
      <div className="kb-directory-heading-row">
        <div className="kb-directory-heading">
          <FolderOpen size={17} />
          <strong>知识库目录</strong>
        </div>
        {onAddDir && (
          <button
            type="button"
            className="kb-dir-add-top"
            aria-label="新建目录"
            title="新建自定义目录"
            onClick={() => onAddDir(null)}
          >
            <FolderPlus size={13} />
            新建
          </button>
        )}
      </div>
      <p>默认框架目录不可删除，可在框架下自由增删改自定义目录</p>
      <button
        type="button"
        className={'kb-directory-leaf ' + (selected === 'all' ? 'active' : '')}
        onClick={() => onSelect('all')}
      >
        <FolderOpen size={15} />
        <span>全部资料</span>
        <small>{rows.length}</small>
      </button>
      {render(tree)}
    </nav>
  );
}

export function CategoryOptions({
  categories,
  excludeIds,
}: {
  categories: CategoryInfo[];
  excludeIds?: Set<string>;
}) {
  return (
    <>
      <option value="">请选择末级目录</option>
      {categories
        .filter((c) => c.leaf && (!excludeIds || !excludeIds.has(c.id)))
        .map((c) => (
          <option key={c.id} value={c.id}>
            {c.path}
          </option>
        ))}
    </>
  );
}

function fuzzyMatchCategory(cat: CategoryInfo, rawQuery: string): boolean {
  const q = rawQuery.trim().toLowerCase();
  if (!q) return true;
  const hay = `${cat.name} ${cat.path}`.toLowerCase();
  const tokens = q.split(/\s+/).filter(Boolean);
  if (tokens.every((t) => hay.includes(t))) return true;
  // Subsequence fallback so abbreviations like "案库" match "4-素材案例库"
  let pos = 0;
  for (const ch of q.replace(/\s+/g, '')) {
    const idx = hay.indexOf(ch, pos);
    if (idx < 0) return false;
    pos = idx + 1;
  }
  return true;
}

export function CategoryCombobox({
  categories,
  value,
  onChange,
  excludeIds,
  disabled,
  ariaLabel = '导入末级目录',
  placeholder = '输入目录名称模糊筛选，或点击选择末级目录',
}: {
  categories: CategoryInfo[];
  value: string;
  onChange: (id: string) => void;
  excludeIds?: Set<string>;
  disabled?: boolean;
  ariaLabel?: string;
  placeholder?: string;
}) {
  const leafOptions = useMemo(
    () => categories.filter((c) => c.leaf && (!excludeIds || !excludeIds.has(c.id))),
    [categories, excludeIds],
  );
  const selectedItem = useMemo(
    () => leafOptions.find((c) => c.id === value) ?? null,
    [leafOptions, value],
  );
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState('');
  const [activeIdx, setActiveIdx] = useState(0);
  const wrapRef = useRef<HTMLDivElement>(null);

  const filtered = useMemo(
    () => leafOptions.filter((c) => fuzzyMatchCategory(c, query)),
    [leafOptions, query],
  );

  useEffect(() => {
    setActiveIdx(0);
  }, [query, open]);

  useEffect(() => {
    if (!open) return;
    function onDocPointer(e: MouseEvent) {
      if (wrapRef.current && !wrapRef.current.contains(e.target as Node)) {
        setOpen(false);
        setQuery('');
      }
    }
    document.addEventListener('mousedown', onDocPointer);
    return () => document.removeEventListener('mousedown', onDocPointer);
  }, [open]);

  function commit(id: string) {
    onChange(id);
    setOpen(false);
    setQuery('');
  }

  return (
    <div className="kb-cat-combo" ref={wrapRef}>
      <div className={`kb-cat-combo-control${open ? ' is-open' : ''}${disabled ? ' is-disabled' : ''}`}>
        <Search size={14} className="kb-cat-combo-icon" aria-hidden="true" />
        <input
          type="text"
          role="combobox"
          aria-label={ariaLabel}
          aria-expanded={open}
          aria-autocomplete="list"
          disabled={disabled}
          value={open ? query : (selectedItem?.path || '')}
          placeholder={open ? '输入名称关键字模糊筛选（如：案例、医疗、金句）' : placeholder}
          onFocus={() => {
            if (!disabled) {
              setOpen(true);
              setQuery('');
            }
          }}
          onChange={(e) => {
            setQuery(e.target.value);
            if (!open) setOpen(true);
          }}
          onKeyDown={(e) => {
            if (e.key === 'ArrowDown') {
              e.preventDefault();
              setOpen(true);
              setActiveIdx((i) => Math.min(Math.max(0, filtered.length - 1), i + 1));
            } else if (e.key === 'ArrowUp') {
              e.preventDefault();
              setActiveIdx((i) => Math.max(0, i - 1));
            } else if (e.key === 'Enter' && open) {
              e.preventDefault();
              if (filtered[activeIdx]) commit(filtered[activeIdx].id);
            } else if (e.key === 'Escape') {
              setOpen(false);
              setQuery('');
            }
          }}
        />
        {(value || query) && !disabled && (
          <button
            type="button"
            className="kb-cat-combo-clear"
            aria-label="清空所选目录"
            title="清空"
            onMouseDown={(e) => e.preventDefault()}
            onClick={() => {
              if (query) {
                setQuery('');
              } else {
                onChange('');
              }
            }}
          >
            <X size={13} />
          </button>
        )}
        <button
          type="button"
          className="kb-cat-combo-toggle"
          aria-label={open ? '收起目录列表' : '展开目录列表'}
          disabled={disabled}
          onMouseDown={(e) => e.preventDefault()}
          onClick={() => {
            if (open) {
              setOpen(false);
              setQuery('');
            } else {
              setOpen(true);
              setQuery('');
            }
          }}
        >
          <ChevronDown size={14} />
        </button>
      </div>
      {open && !disabled && (
        <div className="kb-cat-combo-menu" role="listbox" aria-label={`${ariaLabel}候选列表`}>
          {filtered.length > 0 ? (
            filtered.map((item, idx) => {
              const isSelected = item.id === value;
              const isActive = idx === activeIdx;
              const parts = item.path.split('/');
              const leafName = parts[parts.length - 1];
              const parentPath = parts.slice(0, -1).join(' / ');
              return (
                <button
                  key={item.id}
                  type="button"
                  role="option"
                  aria-selected={isSelected}
                  className={`kb-cat-combo-option${isSelected ? ' is-selected' : ''}${isActive ? ' is-active' : ''}`}
                  onMouseEnter={() => setActiveIdx(idx)}
                  onMouseDown={(e) => e.preventDefault()}
                  onClick={() => commit(item.id)}
                >
                  <span className="kb-cat-combo-name">{leafName}</span>
                  {parentPath && <span className="kb-cat-combo-path">{parentPath}</span>}
                </button>
              );
            })
          ) : (
            <div className="kb-cat-combo-empty">未找到包含「{query.trim()}」的末级目录</div>
          )}
        </div>
      )}
    </div>
  );
}
