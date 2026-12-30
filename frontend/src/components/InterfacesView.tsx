import React, { useCallback, useEffect, useMemo, useState } from "react";
import {
  Database,
  Pencil,
  Plus,
  RefreshCw,
  Search,
  Trash2,
  Upload,
  X,
} from "lucide-react";
import {
  api,
  type InterfaceDetail,
  type InterfaceItem,
  type InterfaceSummary,
} from "../api";
import { Select } from "./Select";

interface InterfacesViewProps {
  projectId: string;
  projectName?: string;
  activeEnv?: string;
  environments?: Array<{ name: string; description?: string }>;
}

interface ItemFormState {
  alias: string;
  category: string;
  component: string;
  attr: string;
  type: string;
  defaultValue: string;
  note: string;
}

const EMPTY_FORM: ItemFormState = {
  alias: "",
  category: "",
  component: "",
  attr: "",
  type: "",
  defaultValue: "",
  note: "",
};

function itemCategory(item: InterfaceItem): string {
  return String(item.category || item.section || "默认").trim() || "默认";
}

function interfaceKindLabel(it: InterfaceSummary): string {
  const k = String(it.kind || "").toLowerCase();
  if (k === "openapi") return "OpenAPI";
  if (k === "probe") return it.protocol ? `探测:${String(it.protocol).toUpperCase()}` : "通用探测";
  if (k === "scp") return "SCP";
  if (it.protocol) return String(it.protocol).toUpperCase();
  return "接口集";
}

function interfaceKey(it: { name: string; source?: string }): string {
  return `${it.name}|${it.source || "root"}`;
}

const METHOD_STYLES: Record<string, string> = {
  GET: "bg-emerald-50 text-emerald-700 border-emerald-200",
  POST: "bg-blue-50 text-blue-700 border-blue-200",
  PUT: "bg-amber-50 text-amber-700 border-amber-200",
  PATCH: "bg-purple-50 text-purple-700 border-purple-200",
  DELETE: "bg-rose-50 text-rose-700 border-rose-200",
};

