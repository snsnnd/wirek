import { useEffect, useMemo, useState } from "react";
import { AlertCircle, BookOpen, Boxes, Check, FolderPlus, Lock, Plus, RefreshCw, Search, Trash2, Wrench, X } from "lucide-react";
import { api, type PluginMcpToolMeta, type PluginPack, type PluginSkillMeta, type ProjectSummary, type StepMeta } from "../api";
import { ResizeHandle } from "./ResizeHandle";

interface PluginsViewProps {
  project: ProjectSummary | null;
  packs: PluginPack[];
  atoms: StepMeta[];
  onUpdated: () => void;
  onToast: (msg: string, tone?: "ok" | "err") => void;
}

type FilterTab = "all" | "enabled" | "disabled";

export function PluginsView({ project, packs, atoms, onUpdated, onToast }: PluginsViewProps) {
  const [query, setQuery] = useState("");
  const [filter, setFilter] = useState<FilterTab>("all");
  const [selectedPackId, setSelectedPackId] = useState<string>("");
  const [listWidth, setListWidth] = useState<number>(320);
  const [busyId, setBusyId] = useState<string>("");
  const [reloading, setReloading] = useState(false);
  const [dirsOpen, setDirsOpen] = useState(false);
  const [pluginDirs, setPluginDirs] = useState<string[]>([]);
  const [newDirInput, setNewDirInput] = useState("");
  const [loadErrors, setLoadErrors] = useState<Array<{ source: string; error: string }>>([]);
  const [pluginSkills, setPluginSkills] = useState<PluginSkillMeta[]>([]);
  const [pluginMcpTools, setPluginMcpTools] = useState<PluginMcpToolMeta[]>([]);
  const [previewSkill, setPreviewSkill] = useState<PluginSkillMeta | null>(null);
  const [previewLoading, setPreviewLoading] = useState(false);

  useEffect(() => {
    api
      .getPluginDirs()
      .then((res) => {
        setPluginDirs(res.dirs || []);
        setLoadErrors(res.load_errors || []);
      })
      .catch(() => {});
  }, []);

  useEffect(() => {
    api
      .listPluginSkills(project?.id || "")
      .then((res) => {
        setPluginSkills(res.skills || []);
        setPluginMcpTools(res.mcp_tools || []);
      })
      .catch(() => {
        setPluginSkills([]);
        setPluginMcpTools([]);
      });
  }, [project?.id, packs]);

  const openSkillPreview = async (skill: PluginSkillMeta) => {
    setPreviewSkill(skill);
    setPreviewLoading(true);
    try {
      const full = await api.getPluginSkill(skill.name, project?.id || "");
      setPreviewSkill(full);
    } catch (err: any) {
      onToast(err.message || "加载 Skill 内容失败", "err");
    } finally {
      setPreviewLoading(false);
    }
  };

  const handleReloadPlugins = async () => {
    if (reloading) return;
    setReloading(true);
    try {
      const res = await api.reloadPlugins();
      setPluginDirs(res.dirs || []);
      setLoadErrors(res.load_errors || []);
      onUpdated();
      onToast(
        res.load_errors?.length
          ? `已热重载 ${res.packs_count} 个插件包（${res.load_errors.length} 个加载警告）`
          : `已热重载 ${res.packs_count} 个插件包 · ${res.steps_count} 个积木`,
        res.load_errors?.length ? "err" : "ok"
      );
    } catch (err: any) {
      onToast(err.message || "热重载失败", "err");
    } finally {
      setReloading(false);
    }
  };

  const handleSaveDirs = async (nextDirs: string[]) => {
    setReloading(true);
    try {
      const res = await api.savePluginDirs(nextDirs);
      setPluginDirs(res.dirs || []);
      setLoadErrors(res.load_errors || []);
      onUpdated();
      onToast(`外部插件目录已更新，共加载 ${res.packs_count} 个插件包`, "ok");
    } catch (err: any) {
      onToast(err.message || "保存外部插件目录失败", "err");
    } finally {
      setReloading(false);
    }
  };

  const handleAddDir = async () => {
    const cleaned = newDirInput.trim();
    if (!cleaned) return;
    if (pluginDirs.includes(cleaned)) {
      setNewDirInput("");
      return;
    }
    setNewDirInput("");
    await handleSaveDirs([...pluginDirs, cleaned]);
  };

  const atomCountByPack = useMemo(() => {
    const map = new Map<string, number>();
    for (const a of atoms) {
      map.set(a.pack_id, (map.get(a.pack_id) || 0) + 1);
    }
    return map;
  }, [atoms]);

  const filteredPacks = useMemo(() => {
    const q = query.trim().toLowerCase();
    return packs.filter((p) => {
      if (filter === "enabled" && !p.enabled) return false;
      if (filter === "disabled" && p.enabled) return false;
      if (!q) return true;
      const inPack = `${p.id} ${p.name} ${p.description || ""}`.toLowerCase().includes(q);
      if (inPack) return true;
      return atoms.some(
        (a) =>
          a.pack_id === p.id &&
          `${a.action} ${a.label} ${a.description || ""}`.toLowerCase().includes(q)
      );
    });
  }, [packs, atoms, query, filter]);

  useEffect(() => {
    if (!filteredPacks.length) return;
    if (!selectedPackId || !filteredPacks.some((p) => p.id === selectedPackId)) {
      setSelectedPackId(filteredPacks[0].id);
    }
  }, [filteredPacks, selectedPackId]);

  const selectedPack = useMemo(
    () => packs.find((p) => p.id === selectedPackId) || filteredPacks[0] || null,
    [packs, filteredPacks, selectedPackId]
  );

  const selectedAtoms = useMemo(() => {
    if (!selectedPack) return [];
    const q = query.trim().toLowerCase();
    return atoms.filter((a) => {
      if (a.pack_id !== selectedPack.id) return false;
      if (!q) return true;
      const matchPack = `${selectedPack.id} ${selectedPack.name}`.toLowerCase().includes(q);
      if (matchPack) return true;
      return `${a.action} ${a.label} ${a.description || ""}`.toLowerCase().includes(q);
    });
  }, [atoms, selectedPack, query]);

  const selectedSkills = useMemo(
    () => (selectedPack ? pluginSkills.filter((sk) => sk.pack_id === selectedPack.id) : []),
    [pluginSkills, selectedPack]
  );

  const selectedMcpTools = useMemo(
    () => (selectedPack ? pluginMcpTools.filter((t) => t.pack_id === selectedPack.id) : []),
    [pluginMcpTools, selectedPack]
  );

  const togglePack = async (pack: PluginPack) => {
    if (!project || pack.locked || busyId) return;
    setBusyId(pack.id);
    try {
      const cur = new Set(project.enabled_plugins || []);
      if (pack.enabled) cur.delete(pack.id);
      else cur.add(pack.id);
      await api.saveProject({
        ...project,
        id: project.id,
        enabled_plugins: Array.from(cur),
      });
      onUpdated();
      onToast(`${pack.name} 已${pack.enabled ? "停用" : "启用"}`, "ok");
    } catch (err: any) {
      onToast(err.message || "更新插件失败", "err");
    } finally {
      setBusyId("");
    }
  };

  const enabledCount = useMemo(() => packs.filter((p) => p.enabled).length, [packs]);

  return (
    <div className="flex-1 h-full min-h-0 flex overflow-hidden bg-white">
      {/* Left Master List (VS Code Extensions style) */}
      <aside
        style={{ width: `${listWidth}px` }}
        className="shrink-0 bg-zinc-50/70 flex flex-col h-full overflow-hidden select-none"
      >
        <div className="px-3.5 pt-3 pb-2.5 border-b border-zinc-200/80 space-y-2.5">
          <div className="flex items-center justify-between gap-2">
            <div className="flex items-center gap-2 min-w-0">
              <span className="text-[11px] font-semibold uppercase tracking-wider text-zinc-500">
                插件扩展
              </span>
              <span className="text-[11px] text-zinc-400">
                {enabledCount}/{packs.length}
              </span>
            </div>
            <div className="flex items-center gap-1 shrink-0">
              <button
                type="button"
                onClick={() => setDirsOpen((v) => !v)}
                title="配置外部插件目录"
                className={`inline-flex items-center gap-1 px-2 py-1 rounded-md border text-[11px] transition-colors ${
                  dirsOpen || pluginDirs.length > 0
                    ? "bg-indigo-50 border-indigo-200 text-indigo-700"
                    : "bg-white border-zinc-200 text-zinc-600 hover:bg-zinc-100"
                }`}
              >
                <FolderPlus className="w-3 h-3" />
                外部目录{pluginDirs.length > 0 ? ` (${pluginDirs.length})` : ""}
              </button>
              <button
                type="button"
                disabled={reloading}
                onClick={handleReloadPlugins}
                title="热重载全部内置与外部插件"
                className="inline-flex items-center gap-1 px-2 py-1 rounded-md bg-white border border-zinc-200 text-[11px] text-zinc-700 hover:bg-zinc-100 disabled:opacity-50"
              >
                <RefreshCw className={`w-3 h-3 ${reloading ? "animate-spin" : ""}`} />
                热重载
              </button>
            </div>
          </div>

          {dirsOpen && (
            <div className="p-2.5 rounded-lg bg-white border border-zinc-200/90 space-y-2">
              <div className="text-[10.5px] text-zinc-500 leading-snug">
                添加任意本地插件包目录（或包含多个插件包的父目录），保存后自动热加载：
              </div>
              <div className="flex items-center gap-1.5">
                <input
                  value={newDirInput}
                  onChange={(e) => setNewDirInput(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === "Enter") {
                      e.preventDefault();
                      handleAddDir();
                    }
                  }}
                  placeholder="/path/to/my_plugins"
                  className="flex-1 min-w-0 px-2 py-1 text-[11px] font-mono bg-zinc-50 border border-zinc-200 rounded focus:outline-none focus:ring-1 focus:ring-indigo-400"
                />
                <button
                  type="button"
                  disabled={reloading || !newDirInput.trim()}
                  onClick={handleAddDir}
                  className="px-2 py-1 rounded bg-zinc-900 text-white text-[11px] inline-flex items-center gap-0.5 hover:bg-zinc-800 disabled:opacity-40 shrink-0"
                >
                  <Plus className="w-3 h-3" />
                  添加
                </button>
              </div>
              {pluginDirs.length > 0 && (
                <div className="space-y-1 max-h-28 overflow-y-auto">
                  {pluginDirs.map((d) => (
                    <div
                      key={d}
                      className="flex items-center justify-between gap-1.5 px-2 py-1 rounded bg-zinc-50 border border-zinc-100 text-[10.5px] font-mono text-zinc-700"
                    >
                      <span className="truncate" title={d}>
                        {d}
                      </span>
                      <button
                        type="button"
                        onClick={() => handleSaveDirs(pluginDirs.filter((x) => x !== d))}
                        title="移除此目录"
                        className="p-0.5 rounded text-zinc-400 hover:text-rose-600 hover:bg-rose-50 shrink-0"
                      >
                        <Trash2 className="w-3 h-3" />
                      </button>
                    </div>
                  ))}
                </div>
              )}
              {loadErrors.length > 0 && (
                <div className="p-1.5 rounded bg-rose-50 border border-rose-200/80 text-[10px] text-rose-700 space-y-0.5">
                  {loadErrors.slice(0, 3).map((e, i) => (
                    <div key={i} className="flex items-start gap-1">
                      <AlertCircle className="w-3 h-3 shrink-0 mt-0.5" />
                      <span className="break-all">
                        {e.source}: {e.error}
                      </span>
                    </div>
                  ))}
                </div>
              )}
            </div>
          )}

          <div className="relative">
            <Search className="w-3.5 h-3.5 text-zinc-400 absolute left-2.5 top-1/2 -translate-y-1/2" />
            <input
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder="搜索插件或积木..."
              className="w-full pl-8 pr-2.5 py-1.5 text-xs bg-white border border-zinc-200 rounded-md focus:outline-none focus:ring-1 focus:ring-zinc-400"
            />
          </div>

          <div className="flex items-center gap-1 bg-zinc-200/60 p-0.5 rounded-md text-[11px]">
            {(
              [
                ["all", "全部"],
                ["enabled", "已启用"],
                ["disabled", "未启用"],
              ] as [FilterTab, string][]
            ).map(([k, label]) => (
              <button
                key={k}
                type="button"
                onClick={() => setFilter(k)}
                className={`flex-1 py-1 rounded text-center font-medium transition-colors ${
                  filter === k
                    ? "bg-white text-zinc-900 shadow-sm"
                    : "text-zinc-500 hover:text-zinc-800"
                }`}
              >
                {label}
              </button>
            ))}
          </div>
        </div>

        <div className="flex-1 overflow-y-auto divide-y divide-zinc-100">
          {filteredPacks.map((pack) => {
            const active = selectedPack?.id === pack.id;
            const count = atomCountByPack.get(pack.id) || 0;
            return (
              <div
                key={pack.id}
                onClick={() => setSelectedPackId(pack.id)}
                className={`px-3.5 py-2.5 cursor-pointer transition-colors flex items-start justify-between gap-2.5 ${
                  active
                    ? "bg-white border-l-2 border-l-zinc-900"
                    : "hover:bg-zinc-100/70 border-l-2 border-l-transparent"
                }`}
              >
                <div className="min-w-0 flex-1">
                  <div className="flex items-center gap-1.5">
                    <span
                      className={`text-[13px] font-medium truncate ${
                        active ? "text-zinc-900" : "text-zinc-700"
                      }`}
                    >
                      {pack.name}
                    </span>
                    {pack.locked && <Lock className="w-3 h-3 text-zinc-400 shrink-0" />}
                  </div>
                  <div className="text-[11px] text-zinc-500 truncate mt-0.5">
                    {pack.description || pack.id}
                  </div>
                  <div className="flex items-center gap-2 mt-1 text-[10px] font-mono text-zinc-400 flex-wrap">
                    <span>{pack.id}</span>
                    {count > 0 && <span>· {count} 积木</span>}
                    {(pack.skill_ids?.length || 0) > 0 && (
                      <span className="text-indigo-500">· {pack.skill_ids!.length} Skill</span>
                    )}
                    {(pack.mcp_tool_ids?.length || 0) > 0 && (
                      <span className="text-emerald-600">· {pack.mcp_tool_ids!.length} MCP</span>
                    )}
                  </div>
                </div>

                {/* Inline switch */}
                <button
                  type="button"
                  disabled={pack.locked || busyId === pack.id}
                  onClick={(e) => {
                    e.stopPropagation();
                    togglePack(pack);
                  }}
                  title={pack.locked ? "核心内置插件" : pack.enabled ? "停用" : "启用"}
                  className={`mt-0.5 w-8 h-4.5 rounded-full transition-colors relative shrink-0 ${
                    pack.enabled ? "bg-zinc-900" : "bg-zinc-300"
                  } ${pack.locked ? "opacity-45 cursor-not-allowed" : "cursor-pointer"}`}
                  style={{ height: "18px" }}
                >
                  <span
                    className={`block w-3.5 h-3.5 rounded-full bg-white shadow-sm transition-transform ${
                      pack.enabled ? "translate-x-4" : "translate-x-0.5"
                    }`}
                  />
                </button>
              </div>
            );
          })}
          {filteredPacks.length === 0 && (
            <div className="p-6 text-center text-xs text-zinc-400">无匹配插件</div>
          )}
        </div>
      </aside>

      <ResizeHandle
        direction="horizontal"
        value={listWidth}
        min={230}
        max={460}
        onChange={setListWidth}
      />

      {/* Right Detail Pane */}
      <main className="flex-1 min-w-0 overflow-y-auto bg-white">
        {!selectedPack ? (
          <div className="h-full flex items-center justify-center text-xs text-zinc-400">
            从左侧选择一个插件查看详情与积木清单
          </div>
        ) : (
          <div className="max-w-3xl mx-auto px-8 py-7 space-y-6">
            {/* Plugin Header */}
            <div className="pb-5 border-b border-zinc-200/80 flex items-start justify-between gap-4">
              <div className="space-y-1.5 min-w-0">
                <div className="flex items-center gap-2.5 flex-wrap">
                  <h1 className="text-lg font-semibold text-zinc-900 tracking-tight">
                    {selectedPack.name}
                  </h1>
                  <span className="px-2 py-0.5 rounded bg-zinc-100 text-zinc-600 font-mono text-[11px]">
                    {selectedPack.id}
                  </span>
                  {selectedPack.locked ? (
                    <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full bg-zinc-100 text-zinc-600 text-[11px] font-medium">
                      <Lock className="w-3 h-3" />
                      内置核心
                    </span>
                  ) : selectedPack.enabled ? (
                    <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full bg-emerald-50 text-emerald-700 text-[11px] font-medium">
                      <Check className="w-3 h-3" />
                      已启用
                    </span>
                  ) : (
                    <span className="px-2 py-0.5 rounded-full bg-zinc-100 text-zinc-500 text-[11px] font-medium">
                      未启用
                    </span>
                  )}
                </div>
                <p className="text-xs text-zinc-500 leading-relaxed">
                  {selectedPack.description}
                </p>
              </div>

              {!selectedPack.locked && (
                <button
                  type="button"
                  disabled={busyId === selectedPack.id}
                  onClick={() => togglePack(selectedPack)}
                  className={`px-3.5 py-1.5 rounded-lg text-xs font-medium shrink-0 transition-colors ${
                    selectedPack.enabled
                      ? "bg-white border border-zinc-300 text-zinc-700 hover:bg-zinc-50"
                      : "bg-zinc-900 text-white hover:bg-zinc-800"
                  }`}
                >
                  {selectedPack.enabled ? "停用插件" : "启用插件"}
                </button>
              )}
            </div>

            {/* Blocks belonging ONLY to this plugin */}
            <div className="space-y-3">
              <div className="flex items-center justify-between">
                <div className="flex items-center gap-1.5 text-xs font-semibold text-zinc-700">
                  <Boxes className="w-3.5 h-3.5 text-zinc-400" />
                  包含积木 ({selectedAtoms.length})
                </div>
              </div>

              {selectedAtoms.length === 0 ? (
                <div className="p-5 rounded-xl border border-dashed border-zinc-200 text-xs text-zinc-400 text-center">
                  该插件通过事件监听或工作台视图提供能力，无独立流程积木
                </div>
              ) : (
                <div className="divide-y divide-zinc-100 border border-zinc-200/80 rounded-xl overflow-hidden bg-white">
                  {selectedAtoms.map((atom) => {
                    const paramKeys = Object.keys(atom.params_schema?.properties || {});
                    return (
                      <div
                        key={atom.action}
                        className="px-4 py-3 hover:bg-zinc-50/70 transition-colors flex items-start justify-between gap-4"
                      >
                        <div className="min-w-0 space-y-1">
                          <div className="flex items-center gap-2">
                            <span className="text-[13px] font-medium text-zinc-900">
                              {atom.label}
                            </span>
                            <code className="text-[11px] font-mono text-indigo-600 bg-indigo-50/60 px-1.5 py-0.5 rounded">
                              {atom.action}
                            </code>
                          </div>
                          {atom.description && (
                            <div className="text-xs text-zinc-500 leading-relaxed">
                              {atom.description}
                            </div>
                          )}
                        </div>
                        {paramKeys.length > 0 && (
                          <div className="flex items-center gap-1 flex-wrap justify-end shrink-0 max-w-[220px]">
                            {paramKeys.slice(0, 4).map((pk) => (
                              <span
                                key={pk}
                                className="px-1.5 py-0.5 rounded bg-zinc-100 text-zinc-600 font-mono text-[10px]"
                              >
                                {pk}
                              </span>
                            ))}
                            {paramKeys.length > 4 && (
                              <span className="text-[10px] text-zinc-400">
                                +{paramKeys.length - 4}
                              </span>
                            )}
                          </div>
                        )}
                      </div>
                    );
                  })}
                </div>
              )}
            </div>

            {/* Plugin-attached Skills */}
            {selectedSkills.length > 0 && (
              <div className="space-y-3">
                <div className="flex items-center gap-1.5 text-xs font-semibold text-zinc-700">
                  <BookOpen className="w-3.5 h-3.5 text-indigo-500" />
                  附带 Skills ({selectedSkills.length})
                </div>
                <div className="divide-y divide-zinc-100 border border-indigo-200/70 rounded-xl overflow-hidden bg-white">
                  {selectedSkills.map((sk) => (
                    <button
                      key={sk.name}
                      type="button"
                      onClick={() => openSkillPreview(sk)}
                      className="w-full text-left px-4 py-3 hover:bg-indigo-50/40 transition-colors flex items-start justify-between gap-4"
                    >
                      <div className="min-w-0 space-y-1">
                        <div className="flex items-center gap-2">
                          <code className="text-[12px] font-mono font-medium text-indigo-700 bg-indigo-50 px-1.5 py-0.5 rounded">
                            {sk.name}
                          </code>
                        </div>
                        {sk.description && (
                          <div className="text-xs text-zinc-500 leading-relaxed">
                            {sk.description}
                          </div>
                        )}
                      </div>
                      <span className="text-[11px] text-indigo-600 shrink-0 mt-0.5">
                        预览 ▸
                      </span>
                    </button>
                  ))}
                </div>
              </div>
            )}

            {/* Plugin-attached MCP Tools */}
            {selectedMcpTools.length > 0 && (
              <div className="space-y-3">
                <div className="flex items-center gap-1.5 text-xs font-semibold text-zinc-700">
                  <Wrench className="w-3.5 h-3.5 text-emerald-600" />
                  动态 MCP 工具 ({selectedMcpTools.length})
                </div>
                <div className="divide-y divide-zinc-100 border border-emerald-200/70 rounded-xl overflow-hidden bg-white">
                  {selectedMcpTools.map((tool) => {
                    const paramKeys = Object.keys(tool.input_schema?.properties || {});
                    return (
                      <div
                        key={tool.name}
                        className="px-4 py-3 hover:bg-emerald-50/30 transition-colors flex items-start justify-between gap-4"
                      >
                        <div className="min-w-0 space-y-1">
                          <code className="text-[12px] font-mono font-medium text-emerald-700 bg-emerald-50 px-1.5 py-0.5 rounded">
                            {tool.name}
                          </code>
                          {tool.description && (
                            <div className="text-xs text-zinc-500 leading-relaxed">
                              {tool.description}
                            </div>
                          )}
                        </div>
                        {paramKeys.length > 0 && (
                          <div className="flex items-center gap-1 flex-wrap justify-end shrink-0 max-w-[220px]">
                            {paramKeys.slice(0, 4).map((pk) => (
                              <span
                                key={pk}
                                className="px-1.5 py-0.5 rounded bg-zinc-100 text-zinc-600 font-mono text-[10px]"
                              >
                                {pk}
                              </span>
                            ))}
                            {paramKeys.length > 4 && (
                              <span className="text-[10px] text-zinc-400">
                                +{paramKeys.length - 4}
                              </span>
                            )}
                          </div>
                        )}
                      </div>
                    );
                  })}
                </div>
              </div>
            )}
          </div>
        )}
      </main>

      {previewSkill && (
        <div
          className="fixed inset-0 z-50 bg-zinc-900/40 backdrop-blur-[1px] flex items-center justify-center p-6"
          onClick={() => setPreviewSkill(null)}
        >
          <div
            className="w-full max-w-3xl max-h-[82vh] bg-white rounded-2xl shadow-2xl border border-zinc-200 flex flex-col overflow-hidden"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="px-5 py-3.5 border-b border-zinc-200 flex items-center justify-between gap-3 bg-zinc-50/70">
              <div className="min-w-0 flex items-center gap-2">
                <BookOpen className="w-4 h-4 text-indigo-500 shrink-0" />
                <code className="text-sm font-mono font-semibold text-zinc-900 truncate">
                  {previewSkill.name}
                </code>
                <span className="px-1.5 py-0.5 rounded bg-indigo-50 text-indigo-600 text-[10px] font-mono">
                  {previewSkill.pack_id}
                </span>
              </div>
              <button
                type="button"
                onClick={() => setPreviewSkill(null)}
                className="p-1 rounded hover:bg-zinc-200/70 text-zinc-500"
              >
                <X className="w-4 h-4" />
              </button>
            </div>
            <div className="flex-1 overflow-y-auto p-5">
              {previewLoading ? (
                <div className="text-xs text-zinc-400 py-8 text-center">加载中...</div>
              ) : (
                <pre className="whitespace-pre-wrap break-words font-mono text-[12px] leading-relaxed text-zinc-800">
                  {previewSkill.content || previewSkill.description || "无内容"}
                </pre>
              )}
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
