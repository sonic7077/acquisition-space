import { Pagination, usePagination, PaginatedList } from "../components/Pagination";
import DeleteRecordButton from "../components/DeleteRecordButton";
import { useState, useRef, useEffect } from "react";
import { Search, Upload, FolderOpen, FolderInput, Download, RefreshCw } from "lucide-react";
import { api, post, patch, pickLocalDirectoryForKbSync, syncLocalCustomerFilesToKb, type Row } from "../api";
import { Badge, Empty, Card, Modal, Field, Notice, getError } from "../components/ui";
import CartoonLoading from "../components/CartoonLoading";
import ImageLightbox, { type LightboxImage } from "../components/ImageLightbox";
import { type Ctx, useRowsState, verifiedKnowledge } from "../context";
import KnowledgeDirectories, { CategoryCombobox, type KnowledgeCategory, type CategoryInfo } from "./KnowledgeDirectories";
import KnowledgeImageLibrary from "./KnowledgeImageLibrary";
import { KB_INPUT_ACCEPT, validateKnowledgeUploadsBeforeSend } from "../utils/knowledgeUploadCheck";
export default function Knowledge(
  c: Ctx & { initialCategoryId?: string; onConsumeInitialCategory?: () => void },
) {
  const { rows, loading: knowledgeLoading } = useRowsState("/knowledge", c.version),
    [tree,setTree] = useState<KnowledgeCategory[]>([]),
    [categories,setCategories] = useState<CategoryInfo[]>([]),
    [kbImages, setKbImages] = useState<Row[]>([]),
    [kbImagesLoading, setKbImagesLoading] = useState(false),
    [selected,setSelected] = useState(c.initialCategoryId || "all"),
    [category,setCategory] = useState(""),
    [q, setQ] = useState(""),
    [status, setStatus] = useState("all"),
    [batch, setBatch] = useState<Row | null>(null),
    [doc, setDoc] = useState<Row | null>(null),
    [busy, setBusy] = useState(false),
    [uploadError, setUploadError] = useState(""),
    [addDirModal, setAddDirModal] = useState<{ parentId: string; name: string } | null>(null),
    [renameDirModal, setRenameDirModal] = useState<{ info: CategoryInfo; name: string } | null>(null),
    [delDirModal, setDelDirModal] = useState<{ info: CategoryInfo; moveTo: string } | null>(null),
    [moveModal, setMoveModal] = useState<{ ids: string[]; label: string; currentPath?: string; targetId: string } | null>(null),
    [selectedDocIds, setSelectedDocIds] = useState<string[]>([]),
    [customerFileCat, setCustomerFileCat] = useState<string>("all"),
    [dirBusy, setDirBusy] = useState(false),
    [localSyncDir, setLocalSyncDir] = useState<string>(""),
    [localBrowserFiles, setLocalBrowserFiles] = useState<File[]>([]),
    [syncingLocalKb, setSyncingLocalKb] = useState<boolean>(false),
    [zoomImg, setZoomImg] = useState<LightboxImage | null>(null);
  const normal = useRef<HTMLInputElement>(null),
    directory = useRef<HTMLInputElement>(null),
    localSyncDirInput = useRef<HTMLInputElement>(null);
  function loadCategories() {
    return api<Row>('/knowledge/categories')
      .then((d) => {
        setTree(d.tree);
        setCategories(d.categories);
      })
      .catch(() => c.notify('知识库目录加载失败，请刷新重试'));
  }
  function loadKbImages(silent = false) {
    if (!silent) setKbImagesLoading(true);
    return api<Row>('/knowledge/images', { cache: 'no-store' })
      .then((d) => {
        setKbImages(d.items || []);
      })
      .catch(() => {})
      .finally(() => {
        if (!silent) setKbImagesLoading(false);
      });
  }
  useEffect(() => {
    void loadCategories();
    void loadKbImages();
    api<Row>("/crm/wechat-sync/config")
      .then((cfg) => {
        if (cfg?.local_kb_sync_dir) setLocalSyncDir(String(cfg.local_kb_sync_dir));
      })
      .catch(() => {});
  }, [c.version]);

  async function handlePickLocalSyncDir() {
    try {
      const res = await pickLocalDirectoryForKbSync({
        prompt: "请选择需要智能匹配到客户知识库的本地文件夹",
        initial_dir: localSyncDir,
      });
      if (res.fallback_browser) {
        localSyncDirInput.current?.click();
        return;
      }
      if (!res.cancelled && res.path) {
        setLocalSyncDir(res.path);
        setLocalBrowserFiles([]);
        c.notify(`已选择本地文件夹：${res.path}，点击「智能同步到客户知识库」即可自动归入对应客户目录`);
      }
    } catch (e) {
      c.notify(getError(e));
    }
  }

  async function handleRunLocalKbSmartSync(filesOverride?: File[]) {
    const bFiles = filesOverride ?? localBrowserFiles;
    if (!localSyncDir.trim() && bFiles.length === 0) {
      c.notify("请先点击「选择本地文件位置」指定客户资料文件夹");
      return;
    }
    setSyncingLocalKb(true);
    try {
      const res = await c.run(() =>
        syncLocalCustomerFilesToKb({
          dir_path: localSyncDir.trim(),
          browser_files: bFiles.length > 0 ? bFiles : null,
          dir_label: localSyncDir.trim() || "本地所选目录",
        }),
      );
      if (res) {
        c.notify(res.message || "本地文件智能匹配同步完成");
        void loadCategories();
      }
    } finally {
      setSyncingLocalKb(false);
    }
  }
  useEffect(() => {
    if (c.initialCategoryId && categories.length) {
      const target = categories.find((x) => x.id === c.initialCategoryId);
      if (target) {
        setSelected(target.id);
        setCategory(target.leaf ? target.id : "");
        c.onConsumeInitialCategory?.();
      }
    }
  }, [c.initialCategoryId, categories]);
  useEffect(() => {
    setSelectedDocIds((prev) => prev.filter((id) => rows.some((r) => r.id === id && !r.read_only)));
  }, [rows]);
  function selectDirectory(id:string) {
    setSelected(id);
    setCustomerFileCat("all");
    setCategory(categories.find(c=>c.id===id)?.leaf?id:'');
  }
  function docsUnderPath(path?: string) {
    if (!path) return [];
    return rows.filter((r) => r.category_path === path || r.category_path?.startsWith(path + '/'));
  }
  function subtreeIdsOf(targetId: string): Set<string> {
    const targetPath = categories.find((x) => x.id === targetId)?.path;
    const out = new Set<string>([targetId]);
    if (!targetPath) return out;
    for (const item of categories) {
      if (item.path === targetPath || item.path.startsWith(targetPath + '/')) {
        out.add(item.id);
      }
    }
    return out;
  }
  async function submitCreateDir() {
    if (!addDirModal || !addDirModal.name.trim() || dirBusy) return;
    setDirBusy(true);
    try {
      const res = await c.run(() =>
        post('/knowledge/categories', {
          parent_id: addDirModal.parentId || null,
          name: addDirModal.name.trim(),
        }),
      );
      if (res) {
        setTree(res.tree);
        setCategories(res.categories);
        if (res.created?.id) {
          setSelected(res.created.id);
          setCategory(res.created.id);
        }
        const migrated = Number(res.migrated_docs_count || 0);
        c.notify(
          migrated > 0
            ? `已新建目录「${res.created?.path || addDirModal.name.trim()}」，原目录内 ${migrated} 份资料已自动移入`
            : `已新建目录「${res.created?.path || addDirModal.name.trim()}」`,
        );
        setAddDirModal(null);
      }
    } finally {
      setDirBusy(false);
    }
  }
  async function submitRenameDir() {
    if (!renameDirModal || !renameDirModal.name.trim() || dirBusy) return;
    setDirBusy(true);
    try {
      const res = await c.run(() =>
        patch(`/knowledge/categories/${encodeURIComponent(renameDirModal.info.id)}`, {
          name: renameDirModal.name.trim(),
        }),
      );
      if (res) {
        setTree(res.tree);
        setCategories(res.categories);
        c.notify(`已将目录重命名为「${res.renamed?.name || renameDirModal.name.trim()}」`);
        setRenameDirModal(null);
      }
    } finally {
      setDirBusy(false);
    }
  }
  async function submitDeleteDir() {
    if (!delDirModal || dirBusy) return;
    const affected = docsUnderPath(delDirModal.info.path);
    if (affected.length > 0 && !delDirModal.moveTo) {
      c.notify('请先选择目录内现有资料的转移目标目录');
      return;
    }
    setDirBusy(true);
    try {
      const qs = delDirModal.moveTo
        ? `?move_to_category_id=${encodeURIComponent(delDirModal.moveTo)}`
        : '';
      const res = await c.run(() =>
        api<Row>(`/knowledge/categories/${encodeURIComponent(delDirModal.info.id)}${qs}`, {
          method: 'DELETE',
        }),
      );
      if (res) {
        setTree(res.tree);
        setCategories(res.categories);
        const removedIds = subtreeIdsOf(delDirModal.info.id);
        if (removedIds.has(selected)) {
          setSelected(delDirModal.moveTo || 'all');
          setCategory(delDirModal.moveTo || '');
        } else if (removedIds.has(category)) {
          setCategory('');
        }
        const moved = Number(res.moved_docs_count || 0);
        c.notify(
          moved > 0
            ? `已删除目录「${delDirModal.info.name}」，并将 ${moved} 份资料转移至目标目录`
            : `已删除目录「${delDirModal.info.name}」`,
        );
        setDelDirModal(null);
      }
    } finally {
      setDirBusy(false);
    }
  }
  async function submitMoveDocs() {
    if (!moveModal || !moveModal.targetId || dirBusy) return;
    setDirBusy(true);
    try {
      const res = await c.run(() =>
        post('/knowledge/move', {
          ids: moveModal.ids,
          category_id: moveModal.targetId,
        }),
      );
      if (res) {
        c.notify(`已将 ${res.moved_count} 份资料转移至「${res.category_path}」，内容与核验状态保留`);
        setSelectedDocIds((prev) => prev.filter((id) => !moveModal.ids.includes(id)));
        setMoveModal(null);
      }
    } finally {
      setDirBusy(false);
    }
  }
  const selectedInfo = categories.find(c=>c.id===selected);
  const selectedPath = selectedInfo?.path;
  const isImageDirectorySelected = Boolean(selectedInfo?.is_image_dir || selected === 'production-images');
  const isCustomerDirectorySelected = Boolean(selectedInfo?.is_customer_dir || selected === 'customers');
  const customerDocsCount = rows.filter((r) => r.category_path === '7-客户档案' || r.category_path?.startsWith('7-客户档案/')).length;
  const docCategories = categories.filter((item) => !item.is_image_dir);
  const treeCountRows = [...rows, ...kbImages];
  async function preview(files: FileList | null) {
    if (!files?.length) return;
    if (!categories.some(c=>c.id===category&&c.leaf)) {c.notify("请先选择对应的末级目录");return;}
    const list = Array.from(files);
    if (normal.current) normal.current.value = "";
    if (directory.current) directory.current.value = "";
    setUploadError("");
    setBusy(true);
    try {
      const check = await validateKnowledgeUploadsBeforeSend(list);
      if (!check.ok) {
        const previewList = check.errors.slice(0, 6).join("；");
        const suffix = check.errors.length > 6 ? `（另有 ${check.errors.length - 6} 项未列出）` : "";
        const msg = `校验未通过，已禁止整批导入：${previewList}${suffix}`;
        setUploadError(msg);
        c.notify(msg);
        return;
      }
      const form = new FormData();
      form.append("category_id", category);
      list.forEach((f) =>
        form.append("files", f, f.webkitRelativePath || f.name),
      );
      const result = await c.run(() =>
        api("/knowledge/preview", { method: "POST", body: form }),
      );
      if (result) {
        setUploadError("");
        setBatch(result);
      }
    } finally {
      setBusy(false);
    }
  }
  const baseShown = rows.filter(
    (r) =>
      (status === "all" || r.status === status) &&
      (selected === "all" || selectedPath && (r.category_path === selectedPath || r.category_path?.startsWith(selectedPath+"/"))) &&
      (r.title + r.path + (r.category_path||"") + (r.file_category_label || "")).includes(q),
  );
  const customerCatCounts: Array<[string, number]> = isCustomerDirectorySelected
    ? (() => {
        const m = new Map<string, number>();
        for (const r of baseShown) {
          const lbl = String(r.file_category_label || "");
          if (lbl) m.set(lbl, (m.get(lbl) || 0) + 1);
        }
        return Array.from(m.entries());
      })()
    : [];
  const shown =
    isCustomerDirectorySelected && customerFileCat !== "all"
      ? baseShown.filter((r) => r.file_category_label === customerFileCat)
      : baseShown;
  const knowledgePage = usePagination(shown, JSON.stringify([selected, status, q, customerFileCat]));
  return (
    <>
      <div className="mini-stats">
        <span>
          <strong>{rows.length}</strong> 全部资料
        </span>
        <span>
          <strong>{verifiedKnowledge(rows).length}</strong>{" "}
          已核验可引用
        </span>
        <span>
          <strong>{rows.filter((r) => r.status === "pending").length}</strong>{" "}
          待核实
        </span>
        <span>
          <strong>{rows.filter((r) => r.status === "template").length}</strong>{" "}
          模板资料
        </span>
        <span
          role="button"
          tabIndex={0}
          style={{ cursor: "pointer" }}
          title="点击进入「6-内容生产 / 图片」存储图库"
          onClick={() => selectDirectory("production-images")}
          onKeyDown={(e) => { if (e.key === "Enter" || e.key === " ") selectDirectory("production-images"); }}
        >
          <strong>{kbImages.length}</strong>{" "}
          存储图库
        </span>
        <span
          role="button"
          tabIndex={0}
          style={{ cursor: "pointer" }}
          title="点击进入「7-客户档案」查看微信客户与 CRM 共享知识档案"
          onClick={() => selectDirectory("customers")}
          onKeyDown={(e) => { if (e.key === "Enter" || e.key === " ") selectDirectory("customers"); }}
        >
          <strong>{customerDocsCount}</strong>{" "}
          客户档案(CRM共享)
        </span>
      </div>
      <div className="kb-layout"><KnowledgeDirectories tree={tree} categories={categories} rows={treeCountRows} selected={selected} onSelect={selectDirectory} onAddDir={(parentId) => setAddDirModal({ parentId: parentId || '', name: '' })} onRenameDir={(info) => setRenameDirModal({ info, name: info.name })} onDeleteDir={(info) => setDelDirModal({ info, moveTo: '' })}/><div className="kb-content">
      {isImageDirectorySelected ? (
        <KnowledgeImageLibrary
          ctx={c}
          categories={categories}
          selectedCategoryId={selected}
          selectedPath={selectedPath || "6-内容生产/图片"}
          images={kbImages}
          loading={kbImagesLoading}
          onChanged={() => void loadKbImages(true)}
        />
      ) : (
      <>
      {isCustomerDirectorySelected && (
        <div className="kb-crm-shared-banner">
          <div style={{ flex: "1 1 360px" }}>
            <strong>7-客户档案 · 用户与客户往来文件及图片共享目录（CRM 联动）</strong>
            <p>
              专门沉淀您与每位微信客户之间互发的文件（PDF / Word / Excel 等）、聊天图片、体检报告、保单及方案附件；日常微信文字沟通纪要独立保存在 CRM「跟进与沟通纪要」，不再重复入库。该目录默认启用隐私隔离，不会被公域获客 AI 写手自动引用。
            </p>
            <div style={{ display: "flex", gap: 8, flexWrap: "wrap", alignItems: "center", marginTop: 10 }}>
              <input
                value={localSyncDir}
                onChange={(e) => {
                  setLocalSyncDir(e.target.value);
                  setLocalBrowserFiles([]);
                }}
                placeholder="选择或输入客户本地资料文件夹路径，按客户名智能匹配拉取…"
                style={{ flex: "1 1 240px", maxWidth: 420 }}
              />
              <button type="button" onClick={() => void handlePickLocalSyncDir()} disabled={syncingLocalKb}>
                <FolderOpen size={14} /> 选择本地文件位置
              </button>
              <button
                type="button"
                className="primary"
                onClick={() => void handleRunLocalKbSmartSync()}
                disabled={syncingLocalKb || (!localSyncDir.trim() && localBrowserFiles.length === 0)}
                data-testid="kb-smart-sync-local-btn"
              >
                <RefreshCw size={14} /> {syncingLocalKb ? "智能匹配同步中…" : "同步本地文件到客户知识库"}
              </button>
              <input
                hidden
                multiple
                ref={localSyncDirInput}
                type="file"
                {...({ webkitdirectory: "", directory: "" } as any)}
                onChange={(e) => {
                  const arr = e.target.files ? Array.from(e.target.files) : [];
                  if (arr.length > 0) {
                    const firstRel = String((arr[0] as any).webkitRelativePath || arr[0].name);
                    const folderName = firstRel.includes("/") ? firstRel.split("/")[0] : "本地所选文件夹";
                    setLocalSyncDir(`${folderName}（已选 ${arr.length} 个文件）`);
                    setLocalBrowserFiles(arr);
                  }
                  e.target.value = "";
                }}
              />
            </div>
          </div>
          <div style={{ display: "flex", gap: 8, flexWrap: "wrap", alignItems: "flex-start" }}>
            <a
              className="crm-btn-link"
              href={`/api/knowledge/export-zip?category_id=${encodeURIComponent(selected || "customers")}`}
              download
            >
              <Download size={14} /> 打包下载目录及文件 (.zip)
            </a>
            {c.can("crm-customers") && (
              <button className="primary" onClick={() => c.go("crm-customers")}>
                进入 CRM 客户档案
              </button>
            )}
            {c.can("crm-wechat-sync") && (
              <button onClick={() => c.go("crm-wechat-sync")}>
                微信 / WorkBuddy 同步
              </button>
            )}
          </div>
        </div>
      )}
      <Card
        title="接入已有知识库"
        subtitle="选择共享知识库的末级目录，再上传文件或文件夹。"
      >
        <div className="import-layout">
          <div className="upload-info">
            <span className="feature-icon">
              <FolderOpen size={26} />
            </span>
            <div>
              <h3>让写手读懂你的业务积累</h3>
              <p>
                支持 Markdown、TXT、PDF、Word、CSV 及图片（PNG、JPG、JPEG、WebP、GIF、BMP），支持多选批量上传，不支持压缩包上传。
                <br />
                单文件控制在 50MB 以内，每次批量上传最多 50 个文件；可直接多选文件批量上传，或点击「上传知识库目录」上传整个文件夹。
              </p>
            </div>
          </div>
          <div className="upload-actions">
            <Field label="导入末级目录">
              <CategoryCombobox
                categories={docCategories}
                value={category}
                disabled={busy}
                ariaLabel="导入末级目录"
                placeholder="输入名称模糊筛选或选择导入末级目录"
                onChange={(nextId) => {
                  setCategory(nextId);
                  setSelected(nextId || 'all');
                }}
              />
            </Field>
            <div className="button-row">
              <button disabled={busy||!category} onClick={() => normal.current?.click()}>
                <Upload size={16} />
                上传文件
              </button>
              <button
                disabled={busy||!category}
                className="primary"
                onClick={() => directory.current?.click()}
              >
                <FolderOpen size={16} />
                上传知识库目录
              </button>
            </div>
          </div>
        </div>
        <input
          hidden
          multiple
          ref={normal}
          type="file"
          accept={KB_INPUT_ACCEPT}
          onChange={(e) => preview(e.target.files)}
        />
        <input
          hidden
          multiple
          ref={directory}
          type="file"
          {...({ webkitdirectory: "", directory: "" } as any)}
          onChange={(e) => preview(e.target.files)}
        />
        {busy && <CartoonLoading compact text="正在校验并提取文件，生成导入预览，请稍等…" />}
        {uploadError && (
          <p role="alert" className="error-text" style={{ marginTop: 10 }}>
            {uploadError}
          </p>
        )}
        <Notice>
          每批文件归入同一个末级目录。写手根据文体和任务从共享库检索相关的已核验、未过期资料。
        </Notice>
      </Card>
      <Card
        title="知识资产"
        subtitle={`${selectedPath || '全部资料'} · 当前筛选 ${shown.length} 条`}
        action={
          <div style={{ display: "flex", gap: 10, alignItems: "center", flexWrap: "wrap" }}>
            <a
              className="crm-btn-link"
              href={`/api/knowledge/export-zip?category_id=${encodeURIComponent(selected || "all")}`}
              download
              data-testid="kb-export-zip-btn"
              title="按当前知识库目录树层级结构打包下载文件夹及原文件"
            >
              <Download size={15} />{" "}
              {selected === "all" ? "打包下载全部目录及文件 (.zip)" : `打包下载「${selectedInfo?.name || "当前目录"}」(.zip)`}
            </a>
            <div className="search-box">
              <Search size={16} />
              <input
                aria-label="搜索知识"
                placeholder="搜索标题或目录"
                value={q}
                onChange={(e) => setQ(e.target.value)}
              />
            </div>
          </div>
        }
      >
        <div className="tabs">
          {[
            ["all", "全部"],
            ["verified", "已核验"],
            ["pending", "待核验"],
            ["template", "模板"],
            ["archived", "归档"],
          ].map(([k, n]) => (
            <button
              className={status === k ? "active" : ""}
              onClick={() => setStatus(k)}
              key={k}
            >
              {n}
            </button>
          ))}
        </div>
        {isCustomerDirectorySelected && customerCatCounts.length > 0 && (
          <div
            style={{
              display: "flex",
              gap: 6,
              flexWrap: "wrap",
              alignItems: "center",
              marginBottom: 10,
              padding: "8px 10px",
              background: "#f8fafc",
              border: "1px solid #e2e8f0",
              borderRadius: 8,
            }}
          >
            <span style={{ fontSize: 12, color: "#64748b", fontWeight: 600 }}>文件分类筛选：</span>
            <button
              type="button"
              className={customerFileCat === "all" ? "primary" : ""}
              onClick={() => setCustomerFileCat("all")}
            >
              全部分类 ({baseShown.length})
            </button>
            {customerCatCounts.map(([catLbl, cnt]) => (
              <button
                key={catLbl}
                type="button"
                className={customerFileCat === catLbl ? "primary" : ""}
                onClick={() => setCustomerFileCat(catLbl)}
              >
                {catLbl} ({cnt})
              </button>
            ))}
          </div>
        )}
        {selectedDocIds.length > 0 && (
          <div className="kb-batch-bar">
            <span>已选中 <strong>{selectedDocIds.length}</strong> 份资料</span>
            <div className="button-row">
              <button
                type="button"
                className="primary"
                onClick={() =>
                  setMoveModal({
                    ids: [...selectedDocIds],
                    label: `已选中的 ${selectedDocIds.length} 份资料`,
                    targetId: '',
                  })
                }
              >
                <FolderInput size={14} />
                批量转移目录
              </button>
              <button type="button" onClick={() => setSelectedDocIds([])}>
                取消选择
              </button>
            </div>
          </div>
        )}
        {knowledgeLoading && !rows.length ? (
          <CartoonLoading text="正在加载知识资产，请稍等…" />
        ) : shown.length ? (
          <div className="table-scroll">
            <table>
              <thead>
                <tr>
                  <th className="kb-check-col">
                    {(() => {
                      const pageWritable = knowledgePage.items.filter((item) => !item.read_only).map((item) => item.id);
                      const allChecked = pageWritable.length > 0 && pageWritable.every((id) => selectedDocIds.includes(id));
                      return (
                        <input
                          type="checkbox"
                          aria-label="全选当前页可转移资料"
                          disabled={pageWritable.length === 0}
                          checked={allChecked}
                          onChange={(e) => {
                            if (e.target.checked) {
                              setSelectedDocIds((prev) => Array.from(new Set([...prev, ...pageWritable])));
                            } else {
                              setSelectedDocIds((prev) => prev.filter((id) => !pageWritable.includes(id)));
                            }
                          }}
                        />
                      );
                    })()}
                  </th>
                  <th>知识条目 / 原始路径</th>
                  <th>状态</th>
                  <th>字符数</th>
                  <th>操作</th>
                </tr>
              </thead>
              <tbody>
                {knowledgePage.items.map((r) => (
                  <tr key={r.id}>
                    <td className="kb-check-col">
                      <input
                        type="checkbox"
                        aria-label={`选择 ${r.title}`}
                        disabled={Boolean(r.read_only)}
                        checked={selectedDocIds.includes(r.id)}
                        onChange={(e) => {
                          if (e.target.checked) {
                            setSelectedDocIds((prev) => (prev.includes(r.id) ? prev : [...prev, r.id]));
                          } else {
                            setSelectedDocIds((prev) => prev.filter((id) => id !== r.id));
                          }
                        }}
                      />
                    </td>
                    <td>
                      <div style={{ display: "flex", gap: 10, alignItems: "center" }}>
                        {(r.crm_file_id || r.kb_file_id) && r.media_kind === "image" && (
                          <img
                            src={
                              r.crm_file_id
                                ? `/api/crm/files/${encodeURIComponent(r.crm_file_id)}?inline=1`
                                : `/api/knowledge/${encodeURIComponent(r.id)}/file?inline=1`
                            }
                            alt={r.title}
                            loading="lazy"
                            style={{
                              width: 44,
                              height: 44,
                              objectFit: "cover",
                              borderRadius: 6,
                              border: "1px solid #e2e8f0",
                              flexShrink: 0,
                            }}
                          />
                        )}
                        <div>
                          <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
                            <strong className="table-title">{r.title}</strong>
                            {r.file_category_label && (
                              <span
                                style={{
                                  display: "inline-flex",
                                  padding: "1px 7px",
                                  borderRadius: 999,
                                  fontSize: 11,
                                  fontWeight: 600,
                                  background: "#eff6ff",
                                  color: "#1d4ed8",
                                  border: "1px solid #bfdbfe",
                                }}
                              >
                                {r.file_category_label}
                              </span>
                            )}
                          </div>
                          <small className="kb-category-path">
                            归档：{r.category_path || "待归类"}
                            {r.sender_label ? ` · ${r.sender_label}` : ""}
                            {r.sent_at ? ` · ${r.sent_at}` : ""}
                          </small>
                          <small>原始路径：{r.path}</small>
                        </div>
                      </div>
                    </td>
                    <td>
                      <Badge value={r.status} />
                    </td>
                    <td>{r.characters}</td>
                    <td>
                      <div className="button-row">
                        <button
                          className="text-button"
                          onClick={() =>
                            c.run(async () => {
                              const d = await api("/knowledge/" + r.id);
                              setDoc({
                                ...d,
                                _savedText: d.text,
                                _savedValid: d.valid_until || null,
                              });
                            })
                          }
                        >
                          {r.media_kind === "image" ? "预览大图" : "查看内容"}
                        </button>
                        {r.crm_file_id ? (
                          <a
                            className="text-button"
                            href={`/api/crm/files/${encodeURIComponent(r.crm_file_id)}`}
                            download
                            style={{ textDecoration: "none", display: "inline-flex", alignItems: "center", gap: 3 }}
                          >
                            <Download size={13} /> 下载原件
                          </a>
                        ) : r.kb_file_id ? (
                          <a
                            className="text-button"
                            href={`/api/knowledge/${encodeURIComponent(r.id)}/file`}
                            download
                            style={{ textDecoration: "none", display: "inline-flex", alignItems: "center", gap: 3 }}
                          >
                            <Download size={13} /> 下载原图
                          </a>
                        ) : null}
                        {!r.read_only && (
                          <button
                            type="button"
                            className="text-button"
                            onClick={() =>
                              setMoveModal({
                                ids: [r.id],
                                label: r.title,
                                currentPath: r.category_path || "待归类",
                                targetId: r.category_id || "",
                              })
                            }
                          >
                            转移目录
                          </button>
                        )}
                        {c.me.role !== "member" && <DeleteRecordButton run={c.run} url={`/knowledge/${r.id}`}
                          label="知识" name={r.title} textButton description="引用此知识的稿件需要重新核验。" />}
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <Empty
            title="这里还没有知识资产"
            body="上传你的现有知识库，预览后确认；或切换筛选条件。"
          />
        )}
        <Pagination label="知识资产" state={knowledgePage} />
      </Card>
      </>
      )}
      </div></div>
      {batch && (
        <Modal title="确认知识库导入" onClose={() => setBatch(null)}>
          <p className="muted">
            导入位置：{batch.category_path}<br/>
            共 {batch.items.length}{" "}
            个文件。同一末级目录中相同路径和内容的文件只保留一份。
          </p>
          {batch.ignored?.length > 0 && (
            <Notice>
              已跳过{batch.ignored.length}个非知识文件或隐藏元数据：
              {batch.ignored.map((f: Row) => f.path).join("、")}
            </Notice>
          )}
          <PaginatedList<Row> items={batch.items} label="知识导入预览" compact>
            {(items, offset) => <div className="preview-list">
            {items.map((r, i) => (
              <div key={offset + i}>
                <strong>{r.path}</strong>
                <Badge value={r.duplicate ? "已存在，将跳过" : r.status} />
                {r.media_kind === "image" && r.preview_url && (
                  <div style={{ margin: "6px 0", background: "#f8fafc", border: "1px solid #e2e8f0", borderRadius: 8, padding: 6, textAlign: "center" }}>
                    <img
                      src={r.preview_url}
                      alt={r.file_name || r.title}
                      title="点击放大查看图片"
                      style={{ maxWidth: "100%", maxHeight: 160, borderRadius: 4, objectFit: "contain", cursor: "zoom-in" }}
                      onClick={() => setZoomImg({ src: r.preview_url, alt: r.file_name || r.title })}
                    />
                  </div>
                )}
                <p>{r.preview}</p>
              </div>
            ))}
            </div>}
          </PaginatedList>
          <div className="modal-actions">
            <button onClick={() => setBatch(null)}>取消</button>
            <button
              className="primary"
              onClick={() =>
                c.run(async () => {
                  await post("/knowledge/confirm", { batch_id: batch.id });
                  setBatch(null);
                }, "知识库导入完成")
              }
            >
              确认导入
            </button>
          </div>
        </Modal>
      )}
      {doc && (
        <Modal title={doc.title} onClose={() => setDoc(null)}>
          <p className="muted">
            归档目录：{doc.category_path||'待归类'}
            {doc.file_category_label ? ` · 文件分类：${doc.file_category_label}` : ""}
            {doc.sender_label ? ` · ${doc.sender_label}` : ""}
            {doc.sent_at ? ` · ${doc.sent_at}` : ""}
            <br/>原始路径：{doc.path}
          </p>
          {(doc.crm_file_id || doc.kb_file_id) && (
            <div style={{ marginBottom: 12, display: "grid", gap: 8 }}>
              {doc.media_kind === "image" && (
                <div style={{ background: "#f8fafc", border: "1px solid #e2e8f0", borderRadius: 10, padding: 10, textAlign: "center" }}>
                  {(() => {
                    const docImgSrc = doc.crm_file_id
                      ? `/api/crm/files/${encodeURIComponent(doc.crm_file_id)}?inline=1`
                      : `/api/knowledge/${encodeURIComponent(doc.id)}/file?inline=1`;
                    return (
                      <img
                        src={docImgSrc}
                        alt={doc.file_name || doc.title}
                        title="点击放大查看原图"
                        style={{ maxWidth: "100%", maxHeight: "55vh", borderRadius: 6, objectFit: "contain", cursor: "zoom-in" }}
                        onClick={() => setZoomImg({ src: docImgSrc, alt: doc.file_name || doc.title, subtitle: doc.category_path })}
                      />
                    );
                  })()}
                </div>
              )}
              <div>
                <a
                  className="button-link primary"
                  href={
                    doc.crm_file_id
                      ? `/api/crm/files/${encodeURIComponent(doc.crm_file_id)}`
                      : `/api/knowledge/${encodeURIComponent(doc.id)}/file`
                  }
                  download
                >
                  <Download size={14} /> {doc.crm_file_id ? "下载原文件" : "下载原图"}（{doc.file_name || doc.title}）
                </a>
              </div>
            </div>
          )}
          {c.me.role !== 'member' && <div className="kb-reclassify"><Field label="调整归档末级目录"><CategoryCombobox categories={categories} ariaLabel="调整归档末级目录" placeholder="输入关键字模糊筛选归档目录" value={doc._categoryChoice??doc.category_id??''} onChange={nextId=>setDoc({...doc,_categoryChoice:nextId})}/></Field><button disabled={!doc._categoryChoice||doc._categoryChoice===doc.category_id} onClick={()=>c.run(async()=>{const d=await patch('/knowledge/'+doc.id,{category_id:doc._categoryChoice});setDoc({...doc,category_id:d.category_id,category_path:d.category_path,_categoryChoice:d.category_id});},'归档目录已更新；内容及核验状态保留')}>更新归档目录</button></div>}
          <textarea
            className="document-text"
            readOnly={c.me.role === "member"}
            value={doc.text}
            onChange={(e) => setDoc({ ...doc, text: e.target.value })}
          />
          {c.me.role !== "member" && (
            <Field label="资料有效期（可选）">
              <input
                type="date"
                value={doc.valid_until || ""}
                onChange={(e) =>
                  setDoc({ ...doc, valid_until: e.target.value })
                }
              />
            </Field>
          )}
          <div className="modal-actions split">
            <Badge value={doc.status} />
            {c.me.role !== "member" && (
              <div className="button-row">
                <button
                  type="button"
                  onClick={() =>
                    c.run(async () => {
                      const d = await patch("/knowledge/" + doc.id, {
                        text: doc.text,
                        valid_until: doc.valid_until || null,
                      });
                      setDoc({
                        ...d,
                        _savedText: d.text,
                        _savedValid: d.valid_until || null,
                      });
                    }, "修订已保存为待核验；受影响稿件将重新审核")
                  }
                >
                  保存修订，重新核验
                </button>
                {doc.status !== "template" && (
                  <>
                    <button
                      type="button"
                      onClick={() =>
                        c.run(async () => {
                          await patch("/knowledge/" + doc.id, {
                            status: "archived",
                          });
                          setDoc(null);
                        }, "已归档")
                      }
                    >
                      归档
                    </button>
                    <button
                      type="button"
                      className="primary"
                      disabled={
                        doc.text !== doc._savedText ||
                        (doc.valid_until || null) !== doc._savedValid
                      }
                      onClick={() =>
                        c.run(async () => {
                          await patch("/knowledge/" + doc.id, {
                            status: "verified",
                          });
                          setDoc(null);
                        }, "资料已核验，可供写手引用")
                      }
                    >
                      核验通过
                    </button>
                  </>
                )}
              </div>
            )}
          </div>
          <Notice>
            核验前请确认内容真实、适用范围和有效期。模板资料不能直接核验为业务事实。
          </Notice>
        </Modal>
      )}
      {addDirModal && (
        <Modal title="新建知识库目录" onClose={() => { if (!dirBusy) setAddDirModal(null); }}>
          <form
            onSubmit={(e) => {
              e.preventDefault();
              void submitCreateDir();
            }}
          >
            <Field label="上级目录">
              <select
                aria-label="上级目录"
                disabled={dirBusy}
                value={addDirModal.parentId}
                onChange={(e) => setAddDirModal({ ...addDirModal, parentId: e.target.value })}
              >
                <option value="">顶级目录（与 0-录音处理、2-产品库 同级）</option>
                {categories
                  .filter((item) => !item.protected && (item.depth ?? 1) < 4)
                  .map((item) => (
                    <option key={item.id} value={item.id}>
                      {item.path}
                    </option>
                  ))}
              </select>
            </Field>
            <Field label="目录名称">
              <input
                aria-label="目录名称"
                required
                autoFocus
                maxLength={40}
                disabled={dirBusy}
                value={addDirModal.name}
                placeholder="例如：宠物主粮、门店SOP、常见问题"
                onChange={(e) => setAddDirModal({ ...addDirModal, name: e.target.value })}
              />
            </Field>
            {(() => {
              const parentInfo = categories.find((x) => x.id === addDirModal.parentId);
              const existingCount = parentInfo?.leaf ? docsUnderPath(parentInfo.path).length : 0;
              if (!existingCount) return null;
              return (
                <Notice>
                  当前所选上级目录为末级目录，内含 {existingCount} 份资料；新建子目录后，原资料将自动归入该新子目录，不会丢失。
                </Notice>
              );
            })()}
            <div className="modal-actions">
              <button type="button" disabled={dirBusy} onClick={() => setAddDirModal(null)}>取消</button>
              <button type="submit" className="primary" disabled={dirBusy || !addDirModal.name.trim()}>
                {dirBusy ? "正在新建…" : "确认新建"}
              </button>
            </div>
          </form>
        </Modal>
      )}
      {renameDirModal && (
        <Modal title="重命名自定义目录" onClose={() => { if (!dirBusy) setRenameDirModal(null); }}>
          <form
            onSubmit={(e) => {
              e.preventDefault();
              void submitRenameDir();
            }}
          >
            <p className="muted">
              当前目录路径：<strong>{renameDirModal.info.path}</strong>
            </p>
            <Field label="新目录名称">
              <input
                aria-label="新目录名称"
                required
                autoFocus
                maxLength={40}
                disabled={dirBusy}
                value={renameDirModal.name}
                onChange={(e) => setRenameDirModal({ ...renameDirModal, name: e.target.value })}
              />
            </Field>
            <div className="modal-actions">
              <button type="button" disabled={dirBusy} onClick={() => setRenameDirModal(null)}>取消</button>
              <button type="submit" className="primary" disabled={dirBusy || !renameDirModal.name.trim()}>
                {dirBusy ? "保存中…" : "确认保存"}
              </button>
            </div>
          </form>
        </Modal>
      )}
      {delDirModal && (
        <Modal title="删除知识库目录" onClose={() => { if (!dirBusy) setDelDirModal(null); }}>
          {(() => {
            const affectedDocs = docsUnderPath(delDirModal.info.path);
            const excluded = subtreeIdsOf(delDirModal.info.id);
            return (
              <form
                onSubmit={(e) => {
                  e.preventDefault();
                  void submitDeleteDir();
                }}
              >
                <p>
                  确认删除目录 <strong>{delDirModal.info.path}</strong>？
                </p>
                {affectedDocs.length > 0 ? (
                  <>
                    <Notice>
                      该目录及子目录下共有 {affectedDocs.length} 份已导入资料，请先选择转移目标末级目录，删除时将自动转移并保留全部内容与核验状态。
                    </Notice>
                    <Field label="资料转移目标目录">
                      <CategoryCombobox
                        categories={categories}
                        excludeIds={excluded}
                        disabled={dirBusy}
                        ariaLabel="资料转移目标目录"
                        placeholder="输入关键字模糊筛选转移目标目录"
                        value={delDirModal.moveTo}
                        onChange={(nextId) => setDelDirModal({ ...delDirModal, moveTo: nextId })}
                      />
                    </Field>
                  </>
                ) : (
                  <p className="muted">该目录下暂无资料，删除后可随时按需重新新建。</p>
                )}
                <div className="modal-actions">
                  <button type="button" disabled={dirBusy} onClick={() => setDelDirModal(null)}>取消</button>
                  <button
                    type="submit"
                    className="danger"
                    disabled={dirBusy || (affectedDocs.length > 0 && !delDirModal.moveTo)}
                  >
                    {dirBusy ? "正在删除…" : affectedDocs.length > 0 ? "转移资料并删除目录" : "确认删除"}
                  </button>
                </div>
              </form>
            );
          })()}
        </Modal>
      )}
      {moveModal && (
        <Modal title="转移知识目录" onClose={() => { if (!dirBusy) setMoveModal(null); }}>
          <form
            onSubmit={(e) => {
              e.preventDefault();
              void submitMoveDocs();
            }}
          >
            <p className="muted">
              待转移资料：<strong>{moveModal.label}</strong>
              {moveModal.currentPath && (
                <>
                  <br />
                  当前归档目录：{moveModal.currentPath}
                </>
              )}
            </p>
            <Field label="目标末级目录">
              <CategoryCombobox
                categories={categories}
                disabled={dirBusy}
                ariaLabel="目标末级目录"
                placeholder="输入关键字模糊筛选目标末级目录"
                value={moveModal.targetId}
                onChange={(nextId) => setMoveModal({ ...moveModal, targetId: nextId })}
              />
            </Field>
            <Notice>
              目录转移仅变更归档位置，原文件内容、有效期及已核验状态均完整保留。
            </Notice>
            <div className="modal-actions">
              <button type="button" disabled={dirBusy} onClick={() => setMoveModal(null)}>取消</button>
              <button type="submit" className="primary" disabled={dirBusy || !moveModal.targetId}>
                {dirBusy ? "正在转移…" : "确认转移"}
              </button>
            </div>
          </form>
        </Modal>
      )}
      <ImageLightbox image={zoomImg} onClose={() => setZoomImg(null)} />
    </>
  );
}