export const InterfacesView: React.FC<InterfacesViewProps> = ({
  projectId,
  projectName,
  activeEnv = "",
  environments = [],
}) => {
  const [interfaces, setInterfaces] = useState<InterfaceSummary[]>([]);
  const [selectedKey, setSelectedKey] = useState<string>("");
  const [detail, setDetail] = useState<InterfaceDetail | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [toast, setToast] = useState("");
  const [query, setQuery] = useState("");
  const [category, setCategory] = useState("all");
  const [envFilter, setEnvFilter] = useState<string>("all");
  const [showAll, setShowAll] = useState(false);

  // Add/edit item modal state
  const [editingIndex, setEditingIndex] = useState<number | null>(null);
  const [form, setForm] = useState<ItemFormState>(EMPTY_FORM);
  const [formError, setFormError] = useState("");
  const [savingItem, setSavingItem] = useState(false);

  const showToast = (msg: string) => {
    setToast(msg);
    setTimeout(() => setToast((cur) => (cur === msg ? "" : cur)), 2600);
  };

  const loadList = useCallback(
    async (preferKey?: string) => {
      try {
        setError("");
        const list = await api.listInterfaces(projectId);
        setInterfaces(list);
        setSelectedKey((prev) => {
          const want = preferKey || prev;
          if (want && list.some((it) => interfaceKey(it) === want)) return want;
          return list[0] ? interfaceKey(list[0]) : "";
        });
      } catch (err: any) {
        setError(err.message || "加载接口库失败");
      }
    },
    [projectId]
  );

  useEffect(() => {
    setSelectedKey("");
    setDetail(null);
    setQuery("");
    setCategory("all");
    setEnvFilter("all");
    setShowAll(false);
    loadList();
  }, [projectId, loadList]);

  useEffect(() => {
    if (!selectedKey) {
      setDetail(null);
      return;
    }
    const [name, source] = selectedKey.split("|");
    let alive = true;
    setLoading(true);
    api
      .getInterface(projectId, name, source || "root")
      .then((d) => {
        if (!alive) return;
        setDetail(d);
        setCategory("all");
        setShowAll(false);
      })
      .catch((err: any) => {
        if (!alive) return;
        setDetail(null);
        setError(err.message || "加载接口定义失败");
      })
      .finally(() => {
        if (alive) setLoading(false);
      });
    return () => {
      alive = false;
    };
  }, [projectId, selectedKey]);

  const visibleInterfaces = useMemo(() => {
    if (envFilter === "all") return interfaces;
    if (envFilter === "__none__") return interfaces.filter((it) => !it.env);
    return interfaces.filter((it) => (it.env || "") === envFilter);
  }, [interfaces, envFilter]);

  const envOptions = useMemo(() => {
    const names = new Set<string>();
    for (const e of environments) names.add(e.name);
    for (const it of interfaces) if (it.env) names.add(it.env);
    return Array.from(names).sort();
  }, [environments, interfaces]);

  const selectedSummary = useMemo(
    () => interfaces.find((it) => interfaceKey(it) === selectedKey) || null,
    [interfaces, selectedKey]
  );

  const isOpenApi = detail?.kind === "openapi";
  const items = detail?.items || [];
  const endpoints = detail?.endpoints || [];

  const allItems = useMemo(
    () => items.map((raw, idx) => ({ raw, idx, cat: itemCategory(raw) })),
    [items]
  );

  const categoryOptions = useMemo(() => {
    if (isOpenApi) {
      return Array.from(new Set(endpoints.flatMap((x) => x.tags || []))).sort();
    }
    return Array.from(new Set(allItems.map((x) => x.cat))).sort();
  }, [isOpenApi, endpoints, allItems]);

  const filteredEndpoints = useMemo(() => {
    const q = query.trim().toLowerCase();
    return endpoints.filter((ep) => {
      if (category !== "all" && !(ep.tags || []).includes(category)) return false;
      if (!q) return true;
      return `${ep.method} ${ep.path} ${ep.summary || ""} ${(ep.tags || []).join(" ")}`
        .toLowerCase()
        .includes(q);
    });
  }, [endpoints, category, query]);

  const filteredItems = useMemo(() => {
    const q = query.trim().toLowerCase();
    const matched = allItems.filter(({ raw, cat }) => {
      if (category !== "all" && cat !== category) return false;
      if (!q) return true;
      return `${raw.alias || ""} ${raw.name || ""} ${cat} ${raw.component || ""} ${raw.attr || ""} ${
        raw.note || ""
      }`
        .toLowerCase()
        .includes(q);
    });
    return showAll ? matched : matched.slice(0, 300);
  }, [allItems, category, query, showAll]);

  const handleSelect = (key: string) => {
    setSelectedKey(key);
    setError("");
  };

  const handleRefresh = async () => {
    await loadList(selectedKey);
    if (selectedKey) {
      const [name, source] = selectedKey.split("|");
      try {
        setDetail(await api.getInterface(projectId, name, source || "root"));
      } catch {}
    }
  };

  const handleUpload = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    if (!file) return;
    try {
      const res = await api.importInterface(projectId, file, activeEnv);
      showToast(`已导入接口定义：${res.filename}${res.env ? ` (${res.env})` : ""}`);
      const key = `${res.name}|root`;
      await loadList(key);
      setSelectedKey(key);
    } catch (err: any) {
      showToast(`上传失败: ${err.message || err}`);
    } finally {
      e.target.value = "";
    }
  };

  const handleDeleteFile = async () => {
    if (!detail) return;
    const label = detail.title || detail.name;
    if (!window.confirm(`确认删除整个接口定义文件「${label}」？删除后不可恢复。`)) return;
    try {
      await api.deleteInterface(projectId, detail.name, detail.source || "root");
      showToast("已删除接口定义文件");
      setDetail(null);
      await loadList();
    } catch (err: any) {
      showToast(`删除失败: ${err.message || err}`);
    }
  };

  const handleChangeEnv = async (nextEnv: string) => {
    if (!detail) return;
    try {
      const saved = await api.saveInterface(projectId, detail.name, detail.source || "root", {
        env: nextEnv,
      });
      setDetail(saved);
      await loadList(interfaceKey(saved));
      showToast(nextEnv ? `已绑定到环境：${nextEnv}` : "已取消环境绑定");
    } catch (err: any) {
      showToast(`更新所属环境失败: ${err.message || err}`);
    }
  };

  const openAddItem = () => {
    setEditingIndex(-1);
    setForm(EMPTY_FORM);
    setFormError("");
  };

  const openEditItem = (idx: number) => {
    const item = items[idx] || {};
    setEditingIndex(idx);
    setForm({
      alias: String(item.alias || item.name || ""),
      category: itemCategory(item) === "默认" ? "" : itemCategory(item),
      component: String(item.component || ""),
      attr: String(item.attr || ""),
      type: String(item.type || ""),
      defaultValue:
        item.default !== undefined && item.default !== null ? String(item.default) : "",
      note: String(item.note || ""),
    });
    setFormError("");
  };

  const closeItemModal = () => {
    setEditingIndex(null);
    setFormError("");
  };

  const persistItems = async (nextItems: InterfaceItem[], okMessage: string) => {
    if (!detail) return;
    const saved = await api.saveInterface(projectId, detail.name, detail.source || "root", {
      items: nextItems,
    });
    setDetail(saved);
    await loadList(interfaceKey(saved));
    showToast(okMessage);
  };

  const saveItemModal = async () => {
    if (!detail || detail.kind === "openapi") return;
    const alias = form.alias.trim();
    const cat = form.category.trim();
    const comp = form.component.trim();
    const attr = form.attr.trim();
    const type = form.type.trim();
    const note = form.note.trim();
    if (!alias && !attr) {
      setFormError("请至少填写「别名」或「属性/路径」");
      return;
    }
    setSavingItem(true);
    setFormError("");
    try {
      const nextItems: InterfaceItem[] = items.map((x) => ({ ...x }));
      const idx = editingIndex ?? -1;
      const base: InterfaceItem = idx >= 0 && nextItems[idx] ? { ...nextItems[idx] } : {};
      base.alias = alias || (comp && attr ? `${comp}.${attr}` : attr);
      if (cat) {
        base.category = cat;
        base.section = cat;
      } else {
        delete base.category;
      }
      base.component = comp;
      base.attr = attr;
      base.type = type;
      base.default = form.defaultValue;
      if (note) base.note = note;
      else delete base.note;
      if (idx >= 0 && idx < nextItems.length) nextItems[idx] = base;
      else nextItems.push(base);
      await persistItems(nextItems, idx >= 0 ? "接口条目已更新" : "已新增接口条目");
      closeItemModal();
    } catch (err: any) {
      setFormError(`保存失败: ${err.message || err}`);
    } finally {
      setSavingItem(false);
    }
  };

  const deleteItem = async (idx: number) => {
    if (!detail || !Array.isArray(detail.items) || !detail.items[idx]) return;
    const it = detail.items[idx];
    const label = it.alias || it.attr || `#${idx + 1}`;
    if (!window.confirm(`确认删除接口条目「${label}」？`)) return;
    try {
      await persistItems(
        detail.items.filter((_, i) => i !== idx),
        "已删除接口条目"
      );
    } catch (err: any) {
      showToast(`删除失败: ${err.message || err}`);
    }
  };

  return (
    <div className="flex-1 min-w-0 h-full flex flex-col overflow-hidden bg-white">
      {/* Header toolbar */}
      <header className="shrink-0 border-b border-zinc-200/80 bg-white px-5 py-3.5 space-y-3">
        <div className="flex items-center justify-between gap-4">
          <div className="min-w-0">
            <div className="flex items-center gap-2">
              <Database className="w-4 h-4 text-zinc-500" />
              <h1 className="text-sm font-semibold text-zinc-900">接口库</h1>
              <span className="text-[11px] text-zinc-500">{projectName || projectId}</span>
            </div>
            <div className="text-[11px] text-zinc-500 mt-0.5">
              按项目归档 OpenAPI / 探测 / 自定义协议等接口定义，可在环境或流程中复用
            </div>
          </div>
          <div className="flex items-center gap-2 shrink-0">
            {toast && (
              <span className="px-2.5 py-1 rounded-md bg-zinc-900 text-white text-[11px]">
                {toast}
              </span>
            )}
            <button
              type="button"
              onClick={handleRefresh}
              title="刷新接口库"
              className="inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg border border-zinc-200 text-xs text-zinc-600 hover:bg-zinc-50"
            >
              <RefreshCw className="w-3.5 h-3.5" />
              刷新
            </button>
            <label className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-zinc-900 text-white text-xs font-medium hover:bg-zinc-800 cursor-pointer">
              <Upload className="w-3.5 h-3.5" />
              上传定义
              <input
                type="file"
                accept=".json,.yaml,.yml"
                className="hidden"
                onChange={handleUpload}
              />
            </label>
          </div>
        </div>

        <div className="flex items-center gap-2 flex-wrap">
          <Select
            value={
              visibleInterfaces.some((it) => interfaceKey(it) === selectedKey)
                ? selectedKey
                : visibleInterfaces[0]
                ? interfaceKey(visibleInterfaces[0])
                : ""
            }
            onChange={handleSelect}
            title="选择接口定义"
            ariaLabel="选择接口定义"
            options={
              visibleInterfaces.length === 0
                ? [{ value: "", label: "暂无接口定义" }]
                : visibleInterfaces.map((it) => ({
                    value: interfaceKey(it),
                    label: `[${interfaceKindLabel(it)}${it.env ? ` · ${it.env}` : " · 未绑定"}] ${it.title || it.name} (${it.count})`,
                  }))
            }
            menuMinWidth={280}
            className="min-w-[260px] max-w-[420px] px-2.5 py-1.5 text-xs text-zinc-700 bg-white border border-zinc-200 rounded-lg transition-colors hover:border-zinc-300 focus:outline-none focus:ring-2 focus:ring-indigo-500/20 focus:border-indigo-400"
          />

          <Select
            value={envFilter}
            onChange={setEnvFilter}
            title="按所属环境筛选"
            ariaLabel="按所属环境筛选"
            options={[
              { value: "all", label: "全部环境" },
              { value: "__none__", label: "未绑定环境" },
              ...envOptions.map((name) => ({ value: name, label: name })),
            ]}
            className="px-2.5 py-1.5 text-xs text-zinc-700 bg-white border border-zinc-200 rounded-lg transition-colors hover:border-zinc-300 focus:outline-none focus:ring-2 focus:ring-indigo-500/20 focus:border-indigo-400"
          />

          {detail && (
            <Select
              value={detail.env || ""}
              onChange={handleChangeEnv}
              title="修改当前接口集所属环境"
              ariaLabel="修改当前接口集所属环境"
              options={[
                { value: "", label: "所属环境: 未绑定" },
                ...Array.from(new Set([...envOptions, ...(detail.env ? [detail.env] : [])]))
                  .sort()
                  .map((name) => ({ value: name, label: `所属环境: ${name}` })),
              ]}
              className="px-2.5 py-1.5 text-xs text-zinc-700 bg-white border border-zinc-200 rounded-lg transition-colors hover:border-zinc-300 focus:outline-none focus:ring-2 focus:ring-indigo-500/20 focus:border-indigo-400"
            />
          )}

          {detail && categoryOptions.length > 0 && (
            <Select
              value={
                category !== "all" && !categoryOptions.includes(category) ? "all" : category
              }
              onChange={setCategory}
              title={isOpenApi ? "按标签筛选" : "按分类筛选"}
              ariaLabel={isOpenApi ? "按标签筛选" : "按分类筛选"}
              options={[
                {
                  value: "all",
                  label: isOpenApi
                    ? `全部标签 (${endpoints.length})`
                    : `全部分类 (${allItems.length})`,
                },
                ...categoryOptions.map((c) => ({ value: c, label: c })),
              ]}
              className="px-2.5 py-1.5 text-xs text-zinc-700 bg-white border border-zinc-200 rounded-lg transition-colors hover:border-zinc-300 focus:outline-none focus:ring-2 focus:ring-indigo-500/20 focus:border-indigo-400"
            />
          )}

          <div className="relative">
            <Search className="w-3.5 h-3.5 text-zinc-400 absolute left-2.5 top-1/2 -translate-y-1/2" />
            <input
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder="搜索路径 / 方法 / 别名..."
              className="w-56 pl-8 pr-2.5 py-1.5 text-xs bg-white border border-zinc-200 rounded-lg focus:outline-none focus:ring-1 focus:ring-zinc-400"
            />
          </div>

          {detail && !isOpenApi && (
            <button
              type="button"
              onClick={openAddItem}
              className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg bg-zinc-900 text-white text-xs font-medium hover:bg-zinc-800"
            >
              <Plus className="w-3.5 h-3.5" />
              新增条目
            </button>
          )}

          {detail && (
            <button
              type="button"
              onClick={handleDeleteFile}
              className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg border border-rose-200 text-rose-600 text-xs hover:bg-rose-50"
            >
              <Trash2 className="w-3.5 h-3.5" />
              删除定义
            </button>
          )}
        </div>
      </header>

      {/* Body */}
      <div className="flex-1 min-h-0 overflow-auto bg-zinc-50/50 p-4">
        {error && (
          <div className="mb-3 rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-xs text-rose-700">
            {error}
          </div>
        )}

        {!detail && !loading ? (
          <div className="h-full min-h-[240px] flex flex-col items-center justify-center text-zinc-400 gap-2">
            <Database className="w-8 h-8 text-zinc-300" />
            <div className="text-xs">当前项目暂无接口定义，可点击右上角「上传定义」导入 OpenAPI / JSON / YAML</div>
          </div>
        ) : loading && !detail ? (
          <div className="h-full flex items-center justify-center text-xs text-zinc-400">
            加载接口定义中...
          </div>
        ) : detail ? (
          <div className="rounded-xl border border-zinc-200 bg-white overflow-hidden">
            <div className="px-4 py-2.5 border-b border-zinc-200/80 flex items-center justify-between gap-3">
              <div className="flex items-center gap-2 min-w-0">
                <span className="px-2 py-0.5 rounded bg-zinc-100 text-zinc-600 text-[10px] font-medium">
                  {interfaceKindLabel({ ...detail, count: items.length } as InterfaceSummary)}
                </span>
                <span className="text-xs font-semibold text-zinc-800 truncate">
                  {detail.title || detail.name}
                </span>
                <span className="font-mono text-[11px] text-zinc-400 truncate">
                  {detail.filename || detail.name}
                </span>
              </div>
              <div className="text-[11px] text-zinc-400 shrink-0">
                {isOpenApi
                  ? `${filteredEndpoints.length} / ${endpoints.length} 个接口`
                  : `${filteredItems.length}${filteredItems.length < allItems.length || category !== "all" || query ? ` / ${allItems.length}` : ""} 条定义`}
              </div>
            </div>

            <div className="overflow-x-auto">
              {isOpenApi ? (
                <table className="w-full text-left border-collapse">
                  <thead>
                    <tr className="bg-zinc-50 text-[11px] text-zinc-500 border-b border-zinc-200">
                      <th className="px-4 py-2.5 font-medium w-24">方法</th>
                      <th className="px-4 py-2.5 font-medium">路径</th>
                      <th className="px-4 py-2.5 font-medium">摘要</th>
                      <th className="px-4 py-2.5 font-medium">标签</th>
                      <th className="px-4 py-2.5 font-medium">请求头</th>
                      <th className="px-4 py-2.5 font-medium w-20">Body</th>
                    </tr>
                  </thead>
                  <tbody>
                    {filteredEndpoints.map((ep, idx) => (
                      <tr
                        key={`${ep.method}-${ep.path}-${idx}`}
                        className="border-b border-zinc-100 last:border-0 hover:bg-zinc-50/60"
                      >
                        <td className="px-4 py-2.5">
                          <span
                            className={`inline-block px-1.5 py-0.5 rounded border font-mono text-[10px] font-semibold ${
                              METHOD_STYLES[ep.method] || "bg-zinc-50 text-zinc-600 border-zinc-200"
                            }`}
                          >
                            {ep.method}
                          </span>
                        </td>
                        <td className="px-4 py-2.5 font-mono text-[11.5px] text-zinc-800">
                          {ep.path}
                        </td>
                        <td className="px-4 py-2.5 text-xs text-zinc-600">
                          {ep.summary || ""}
                        </td>
                        <td className="px-4 py-2.5">
                          <div className="flex flex-wrap gap-1">
                            {(ep.tags || []).map((t) => (
                              <span
                                key={t}
                                className="px-1.5 py-0.5 rounded bg-zinc-100 text-zinc-600 text-[10px]"
                              >
                                {t}
                              </span>
                            ))}
                          </div>
                        </td>
                        <td className="px-4 py-2.5 font-mono text-[11px] text-zinc-400">
                          {(ep.headers || []).join(", ")}
                        </td>
                        <td className="px-4 py-2.5">
                          {ep.has_body ? (
                            <span className="px-1.5 py-0.5 rounded bg-indigo-50 text-indigo-700 text-[10px]">
                              有
                            </span>
                          ) : (
                            <span className="text-zinc-300">—</span>
                          )}
                        </td>
                      </tr>
                    ))}
                    {filteredEndpoints.length === 0 && (
                      <tr>
                        <td colSpan={6} className="px-4 py-10 text-center text-xs text-zinc-400">
                          暂无匹配的接口
                        </td>
                      </tr>
                    )}
                  </tbody>
                </table>
              ) : (
                <table className="w-full text-left border-collapse">
                  <thead>
                    <tr className="bg-zinc-50 text-[11px] text-zinc-500 border-b border-zinc-200">
                      <th className="px-4 py-2.5 font-medium">别名</th>
                      <th className="px-4 py-2.5 font-medium w-32">分类</th>
                      <th className="px-4 py-2.5 font-medium">组件 / 方法</th>
                      <th className="px-4 py-2.5 font-medium">属性 / 路径</th>
                      <th className="px-4 py-2.5 font-medium w-28">类型</th>
                      <th className="px-4 py-2.5 font-medium w-36">默认值</th>
                      <th className="px-4 py-2.5 font-medium w-24">操作</th>
                    </tr>
                  </thead>
                  <tbody>
                    {filteredItems.map(({ raw, idx, cat }) => (
                      <tr
                        key={idx}
                        className="border-b border-zinc-100 last:border-0 hover:bg-zinc-50/60"
                      >
                        <td className="px-4 py-2.5 font-mono text-[11.5px] font-medium text-zinc-800">
                          {raw.alias || raw.name || ""}
                        </td>
                        <td className="px-4 py-2.5">
                          <span className="px-1.5 py-0.5 rounded bg-zinc-100 text-zinc-600 text-[10px]">
                            {cat}
                          </span>
                        </td>
                        <td className="px-4 py-2.5 font-mono text-[11px] text-zinc-500">
                          {raw.component || ""}
                        </td>
                        <td className="px-4 py-2.5">
                          <div className="font-mono text-[11.5px] text-zinc-800">
                            {raw.attr || ""}
                          </div>
                          {raw.note && (
                            <div className="text-[10.5px] text-zinc-400 mt-0.5">{raw.note}</div>
                          )}
                        </td>
                        <td className="px-4 py-2.5 text-[11.5px] text-zinc-600">
                          {raw.type || ""}
                        </td>
                        <td className="px-4 py-2.5 font-mono text-[11px] text-zinc-400 break-all">
                          {raw.default ?? ""}
                        </td>
                        <td className="px-4 py-2.5 whitespace-nowrap">
                          <button
                            type="button"
                            onClick={() => openEditItem(idx)}
                            className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded text-[11px] text-zinc-600 hover:bg-zinc-100"
                          >
                            <Pencil className="w-3 h-3" />
                            编辑
                          </button>
                          <button
                            type="button"
                            onClick={() => deleteItem(idx)}
                            className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded text-[11px] text-rose-600 hover:bg-rose-50 ml-1"
                          >
                            <Trash2 className="w-3 h-3" />
                            删除
                          </button>
                        </td>
                      </tr>
                    ))}
                    {filteredItems.length === 0 && (
                      <tr>
                        <td colSpan={7} className="px-4 py-10 text-center text-xs text-zinc-400">
                          暂无匹配的接口定义
                        </td>
                      </tr>
                    )}
                    {!showAll && allItems.length > 300 && filteredItems.length === 300 && (
                      <tr>
                        <td colSpan={7} className="px-4 py-2 text-center text-xs text-zinc-500">
                          当前显示前 300 条
                          <button
                            type="button"
                            onClick={() => setShowAll(true)}
                            className="ml-2 text-indigo-600 hover:underline"
                          >
                            显示全部
                          </button>
                        </td>
                      </tr>
                    )}
                  </tbody>
                </table>
              )}
            </div>
          </div>
        ) : null}
      </div>

      {/* Item edit modal */}
      {editingIndex !== null && (
        <div
          onClick={closeItemModal}
          className="fixed inset-0 z-50 bg-zinc-900/30 backdrop-blur-[1px] flex items-center justify-center"
        >
          <div
            onClick={(e) => e.stopPropagation()}
            className="w-[540px] max-w-[94vw] bg-white rounded-xl border border-zinc-200 shadow-2xl p-4 space-y-3"
          >
            <div className="flex items-center justify-between">
              <div className="text-sm font-semibold text-zinc-900">
                {editingIndex >= 0 ? "编辑接口条目" : "新增接口条目"}
              </div>
              <button
                type="button"
                onClick={closeItemModal}
                className="p-1 rounded hover:bg-zinc-100 text-zinc-400"
              >
                <X className="w-4 h-4" />
              </button>
            </div>
            <div className="grid grid-cols-2 gap-3">
              <label className="space-y-1 text-[11px] text-zinc-600">
                别名 alias
                <input
                  value={form.alias}
                  onChange={(e) => setForm((f) => ({ ...f, alias: e.target.value }))}
                  className="w-full px-2.5 py-1.5 text-xs font-mono border border-zinc-200 rounded-lg focus:outline-none focus:ring-1 focus:ring-zinc-400"
                  placeholder="如 health.get 或 组件名.属性名"
                />
              </label>
              <label className="space-y-1 text-[11px] text-zinc-600">
                分类 category
                <input
                  list="if-category-list"
                  value={form.category}
                  onChange={(e) => setForm((f) => ({ ...f, category: e.target.value }))}
                  className="w-full px-2.5 py-1.5 text-xs border border-zinc-200 rounded-lg focus:outline-none focus:ring-1 focus:ring-zinc-400"
                  placeholder="如 http / 基本参数"
                />
                <datalist id="if-category-list">
                  {categoryOptions.map((c) => (
                    <option key={c} value={c} />
                  ))}
                </datalist>
              </label>
              <label className="space-y-1 text-[11px] text-zinc-600">
                组件 / 方法 component
                <input
                  value={form.component}
                  onChange={(e) => setForm((f) => ({ ...f, component: e.target.value }))}
                  className="w-full px-2.5 py-1.5 text-xs font-mono border border-zinc-200 rounded-lg focus:outline-none focus:ring-1 focus:ring-zinc-400"
                  placeholder="如 GET / resource"
                />
              </label>
              <label className="space-y-1 text-[11px] text-zinc-600">
                属性 / 路径 attr
                <input
                  value={form.attr}
                  onChange={(e) => setForm((f) => ({ ...f, attr: e.target.value }))}
                  className="w-full px-2.5 py-1.5 text-xs font-mono border border-zinc-200 rounded-lg focus:outline-none focus:ring-1 focus:ring-zinc-400"
                  placeholder="如 /health 或 key"
                />
              </label>
              <label className="space-y-1 text-[11px] text-zinc-600">
                类型 type
                <input
                  value={form.type}
                  onChange={(e) => setForm((f) => ({ ...f, type: e.target.value }))}
                  className="w-full px-2.5 py-1.5 text-xs font-mono border border-zinc-200 rounded-lg focus:outline-none focus:ring-1 focus:ring-zinc-400"
                  placeholder="如 http / tcp / string / 1"
                />
              </label>
              <label className="space-y-1 text-[11px] text-zinc-600">
                默认值 default
                <input
                  value={form.defaultValue}
                  onChange={(e) => setForm((f) => ({ ...f, defaultValue: e.target.value }))}
                  className="w-full px-2.5 py-1.5 text-xs font-mono border border-zinc-200 rounded-lg focus:outline-none focus:ring-1 focus:ring-zinc-400"
                  placeholder="可选"
                />
              </label>
            </div>
            <label className="block space-y-1 text-[11px] text-zinc-600">
              说明 note（可选）
              <input
                value={form.note}
                onChange={(e) => setForm((f) => ({ ...f, note: e.target.value }))}
                className="w-full px-2.5 py-1.5 text-xs border border-zinc-200 rounded-lg focus:outline-none focus:ring-1 focus:ring-zinc-400"
                placeholder="接口用途或注意事项"
              />
            </label>
            {formError && <div className="text-xs text-rose-600">{formError}</div>}
            <div className="flex justify-end gap-2 pt-1">
              <button
                type="button"
                onClick={closeItemModal}
                className="px-3 py-1.5 text-xs rounded-lg border border-zinc-200 text-zinc-600 hover:bg-zinc-50"
              >
                取消
              </button>
              <button
                type="button"
                disabled={savingItem}
                onClick={saveItemModal}
                className="px-3.5 py-1.5 text-xs rounded-lg bg-zinc-900 text-white font-medium hover:bg-zinc-800 disabled:opacity-50"
              >
                {savingItem ? "保存中..." : "保存条目"}
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
};
