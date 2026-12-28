import React, { useEffect, useMemo, useState } from "react";
import {
  ChevronRight,
  Folder,
  GitBranch,
  Globe,
  Puzzle,
  Search,
  Sparkles,
  X,
} from "lucide-react";
import { FlowListItem, InterfaceCollection, InterfaceEndpoint, PluginPack, StepMeta } from "../api";

interface FlowFolderNode {
  name: string;
  folders: Map<string, FlowFolderNode>;
  flows: FlowListItem[];
}

function buildFlowTree(flows: FlowListItem[]): FlowFolderNode {
  const root: FlowFolderNode = { name: "", folders: new Map(), flows: [] };
  for (const f of flows) {
    const parts = f.id.split("/").filter(Boolean);
    if (parts.length <= 1) {
      root.flows.push(f);
      continue;
    }
    let cur = root;
    for (let i = 0; i < parts.length - 1; i++) {
      const seg = parts[i];
      let next = cur.folders.get(seg);
      if (!next) {
        next = { name: seg, folders: new Map(), flows: [] };
        cur.folders.set(seg, next);
      }
      cur = next;
    }
    cur.flows.push(f);
  }
  return root;
}

const FlowFolderCascade: React.FC<{
  node: FlowFolderNode;
  flipLeft?: boolean;
  onSelectFlow: (flow: FlowListItem) => void;
}> = ({ node, flipLeft, onSelectFlow }) => {
  const [hoveredFolder, setHoveredFolder] = useState<string | null>(null);
  const folderEntries = useMemo(
    () => Array.from(node.folders.entries()).sort(([a], [b]) => a.localeCompare(b)),
    [node]
  );

  return (
    <div className="relative w-56 bg-white border border-zinc-200 rounded-xl shadow-xl shadow-zinc-900/10 py-1.5">
      {folderEntries.length === 0 && node.flows.length === 0 && (
        <div className="px-3 py-2 text-xs text-zinc-400">暂无可调用流程</div>
      )}

      {folderEntries.map(([fname, child]) => {
        const active = hoveredFolder === fname;
        return (
          <div
            key={fname}
            className="relative"
            onMouseEnter={() => setHoveredFolder(fname)}
          >
            <div
              className={`mx-1.5 px-2.5 py-1.5 rounded-lg flex items-center justify-between gap-2 text-xs cursor-default transition-colors ${
                active ? "bg-indigo-50 text-indigo-700 font-medium" : "text-zinc-700 hover:bg-zinc-100"
              }`}
            >
              <span className="inline-flex items-center gap-2 min-w-0">
                <Folder className="w-3.5 h-3.5 text-amber-500 shrink-0" />
                <span className="truncate">{fname}</span>
              </span>
              <ChevronRight className="w-3.5 h-3.5 text-zinc-400 shrink-0" />
            </div>

            {active && (
              <div className={`absolute top-0 z-40 ${flipLeft ? "right-full pr-1" : "left-full pl-1"}`}>
                <FlowFolderCascade node={child} flipLeft={flipLeft} onSelectFlow={onSelectFlow} />
              </div>
            )}
          </div>
        );
      })}

      {folderEntries.length > 0 && node.flows.length > 0 && (
        <div className="my-1 border-t border-zinc-100" />
      )}

      {node.flows.map((f) => {
        const base = f.id.includes("/") ? f.id.slice(f.id.lastIndexOf("/") + 1) : f.id;
        return (
          <button
            key={f.id}
            type="button"
            onMouseEnter={() => setHoveredFolder(null)}
            onClick={() => onSelectFlow(f)}
            className="w-[calc(100%-12px)] mx-1.5 px-2.5 py-1.5 rounded-lg text-left hover:bg-indigo-50/80 flex items-center gap-2 transition-colors"
          >
            <GitBranch className="w-3.5 h-3.5 text-indigo-600 shrink-0" />
            <div className="min-w-0 flex-1">
              <div className="text-xs font-medium text-zinc-800 truncate">{f.name}</div>
              <div className="text-[10px] font-mono text-indigo-500 truncate">{base}.yaml</div>
            </div>
          </button>
        );
      })}
    </div>
  );
};

