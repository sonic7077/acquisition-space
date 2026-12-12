import { ChevronRight, FolderOpen, Folder, FolderPlus, Plus, Trash2 } from 'lucide-react';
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
};

interface Props {
  tree: KnowledgeCategory[];
  categories: CategoryInfo[];
  rows: Row[];
  selected: string;
  onSelect: (id: string) => void;
  onAddDir?: (parentId: string | null) => void;
  onDeleteDir?: (info: CategoryInfo) => void;
}

export default function KnowledgeDirectories({
  tree,
  categories,
  rows,
  selected,
  onSelect,
  onAddDir,
  onDeleteDir,
}: Props) {
  const byId = new Map(categories.map((item) => [item.id, item]));

  function count(id: string) {
    const path = byId.get(id)?.path;
    return rows.filter(
      (r) => r.category_path === path || (path && r.category_path?.startsWith(path + '/')),
    ).length;
  }

  function renderActions(info?: CategoryInfo) {
    if (!info || info.protected || (!onAddDir && !onDeleteDir)) return null;
    const canAddChild = Boolean(onAddDir) && (info.depth ?? 1) < 4;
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
        {onDeleteDir && (
          <button
            type="button"
            className="kb-dir-icon-btn danger"
            aria-label={`删除目录 ${info.name}`}
            title="删除目录"
            onClick={(e) => {
              e.preventDefault();
              e.stopPropagation();
              onDeleteDir(info);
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
        return (
          <details key={n.id} className="kb-directory-branch" open>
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
                <FolderOpen size={15} />
                <span>{n.name}</span>
                <small>{count(n.id)}</small>
              </button>
              {renderActions(info)}
            </summary>
            <div className="kb-directory-children">{render(n.children)}</div>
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
            <Folder size={14} />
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
            title="新建知识库目录"
            onClick={() => onAddDir(null)}
          >
            <FolderPlus size={13} />
            新建
          </button>
        )}
      </div>
      <p>选择末级目录后导入资料，可按业务增减目录</p>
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