export interface CascadingAddMenuProps {
  x: number;
  y: number;
  flipLeft?: boolean;
  callableFlows: FlowListItem[];
  interfaces: InterfaceCollection[];
  atoms: StepMeta[];
  packs: PluginPack[];
  scriptActionMap: Record<string, string>;
  onSelectFlow: (flow: FlowListItem) => void;
  onSelectInterface: (ep: InterfaceEndpoint, col: InterfaceCollection) => void;
  onSelectAtom: (atom: StepMeta) => void;
  onClose: () => void;
}

function methodBadgeClass(method: string): string {
  const m = method.toUpperCase();
  if (m === "GET") return "bg-emerald-50 text-emerald-700 border-emerald-200/80";
  if (m === "POST") return "bg-blue-50 text-blue-700 border-blue-200/80";
  if (m === "PUT" || m === "PATCH") return "bg-amber-50 text-amber-700 border-amber-200/80";
  if (m === "DELETE") return "bg-rose-50 text-rose-700 border-rose-200/80";
  return "bg-zinc-100 text-zinc-600 border-zinc-200";
}

export const CascadingAddMenu: React.FC<CascadingAddMenuProps> = ({
  x,
  y,
  flipLeft = false,
  callableFlows,
  interfaces,
  atoms,
  packs,
  scriptActionMap,
  onSelectFlow,
  onSelectInterface,
  onSelectAtom,
  onClose,
}) => {
  const [query, setQuery] = useState("");
  const [activeIdx, setActiveIdx] = useState(0);
  const [hoveredRoot, setHoveredRoot] = useState<"flows" | "interfaces" | "nodes" | null>(null);
  const [hoveredPlugin, setHoveredPlugin] = useState<string | null>(null);
  const [hoveredInterfaceCol, setHoveredInterfaceCol] = useState<string | null>(null);

  const totalEndpoints = useMemo(
    () => interfaces.reduce((acc, c) => acc + (c.endpoints?.length || 0), 0),
    [interfaces]
  );

  const enabledAtoms = useMemo(() => atoms.filter((a) => a.enabled), [atoms]);
  const flowTree = useMemo(() => buildFlowTree(callableFlows), [callableFlows]);

  // Group enabled atoms by plugin pack (separating custom project @action scripts into their own group)
  const pluginGroups = useMemo(() => {
    const packNameMap = new Map<string, string>();
    packs.forEach((p) => packNameMap.set(p.id, p.name));

    const map = new Map<string, { id: string; label: string; isCustom?: boolean; atoms: StepMeta[] }>();
    for (const a of enabledAtoms) {
      const isCustom = Boolean(scriptActionMap[a.action]);
      const gid = isCustom ? "__custom_scripts__" : a.pack_id || "other";
      const glabel = isCustom
        ? "项目脚本 (@action)"
        : packNameMap.get(gid) || a.group || gid;
      let grp = map.get(gid);
      if (!grp) {
        grp = { id: gid, label: glabel, isCustom, atoms: [] };
        map.set(gid, grp);
      }
      grp.atoms.push(a);
    }

    const orderMap = new Map<string, number>();
    packs.forEach((p, idx) => orderMap.set(p.id, p.order ?? idx));

    return Array.from(map.values()).sort((a, b) => {
      if (a.isCustom && !b.isCustom) return -1;
      if (!a.isCustom && b.isCustom) return 1;
      return (orderMap.get(a.id) ?? 99) - (orderMap.get(b.id) ?? 99);
    });
  }, [enabledAtoms, packs, scriptActionMap]);

  // Search mode flat results
  const trimmed = query.trim().toLowerCase();
  const searchResults = useMemo(() => {
    if (!trimmed) return [];
    const flowHits = callableFlows
      .filter((f) => `${f.id} ${f.name}`.toLowerCase().includes(trimmed))
      .map((f) => ({ kind: "flow" as const, key: `f:${f.id}`, flow: f }));
    const ifaceHits: Array<{
      kind: "interface";
      key: string;
      ep: InterfaceEndpoint;
      col: InterfaceCollection;
    }> = [];
    for (const col of interfaces) {
      for (const ep of col.endpoints || []) {
        if (`${col.title} ${ep.method} ${ep.path} ${ep.summary || ""}`.toLowerCase().includes(trimmed)) {
          ifaceHits.push({
            kind: "interface",
            key: `if:${col.name}:${ep.method}:${ep.path}`,
            ep,
            col,
          });
          if (ifaceHits.length >= 20) break;
        }
      }
      if (ifaceHits.length >= 20) break;
    }
    const atomHits = enabledAtoms
      .filter((a) => `${a.action} ${a.label} ${a.group} ${a.description || ""}`.toLowerCase().includes(trimmed))
      .slice(0, 30)
      .map((a) => ({ kind: "atom" as const, key: `a:${a.action}`, atom: a }));
    return [...flowHits, ...ifaceHits, ...atomHits];
  }, [trimmed, callableFlows, interfaces, enabledAtoms]);

  useEffect(() => {
    setActiveIdx(0);
  }, [trimmed]);

  const activePluginGroup = useMemo(
    () => pluginGroups.find((g) => g.id === hoveredPlugin) || null,
    [pluginGroups, hoveredPlugin]
  );

  return (
    <div
      style={{ left: `${x}px`, top: `${y}px` }}
      onClick={(e) => e.stopPropagation()}
      className="absolute z-30 w-60 bg-white border border-zinc-200 rounded-xl shadow-2xl shadow-zinc-900/10"
    >
      {/* Top Quick Search Input */}
      <div className="p-2 border-b border-zinc-100 flex items-center gap-2">
        <Search className="w-3.5 h-3.5 text-zinc-400 shrink-0" />
        <input
          autoFocus
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          onKeyDown={(e) => {
            if (!trimmed) return;
            if (e.key === "ArrowDown") {
              e.preventDefault();
              setActiveIdx((i) => (searchResults.length ? (i + 1) % searchResults.length : 0));
            } else if (e.key === "ArrowUp") {
              e.preventDefault();
              setActiveIdx((i) =>
                searchResults.length ? (i - 1 + searchResults.length) % searchResults.length : 0
              );
            } else if (e.key === "Enter" && searchResults[activeIdx]) {
              e.preventDefault();
              const hit = searchResults[activeIdx];
              if (hit.kind === "flow") onSelectFlow(hit.flow);
              else if (hit.kind === "interface") onSelectInterface(hit.ep, hit.col);
              else onSelectAtom(hit.atom);
            }
          }}
          placeholder="搜索流程、接口或节点..."
          className="flex-1 text-xs focus:outline-none min-w-0"
        />
        <button
          type="button"
          onClick={onClose}
          className="p-0.5 rounded hover:bg-zinc-100 text-zinc-400 shrink-0"
        >
          <X className="w-3.5 h-3.5" />
        </button>
      </div>

      {/* Mode 1: Instant Search Results when typing */}
      {trimmed ? (
        <div className="max-h-72 overflow-y-auto p-1.5 space-y-0.5">
          {searchResults.length === 0 ? (
            <div className="py-5 text-center text-xs text-zinc-400">未找到匹配项</div>
          ) : (
            searchResults.map((hit, idx) => {
              const active = idx === activeIdx;
              if (hit.kind === "flow") {
                return (
                  <button
                    key={hit.key}
                    type="button"
                    onMouseEnter={() => setActiveIdx(idx)}
                    onClick={() => onSelectFlow(hit.flow)}
                    className={`w-full text-left px-2.5 py-1.5 rounded-lg flex items-center gap-2 ${
                      active ? "bg-indigo-50 ring-1 ring-indigo-200" : "hover:bg-zinc-50"
                    }`}
                  >
                    <GitBranch className="w-3.5 h-3.5 text-indigo-600 shrink-0" />
                    <div className="min-w-0 flex-1">
                      <div className="text-xs font-medium text-zinc-800 truncate">{hit.flow.name}</div>
                      <div className="text-[10px] font-mono text-indigo-500 truncate">
                        {hit.flow.id}.yaml
                      </div>
                    </div>
                  </button>
                );
              }
              if (hit.kind === "interface") {
                return (
                  <button
                    key={hit.key}
                    type="button"
                    onMouseEnter={() => setActiveIdx(idx)}
                    onClick={() => onSelectInterface(hit.ep, hit.col)}
                    className={`w-full text-left px-2.5 py-1.5 rounded-lg flex items-center gap-2 ${
                      active ? "bg-sky-50 ring-1 ring-sky-200" : "hover:bg-zinc-50"
                    }`}
                  >
                    <span
                      className={`px-1 py-0.5 rounded border text-[9px] font-mono font-semibold shrink-0 ${methodBadgeClass(
                        hit.ep.method
                      )}`}
                    >
                      {hit.ep.method}
                    </span>
                    <div className="min-w-0 flex-1">
                      <div className="text-xs font-medium text-zinc-800 truncate">
                        {hit.ep.summary || hit.ep.path}
                      </div>
                      <div className="text-[10px] font-mono text-zinc-400 truncate">
                        {hit.ep.path}
                      </div>
                    </div>
                  </button>
                );
              }
              return (
                <button
                  key={hit.key}
                  type="button"
                  onMouseEnter={() => setActiveIdx(idx)}
                  onClick={() => onSelectAtom(hit.atom)}
                  className={`w-full text-left px-2.5 py-1.5 rounded-lg flex items-center gap-2 ${
                    active ? "bg-zinc-100 ring-1 ring-zinc-200" : "hover:bg-zinc-50"
                  }`}
                >
                  <span
                    className="w-2 h-2 rounded-full shrink-0"
                    style={{ backgroundColor: hit.atom.color || "#3b82f6" }}
                  />
                  <div className="min-w-0 flex-1">
                    <div className="text-xs font-medium text-zinc-800 truncate">{hit.atom.label}</div>
                    <div className="text-[10px] font-mono text-zinc-400 truncate">
                      {hit.atom.action}
                    </div>
                  </div>
                </button>
              );
            })
          )}
        </div>
      ) : (
        /* Mode 2: Cascading Hover Tree (添加流程 / 添加节点) */
        <div className="py-1.5 space-y-0.5">
          {/* Root 1: 添加流程 (grouped by folder hierarchy) */}
          <div
            className="relative"
            onMouseEnter={() => {
              setHoveredRoot("flows");
              setHoveredPlugin(null);
            }}
          >
            <div
              className={`mx-1.5 px-2.5 py-2 rounded-lg flex items-center justify-between gap-2 text-xs cursor-default transition-colors ${
                hoveredRoot === "flows"
                  ? "bg-indigo-50 text-indigo-700 font-medium"
                  : "text-zinc-800 hover:bg-zinc-100"
              }`}
            >
              <span className="inline-flex items-center gap-2">
                <GitBranch className="w-3.5 h-3.5 text-indigo-600" />
                <span>添加流程</span>
              </span>
              <span className="inline-flex items-center gap-1 text-[10px] text-zinc-400">
                {callableFlows.length}
                <ChevronRight className="w-3.5 h-3.5" />
              </span>
            </div>

            {hoveredRoot === "flows" && (
              <div className={`absolute top-0 z-40 ${flipLeft ? "right-full pr-1" : "left-full pl-1"}`}>
                <FlowFolderCascade node={flowTree} flipLeft={flipLeft} onSelectFlow={onSelectFlow} />
              </div>
            )}
          </div>

          {/* Root 2: 添加接口 (grouped by interfaces/ collection) */}
          <div
            className="relative"
            onMouseEnter={() => {
              setHoveredRoot("interfaces");
              setHoveredPlugin(null);
            }}
          >
            <div
              className={`mx-1.5 px-2.5 py-2 rounded-lg flex items-center justify-between gap-2 text-xs cursor-default transition-colors ${
                hoveredRoot === "interfaces"
                  ? "bg-sky-50 text-sky-700 font-medium"
                  : "text-zinc-800 hover:bg-zinc-100"
              }`}
            >
              <span className="inline-flex items-center gap-2">
                <Globe className="w-3.5 h-3.5 text-sky-600" />
                <span>添加接口</span>
              </span>
              <span className="inline-flex items-center gap-1 text-[10px] text-zinc-400">
                {totalEndpoints}
                <ChevronRight className="w-3.5 h-3.5" />
              </span>
            </div>

            {hoveredRoot === "interfaces" && (
              <div className={`absolute top-0 z-40 ${flipLeft ? "right-full pr-1" : "left-full pl-1"}`}>
                <div className="relative w-56 bg-white border border-zinc-200 rounded-xl shadow-xl shadow-zinc-900/10 py-1.5">
                  {interfaces.length === 0 ? (
                    <div className="px-3 py-2.5 text-[11px] text-zinc-400 leading-relaxed">
                      暂无接口库定义
                      <div className="text-[10px] text-zinc-400/80 mt-0.5">
                        可将 OpenAPI JSON/YAML 放入项目 interfaces/ 目录
                      </div>
                    </div>
                  ) : (
                    interfaces.map((col) => {
                      const active = hoveredInterfaceCol === col.name;
                      const eps = col.endpoints || [];
                      return (
                        <div
                          key={col.name}
                          className="relative"
                          onMouseEnter={() => setHoveredInterfaceCol(col.name)}
                        >
                          <div
                            className={`mx-1.5 px-2.5 py-1.5 rounded-lg flex items-center justify-between gap-2 text-xs cursor-default transition-colors ${
                              active
                                ? "bg-sky-50 text-sky-700 font-medium"
                                : "text-zinc-700 hover:bg-zinc-100"
                            }`}
                          >
                            <span className="inline-flex items-center gap-2 min-w-0">
                              <Globe className="w-3.5 h-3.5 text-sky-500 shrink-0" />
                              <span className="truncate">{col.title || col.name}</span>
                            </span>
                            <span className="inline-flex items-center gap-1 text-[10px] text-zinc-400 shrink-0">
                              {eps.length}
                              <ChevronRight className="w-3.5 h-3.5" />
                            </span>
                          </div>

                          {active && (
                            <div className={`absolute top-0 z-50 ${flipLeft ? "right-full pr-1" : "left-full pl-1"}`}>
                              <div className="w-72 max-h-80 overflow-y-auto bg-white border border-zinc-200 rounded-xl shadow-xl shadow-zinc-900/10 p-1.5 space-y-0.5">
                                {eps.length === 0 ? (
                                  <div className="px-3 py-2 text-xs text-zinc-400">该接口集暂无端点</div>
                                ) : (
                                  eps.map((ep, idx) => (
                                    <button
                                      key={`${ep.method}_${ep.path}_${idx}`}
                                      type="button"
                                      onClick={() => onSelectInterface(ep, col)}
                                      className="w-full text-left px-2.5 py-1.5 rounded-lg hover:bg-sky-50/70 flex items-center gap-2 transition-colors"
                                    >
                                      <span
                                        className={`px-1.5 py-0.5 rounded border text-[9px] font-mono font-semibold shrink-0 ${methodBadgeClass(
                                          ep.method
                                        )}`}
                                      >
                                        {ep.method}
                                      </span>
                                      <div className="min-w-0 flex-1">
                                        <div className="text-xs font-medium text-zinc-800 truncate">
                                          {ep.summary || ep.path}
                                        </div>
                                        <div className="text-[10px] font-mono text-zinc-400 truncate">
                                          {ep.path}
                                        </div>
                                      </div>
                                    </button>
                                  ))
                                )}
                              </div>
                            </div>
                          )}
                        </div>
                      );
                    })
                  )}
                </div>
              </div>
            )}
          </div>

          {/* Root 3: 添加节点 (grouped by plugin pack) */}
          <div
            className="relative"
            onMouseEnter={() => {
              setHoveredRoot("nodes");
              setHoveredInterfaceCol(null);
            }}
          >
            <div
              className={`mx-1.5 px-2.5 py-2 rounded-lg flex items-center justify-between gap-2 text-xs cursor-default transition-colors ${
                hoveredRoot === "nodes"
                  ? "bg-zinc-100 text-zinc-900 font-medium"
                  : "text-zinc-800 hover:bg-zinc-100"
              }`}
            >
              <span className="inline-flex items-center gap-2">
                <Puzzle className="w-3.5 h-3.5 text-zinc-600" />
                <span>添加节点</span>
              </span>
              <span className="inline-flex items-center gap-1 text-[10px] text-zinc-400">
                {enabledAtoms.length}
                <ChevronRight className="w-3.5 h-3.5" />
              </span>
            </div>

            {hoveredRoot === "nodes" && (
              <div className={`absolute top-0 z-40 ${flipLeft ? "right-full pr-1" : "left-full pl-1"}`}>
                <div className="relative w-52 bg-white border border-zinc-200 rounded-xl shadow-xl shadow-zinc-900/10 py-1.5">
                  {pluginGroups.map((grp) => {
                    const active = hoveredPlugin === grp.id;
                    return (
                      <div
                        key={grp.id}
                        className="relative"
                        onMouseEnter={() => setHoveredPlugin(grp.id)}
                      >
                        <div
                          className={`mx-1.5 px-2.5 py-1.5 rounded-lg flex items-center justify-between gap-2 text-xs cursor-default transition-colors ${
                            active
                              ? "bg-zinc-100 text-zinc-900 font-medium"
                              : "text-zinc-700 hover:bg-zinc-100"
                          }`}
                        >
                          <span className="inline-flex items-center gap-2 min-w-0">
                            {grp.isCustom ? (
                              <Sparkles className="w-3.5 h-3.5 text-amber-500 shrink-0" />
                            ) : (
                              <Puzzle className="w-3.5 h-3.5 text-zinc-400 shrink-0" />
                            )}
                            <span className="truncate">{grp.label}</span>
                          </span>
                          <span className="inline-flex items-center gap-1 text-[10px] text-zinc-400 shrink-0">
                            {grp.atoms.length}
                            <ChevronRight className="w-3.5 h-3.5" />
                          </span>
                        </div>

                        {active && activePluginGroup && (
                          <div className={`absolute top-0 z-50 ${flipLeft ? "right-full pr-1" : "left-full pl-1"}`}>
                            <div className="w-64 max-h-80 overflow-y-auto bg-white border border-zinc-200 rounded-xl shadow-xl shadow-zinc-900/10 p-1.5 space-y-0.5">
                              {activePluginGroup.atoms.map((a) => (
                                <button
                                  key={a.action}
                                  type="button"
                                  onClick={() => onSelectAtom(a)}
                                  className="w-full text-left px-2.5 py-1.5 rounded-lg hover:bg-zinc-100 flex items-center gap-2 transition-colors"
                                >
                                  <span
                                    className="w-2 h-2 rounded-full shrink-0"
                                    style={{ backgroundColor: a.color || "#3b82f6" }}
                                  />
                                  <div className="min-w-0 flex-1">
                                    <div className="text-xs font-medium text-zinc-800 truncate">
                                      {a.label}
                                    </div>
                                    <div className="text-[10px] font-mono text-zinc-400 truncate">
                                      {a.action}
                                    </div>
                                  </div>
                                </button>
                              ))}
                            </div>
                          </div>
                        )}
                      </div>
                    );
                  })}
                </div>
              </div>
            )}
          </div>
        </div>
      )}
    </div>
  );
};
